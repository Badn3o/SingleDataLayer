"""
Single Data Layer (SDL) — Read-Only Archify IR Compiler Adapter (PoC)
Author: David Sanz

Implements unidirectional, stateless read-only projection from SDL Ontology-as-Code
(examples/ontology.example.json) into validated Archify JSON Intermediate Representations:
- generate_erd_ir(): Archify ERD IR (schema_version=1, diagram_type='erd')
- generate_lifecycle_ir(): Archify Lifecycle IR (schema_version=3, diagram_type='lifecycle')
- generate_architecture_ir(): Archify Architecture IR (schema_version=1, diagram_type='architecture')

Security & Agentic SPOT Invariants:
1. Single Source of Truth: IR artifacts are deterministic build outputs derived strictly
   from ontology.json metadata; they are never edited manually as a second source of truth.
2. Zero Business Data & Zero PII: Never reads physical tables, snapshots, or data rows.
   Only structural ontology metadata, governance policies, SLAs, and empirical link
   coverage ratios are projected.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
from typing import Any, Iterable

import jsonschema
from referencing import Registry, Resource

from poc.sdl_engine import active_concept_graph, governed_format_checker, primary_key_parts, validate_concept_invariants

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ONTOLOGY_PATH = ROOT / "examples" / "ontology.example.json"
DEFAULT_ONTOLOGY_SCHEMA_PATH = ROOT / "schemas" / "ontology.schema.json"

ERD_GRID_SIDE = 13
ERD_GRID_CAPACITY = ERD_GRID_SIDE * ERD_GRID_SIDE
_ARCHIFY_ID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")
_EMAIL_LEAK_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_URI_ROW_LEAK_RE = re.compile(r"\b(?:s3|gs|abfss|hdfs)://", re.IGNORECASE)
_PORTABLE_HTML_RE = re.compile(r"^[^/\\]+(?:/[^/\\]+)*\.[Hh][Tt][Mm][Ll]$")


class ArchifyProjectionError(ValueError):
    """Raised when an ontology input or generated Archify IR violates projection or PII rules."""


def _sanitize_identifier(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "_", raw.strip())
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"n_{cleaned}"
    return cleaned


def _extract_domain_slug(
    obj_name: str,
    obj_def: dict[str, Any],
    bindings: dict[str, Any],
    *,
    redact_physical_bindings: bool = True,
) -> str:
    """Derives a clean functional domain tag without exposing email addresses or physical schemas."""
    explicit_group = obj_def.get("group")
    if isinstance(explicit_group, str) and explicit_group.strip():
        return _sanitize_identifier(explicit_group.strip().lower())

    if not redact_physical_bindings:
        for _, env_bindings in bindings.items():
            if isinstance(env_bindings, dict) and obj_name in env_bindings:
                ns = env_bindings[obj_name].get("namespace")
                if isinstance(ns, str) and ns.strip():
                    return _sanitize_identifier(ns.strip().lower())

    owner = str(obj_def.get("owner", "")).strip()
    local_part = owner.split("@", 1)[0]
    if local_part.startswith("domain-"):
        local_part = local_part[len("domain-") :]
    return _sanitize_identifier(local_part.lower() or "core")


def extract_physical_binding_tokens(ontology: dict[str, Any]) -> set[str]:
    """
    Extracts physical storage FQN combinations, table names, and non-logical column names
    from ontology bindings so projection guardrails can block any physical storage leak.
    """
    object_types: dict[str, Any] = ontology.get("objectTypes", {})
    groups: dict[str, Any] = ontology.get("groups", {})
    logical_vocab: set[str] = set(object_types.keys()) | set(groups.keys())
    for obj_def in object_types.values():
        logical_vocab.add(str(obj_def.get("label", "")))
        for prop_name, prop_def in obj_def.get("properties", {}).items():
            logical_vocab.add(prop_name)
            std = prop_def.get("standard")
            if isinstance(std, dict) and isinstance(std.get("term"), str):
                logical_vocab.add(std["term"])

    tokens: set[str] = set()
    for env_bindings in ontology.get("bindings", {}).values():
        if not isinstance(env_bindings, dict):
            continue
        for bind_def in env_bindings.values():
            if not isinstance(bind_def, dict):
                continue
            cat = str(bind_def.get("catalog", "")).strip()
            ns = str(bind_def.get("namespace", "")).strip()
            tbl = str(bind_def.get("table", "")).strip()
            if cat and ns and tbl:
                tokens.add(f"{cat}.{ns}.{tbl}")
            if ns and tbl:
                tokens.add(f"{ns}.{tbl}")
            if tbl and tbl not in logical_vocab:
                tokens.add(tbl)
            fresh_raw = bind_def.get("freshnessColumn")
            fresh_col = fresh_raw.strip() if isinstance(fresh_raw, str) else ""
            if fresh_col and fresh_col not in logical_vocab:
                tokens.add(fresh_col)
            for p_col in bind_def.get("partitionColumns", []):
                p_str = str(p_col).strip()
                if p_str and p_str not in logical_vocab:
                    tokens.add(p_str)
            for phys_col in bind_def.get("columns", {}).values():
                c_str = str(phys_col).strip()
                if c_str and c_str not in logical_vocab:
                    tokens.add(c_str)
    return tokens


def _validate_portable_output_path(output: str) -> str:
    if not isinstance(output, str) or not _PORTABLE_HTML_RE.match(output) or ".." in output.split("/"):
        raise ArchifyProjectionError(
            f"Invalid portable HTML output path '{output}': expected POSIX-relative '*.html'"
        )
    return output


def load_validated_ontology(
    ontology: dict[str, Any] | Path | None = None,
    schema_path: Path | None = None,
) -> dict[str, Any]:
    """Loads and validates an SDL ontology dictionary against schemas/ontology.schema.json."""
    if ontology is None:
        ont_data = json.loads(DEFAULT_ONTOLOGY_PATH.read_text(encoding="utf-8"))
    elif isinstance(ontology, Path):
        ont_data = json.loads(ontology.read_text(encoding="utf-8"))
    elif isinstance(ontology, dict):
        if "rows" in ontology or "snapshots" in ontology:
            raise ArchifyProjectionError(
                "Forbidden input: raw data rows or snapshots cannot be passed to Archify projection"
            )
        ont_data = ontology
    else:
        raise ArchifyProjectionError("Ontology input must be a dict, Path, or None")

    resolved_schema_path = schema_path or DEFAULT_ONTOLOGY_SCHEMA_PATH
    schema = json.loads(resolved_schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema, format_checker=governed_format_checker()).validate(ont_data)
    return ont_data


def assert_concepts_free_of_physical_tokens(ontology: dict[str, Any]) -> None:
    """
    Case-insensitive guard over active business-concept vocabulary (label, synonyms, description, formula,
    exclusions) and active relationship label/rationale: SQL identifiers are case-insensitive, so a synonym
    GROSS_TOTAL discloses column gross_total and SDL.COMMERCE.ORDERS discloses the table FQN.
    Scoped to concepts so logical entity names such as Item00 (table item00) remain valid.
    """
    tokens = {t.casefold() for t in extract_physical_binding_tokens(ontology)}
    if not tokens:
        return
    graph = active_concept_graph(ontology)
    sources: list[tuple[str, list[str]]] = [
        (
            f"business concept '{concept['id']}'",
            [concept["label"], *concept["synonyms"], concept.get("description", ""),
             concept.get("formula", ""), *concept.get("exclusions", [])],
        )
        for concept in graph["concepts"]
    ]
    sources.extend(
        (f"concept relationship '{rel['id']}'", [rel.get("label") or "", rel.get("rationale") or ""])
        for rel in graph["relationships"]
    )
    for where, texts in sources:
        for text in texts:
            words: set[str] = set()
            for raw in re.findall(r"[A-Za-z0-9_.]+", str(text)):
                word = raw.strip(".").casefold()
                words.add(word)
                words.update(word.split("."))
            leaked = sorted(words & tokens)
            if leaked:
                raise ArchifyProjectionError(f"Physical storage binding token leaked via {where}: '{leaked[0]}'")


def assert_zero_pii_or_row_leaks(
    ir_doc: dict[str, Any] | str,
    forbidden_literals: Iterable[str] | None = None,
    *,
    ontology: dict[str, Any] | None = None,
    redact_physical_bindings: bool = True,
) -> None:
    """
    Guardrail verifying that a compiled Archify IR or HTML artifact contains zero email addresses,
    zero object-storage row URIs, zero physical binding leaks (when redact_physical_bindings=True),
    and zero caller-supplied business/PII literals.
    """
    serialized = ir_doc if isinstance(ir_doc, str) else json.dumps(ir_doc, ensure_ascii=False)

    email_match = _EMAIL_LEAK_RE.search(serialized)
    if email_match:
        raise ArchifyProjectionError(
            f"PII/email pattern forbidden in Archify IR: '{email_match.group(0)}'"
        )

    uri_match = _URI_ROW_LEAK_RE.search(serialized)
    if uri_match:
        raise ArchifyProjectionError(
            f"Storage object URI forbidden in Archify IR: '{uri_match.group(0)}'"
        )

    if redact_physical_bindings and ontology is not None:
        for phys_token in sorted(extract_physical_binding_tokens(ontology)):
            if "." in phys_token:
                leaked = phys_token in serialized
            else:
                leaked = re.search(rf"(?<![A-Za-z0-9_]){re.escape(phys_token)}(?![A-Za-z0-9_])", serialized) is not None
            if leaked:
                raise ArchifyProjectionError(
                    f"Physical storage binding token leaked into neutral projection: '{phys_token}'"
                )

    if redact_physical_bindings and ontology is not None:
        assert_concepts_free_of_physical_tokens(ontology)

    if forbidden_literals is not None:
        for literal in forbidden_literals:
            token = str(literal).strip()
            if token and token in serialized:
                raise ArchifyProjectionError(
                    f"Business data or PII literal leaked into Archify IR: '{token}'"
                )


def generate_concept_graph_projection(
    ontology: dict[str, Any] | Path | None = None,
    schema_path: Path | None = None,
) -> dict[str, Any]:
    """
    Derived read-only metadata of active businessConcepts and conceptRelationships (v2.8.0).
    Guarantees zero emails, zero physical binding tokens and zero draft/deprecated concepts.
    """
    ont = load_validated_ontology(ontology, schema_path=schema_path)
    issues = validate_concept_invariants(ont)
    if issues:
        raise ArchifyProjectionError(f"Cannot project concepts with invariant errors: [{issues[0].code}] {issues[0].path}")
    graph = active_concept_graph(ont)
    concepts = ont.get("businessConcepts") or {}
    relationships = ont.get("conceptRelationships") or {}
    hidden = [cid for cid, c in concepts.items() if c["lifecycleStatus"] != "active"]
    hidden += [str(concepts[cid]["label"]) for cid in hidden if cid in concepts]
    hidden += [rid for rid, r in relationships.items() if r["lifecycleStatus"] != "active"]
    assert_zero_pii_or_row_leaks(graph, forbidden_literals=hidden, ontology=ont, redact_physical_bindings=True)
    return graph


def _format_property_type(
    prop_name: str,
    prop_def: dict[str, Any],
    scd2_props: set[str],
) -> str:
    """Formats logical type + governance annotations (sensitivity, masking, RAG, SCD2)."""
    base_type = str(prop_def["type"])
    tags: list[str] = []

    sensitivity = prop_def.get("sensitivity", "internal")
    if sensitivity == "pii":
        masking = prop_def.get("maskingPolicy", "redact")
        if masking == "none":
            masking = "redact"
        tags.append(f"PII:{masking}")
    elif sensitivity == "confidential":
        tags.append("CONFIDENTIAL")
    elif sensitivity == "public":
        tags.append("PUBLIC")

    if "vectorIndex" in prop_def:
        vec = prop_def["vectorIndex"]
        rls_flag = "preRLS" if vec.get("preRetrievalRls") else "noRLS"
        tags.append(f"RAG:{rls_flag}")

    if prop_name in scd2_props:
        tags.append("SCD2")

    if prop_def.get("deprecated"):
        tags.append("DEPRECATED")

    return f"{base_type} [{' | '.join(tags)}]" if tags else base_type


def _map_sdl_cardinality(cardinality: str) -> tuple[str, str]:
    mapping = {
        "1:1": ("one", "one"),
        "1:N": ("one", "many"),
        "N:1": ("many", "one"),
        "N:M": ("many", "many"),
    }
    if cardinality not in mapping:
        raise ArchifyProjectionError(f"Unsupported SDL link cardinality: {cardinality}")
    return mapping[cardinality]


def generate_erd_ir(
    ontology: dict[str, Any] | Path | None = None,
    *,
    output: str = "sdl-ontology-erd.html",
    locale: str = "es",
    redact_physical_bindings: bool = True,
) -> dict[str, Any]:
    """
    Compiles an SDL ontology into a schema-valid Archify ERD Intermediate Representation
    (erd.schema.json, schema_version=1). Projects entities, governed attributes, FK references,
    empirical link coverages, and Semantic Passport cards without any business rows or PII.
    """
    _validate_portable_output_path(output)
    ont = load_validated_ontology(ontology)
    version = ont["version"]
    object_types: dict[str, Any] = ont["objectTypes"]
    links: dict[str, Any] = ont.get("links", {})
    bindings: dict[str, Any] = ont.get("bindings", {})
    semantic_views: dict[str, Any] = ont.get("semanticViews", {})

    # Index outgoing foreign keys and incoming join targets from governed ontology links
    fk_targets_by_entity: dict[str, dict[str, str]] = {}
    uk_targets_by_entity: dict[str, set[str]] = {}
    for _, link_def in links.items():
        src_entity = link_def["source"]
        tgt_entity = link_def["target"]
        src_prop = link_def["joinKeys"]["source"]
        tgt_prop = link_def["joinKeys"]["target"]
        if src_entity in object_types and tgt_entity in object_types:
            fk_targets_by_entity.setdefault(src_entity, {})[src_prop] = f"{tgt_entity}.{tgt_prop}"
            uk_targets_by_entity.setdefault(tgt_entity, set()).add(tgt_prop)

    # Group entities by functional domain so each domain occupies a solid grid column rectangle
    domains_map: dict[str, list[str]] = {}
    for obj_name, obj_def in object_types.items():
        domain_slug = _extract_domain_slug(
            obj_name,
            obj_def,
            bindings,
            redact_physical_bindings=redact_physical_bindings,
        )
        domains_map.setdefault(domain_slug, []).append(obj_name)

    entities_ir: list[dict[str, Any]] = []
    pii_summary_items: list[str] = []
    rag_summary_items: list[str] = []
    temporal_summary_items: list[str] = []

    ordered_entities = [(slug, name) for slug, names in domains_map.items() for name in names]
    if len(ordered_entities) > ERD_GRID_CAPACITY:
        raise ArchifyProjectionError(
            f"ERD grid capacity exceeded: {len(ordered_entities)} entities > {ERD_GRID_CAPACITY} cells (13x13)"
        )
    flat_idx = 0
    for domain_slug, obj_name in ordered_entities:
        col_idx, row_idx = divmod(flat_idx, ERD_GRID_SIDE)
        flat_idx += 1
        obj_def = object_types[obj_name]
        entity_id = _sanitize_identifier(obj_name)
        pk_parts = primary_key_parts(obj_def)
        pk_label = "+".join(pk_parts)
        temporal_mode = obj_def.get("temporalMode", "current_state")
        sla_min = obj_def["freshnessSlaMinutes"]
        rls_cfg = obj_def.get("rlsPolicy", {})
        rls_badge = (
            f"RLS:{rls_cfg['tenantProperty']}"
            if rls_cfg.get("required") and rls_cfg.get("tenantProperty")
            else "RLS:optional"
        )

        scd2_props = {
            p
            for p in (
                obj_def.get("validFromProperty"),
                obj_def.get("validToProperty"),
                obj_def.get("isCurrentProperty"),
            )
            if isinstance(p, str) and p
        }

        owner_role = str(obj_def.get("owner", "")).split("@", 1)[0] or domain_slug
        temporal_summary_items.append(
            f"{obj_name} ({obj_def['label']}): owner={owner_role}, status={obj_def.get('status', 'healthy')}, "
            f"temporalMode={temporal_mode}, freshnessSlaMinutes={sla_min}, PK={pk_label}, {rls_badge}"
        )

        fk_map = fk_targets_by_entity.get(obj_name, {})
        uk_set = uk_targets_by_entity.get(obj_name, set())

        attrs_ir: list[dict[str, Any]] = []
        for prop_name, prop_def in obj_def["properties"].items():
            attr_entry: dict[str, Any] = {
                "name": prop_name,
                "type": _format_property_type(prop_name, prop_def, scd2_props),
            }

            roles: list[str] = []
            if prop_name in pk_parts:
                roles.append("pk")
            if prop_name in fk_map:
                roles.append("fk")
                attr_entry["references"] = fk_map[prop_name]
            elif prop_name in uk_set and prop_name not in pk_parts:
                roles.append("uk")

            if len(roles) == 1:
                attr_entry["key"] = roles[0]
            elif len(roles) > 1:
                attr_entry["key"] = roles

            if prop_def.get("sensitivity") == "pii":
                policy = prop_def.get("maskingPolicy", "redact")
                pii_summary_items.append(f"{obj_name}.{prop_name}: sensitivity=pii, masking={policy}")

            if "vectorIndex" in prop_def:
                vec = prop_def["vectorIndex"]
                rag_summary_items.append(
                    f"{obj_name}.{prop_name}: index={vec['indexName']}, preRetrievalRls={vec['preRetrievalRls']}"
                )

            attrs_ir.append(attr_entry)

        entities_ir.append(
            {
                "id": entity_id,
                "label": obj_name,
                "sublabel": f"{temporal_mode} | SLA {sla_min}m | {rls_badge}",
                "tag": domain_slug,
                "row": row_idx,
                "col": col_idx,
                "emphasis": temporal_mode in ("scd_type_2", "bitemporal") or row_idx == 0,
                "attributes": attrs_ir,
            }
        )

    relationships_ir: list[dict[str, Any]] = []
    coverage_summary_items: list[str] = []
    for link_name, link_def in links.items():
        from_card, to_card = _map_sdl_cardinality(link_def["cardinality"])
        coverage = float(link_def["measuredCoverage"])
        window = str(link_def["temporalWindow"])
        coverage_pct = f"{coverage * 100:.1f}%"

        rel_entry: dict[str, Any] = {
            "id": _sanitize_identifier(link_name),
            "from": _sanitize_identifier(link_def["source"]),
            "to": _sanitize_identifier(link_def["target"]),
            "label": f"{link_name} ({coverage_pct} / {window})",
            "fromCardinality": from_card,
            "toCardinality": to_card,
        }
        # Empirical coverage < 100% indicates non-identifying / optional match in window
        if coverage < 1.0:
            rel_entry["toOptional"] = True
            rel_entry["identifying"] = False
            rel_entry["variant"] = "dashed"

        relationships_ir.append(rel_entry)
        coverage_summary_items.append(
            f"{link_name}: {link_def['source']}.{link_def['joinKeys']['source']} -> "
            f"{link_def['target']}.{link_def['joinKeys']['target']} "
            f"({link_def['cardinality']}, cobertura={coverage_pct}, ventana={window})"
        )

    views_ir: list[dict[str, Any]] = []
    all_entity_ids = [e["id"] for e in entities_ir]
    if all_entity_ids:
        views_ir.append(
            {
                "id": "full_ontology",
                "label": "Grafo Semántico Completo",
                "focus": all_entity_ids,
                "note": "Proyección completa de entidades gobernadas, claves y coberturas empíricas.",
            }
        )
    for domain_slug, domain_entities in list(domains_map.items())[:4]:
        views_ir.append(
            {
                "id": _sanitize_identifier(f"domain_{domain_slug}"),
                "label": f"Dominio: {domain_slug}",
                "focus": [_sanitize_identifier(n) for n in domain_entities],
                "note": f"Entidades gobernadas del dominio funcional {domain_slug}.",
            }
        )

    semantic_view_items: list[str] = []
    for sv_name, sv_def in semantic_views.items():
        sources = sv_def.get("sourceObjectTypes") or [sv_def.get("baseObjectType", "unknown")]
        grain = ", ".join(sv_def.get("grain", []))
        metrics = ", ".join(sv_def.get("metrics", {}).keys())
        mat = "materializada" if sv_def.get("materialized") else "virtual"
        semantic_view_items.append(
            f"{sv_name} ({mat}): fuentes=[{', '.join(sources)}], grano=[{grain}], métricas=[{metrics}]"
        )

    cards_ir: list[dict[str, Any]] = [
        {
            "dot": "rose",
            "title": "Gobierno PII, RLS y RAG (Cero Filas)",
            "items": [
                *(pii_summary_items or ["Sin propiedades PII declaradas en esta versión."]),
                *(rag_summary_items or ["Sin índices vectoriales documentales declarados."]),
                "Proyección estrictamente de metadatos: cero filas de negocio y cero valores PII.",
            ],
        },
        {
            "dot": "cyan",
            "title": "Cobertura Empírica de Vínculos y SLA",
            "items": [
                *coverage_summary_items,
                *temporal_summary_items,
            ],
        },
    ]
    if semantic_view_items:
        cards_ir.append(
            {
                "dot": "emerald",
                "title": "Vistas Semánticas Gobernadas",
                "items": semantic_view_items,
            }
        )

    erd_ir: dict[str, Any] = {
        "schema_version": 1,
        "diagram_type": "erd",
        "meta": {
            "title": f"Ontología Semántica SDL v{version}",
            "locale": locale,
            "output": output,
            "quality_profile": "showcase",
            "views": views_ir,
        },
        "layout": {
            "mode": "grid",
            "gapX": 88,
            "gapY": 44,
        },
        "entities": entities_ir,
        "relationships": relationships_ir,
        "cards": cards_ir,
    }

    assert_zero_pii_or_row_leaks(
        erd_ir,
        ontology=ont,
        redact_physical_bindings=redact_physical_bindings,
    )
    return erd_ir


def generate_lifecycle_ir(
    ontology: dict[str, Any] | Path | None = None,
    *,
    output: str = "sdl-ontology-lifecycle.html",
    locale: str = "es",
    redact_physical_bindings: bool = True,
) -> dict[str, Any]:
    """
    Compiles an SDL ontology into a schema-valid Archify Lifecycle Intermediate Representation
    (lifecycle.schema.json, schema_version=3). Models both the Write-Audit-Publish (WAP)
    promotion gates and the operational entity health contract (healthy -> degraded -> deprecated).
    """
    _validate_portable_output_path(output)
    ont = load_validated_ontology(ontology)
    version = ont["version"]
    object_types: dict[str, Any] = ont["objectTypes"]
    links: dict[str, Any] = ont.get("links", {})

    status_counts = {"healthy": 0, "degraded": 0, "deprecated": 0}
    sla_values: list[int] = []
    entity_health_items: list[str] = []

    for obj_name, obj_def in object_types.items():
        st = obj_def.get("status", "healthy")
        status_counts[st] = status_counts.get(st, 0) + 1
        sla = int(obj_def["freshnessSlaMinutes"])
        sla_values.append(sla)
        t_mode = obj_def.get("temporalMode", "current_state")
        entity_health_items.append(
            f"{obj_name}: status={st}, freshnessSlaMinutes={sla}, temporalMode={t_mode}"
        )

    min_sla = min(sla_values) if sla_values else 15
    max_sla = max(sla_values) if sla_values else 60
    total_entities = len(object_types)

    min_coverage = min((float(lk["measuredCoverage"]) for lk in links.values()), default=1.0)
    min_cov_pct = f"{min_coverage * 100:.1f}%"

    main_path = [
        "ingest_staging",
        "schema_contract_gate",
        "fast_forward_main",
        "healthy",
        "deprecated",
    ]

    states_ir: list[dict[str, Any]] = [
        {
            "id": "ingest_staging",
            "type": "start",
            "label": "WAP Staging",
            "sublabel": "write.wap.enabled",
            "tag": "wap",
            "step": "01",
            "explanation": (
                "Toda escritura aterriza aislada en una rama efímera WAP sin alterar el puntero main "
                "que consumen los agentes MCP, pipelines ML y vistas BI."
            ),
        },
        {
            "id": "schema_contract_gate",
            "type": "decision",
            "label": "Contract Gate",
            "sublabel": f"PK + Cov >= {min_cov_pct}",
            "tag": "gate",
            "step": "02",
            "explanation": (
                "Verifica unicidad y no nulidad de primaryKey, conformidad con ontology.schema.json "
                "y umbrales empíricos de measuredCoverage antes de publicar."
            ),
        },
        {
            "id": "fast_forward_main",
            "type": "active",
            "label": "Fast-Forward",
            "sublabel": "snapshot pin",
            "tag": "publish",
            "step": "03",
            "emphasis": True,
            "explanation": (
                "Avance atómico de metadatos sobre main generando un nuevo snapshotId inmutable "
                "con reproducibilidad SHA-256 determinista."
            ),
        },
        {
            "id": "healthy",
            "type": "success",
            "label": "Healthy",
            "sublabel": f"{status_counts['healthy']}/{total_entities} en SLA",
            "tag": "active",
            "step": "04",
            "emphasis": True,
            "explanation": (
                f"Estado nominal del contrato ontológico (SLA entre {min_sla}m y {max_sla}m). "
                "Consultas MCP, Arrow Flight y BI operan con RLS y enmascaramiento PII activos."
            ),
        },
        {
            "id": "deprecated",
            "type": "neutral",
            "label": "Deprecated",
            "sublabel": f"sunset >=30d ({status_counts['deprecated']})",
            "tag": "sunset",
            "step": "05",
            "explanation": (
                "Entidad o propiedad marcada con deprecated=true y sunsetDate gobernado por SemVer "
                "antes de cualquier retirada en versión MAJOR."
            ),
        },
        {
            "id": "quarantine_branch",
            "type": "waiting",
            "label": "Quarantine",
            "sublabel": "main intacto",
            "tag": "quarantine",
            "explanation": (
                "Rama retenida para inspección forense tras fallo de clave primaria duplicada, "
                "nulos o deriva de esquema sin contaminar lectores en main."
            ),
        },
        {
            "id": "dlq_rejected",
            "type": "failure",
            "label": "DLQ Rejected",
            "sublabel": "lote descartado",
            "tag": "terminal",
            "explanation": (
                "Salida terminal para lotes irrecuperables tras cuarentena, registrando métricas "
                "estructurales de rechazo sin persistir datos corruptos en main."
            ),
        },
        {
            "id": "degraded",
            "type": "waiting",
            "label": "Degraded",
            "sublabel": f"SLA > {min_sla}-{max_sla}m",
            "tag": "fail-closed",
            "explanation": (
                "Degradación aislada (Scoped Fail-Closed): cuando expira freshnessSlaMinutes en una "
                "entidad, sdl_check_freshness alerta sin tumbar el resto del catálogo."
            ),
        },
    ]

    transitions_ir: list[dict[str, Any]] = [
        {
            "id": "tr_stage_to_gate",
            "from": "ingest_staging",
            "to": "schema_contract_gate",
            "label": "stage",
        },
        {
            "id": "tr_gate_to_ff",
            "from": "schema_contract_gate",
            "to": "fast_forward_main",
            "label": "pass",
        },
        {
            "id": "tr_ff_to_healthy",
            "from": "fast_forward_main",
            "to": "healthy",
            "label": "promote",
            "variant": "emphasis",
        },
        {
            "id": "tr_healthy_to_deprecated",
            "from": "healthy",
            "to": "deprecated",
            "label": "sunset",
        },
        {
            "id": "tr_gate_to_quarantine",
            "from": "schema_contract_gate",
            "to": "quarantine_branch",
            "label": "audit fail",
            "variant": "security",
        },
        {
            "id": "tr_quarantine_to_stage",
            "from": "quarantine_branch",
            "to": "ingest_staging",
            "label": "retry",
            "variant": "dashed",
        },
        {
            "id": "tr_quarantine_to_dlq",
            "from": "quarantine_branch",
            "to": "dlq_rejected",
            "label": "drop DLQ",
            "variant": "security",
        },
        {
            "id": "tr_healthy_to_degraded",
            "from": "healthy",
            "to": "degraded",
            "label": "SLA breach",
            "variant": "security",
        },
        {
            "id": "tr_degraded_to_healthy",
            "from": "degraded",
            "to": "healthy",
            "label": "recovered",
            "variant": "dashed",
        },
    ]

    cards_ir: list[dict[str, Any]] = [
        {
            "dot": "emerald",
            "title": f"Estado Declarado de Entidades (v{version})",
            "items": entity_health_items,
        },
        {
            "dot": "amber",
            "title": "Puertas WAP y Degradación Aislada",
            "items": [
                f"Cobertura mínima exigida en vínculos gobernados: {min_cov_pct}.",
                f"Ventana de SLA de frescura monitorizada: {min_sla} min a {max_sla} min.",
                "Scoped Fail-Closed: una entidad en 'degraded' no bloquea el resto de dominios.",
            ],
        },
    ]

    lifecycle_ir: dict[str, Any] = {
        "schema_version": 3,
        "diagram_type": "lifecycle",
        "meta": {
            "title": f"Ciclo WAP y Salud Ontológica SDL v{version}",
            "locale": locale,
            "output": output,
            "quality_profile": "showcase",
        },
        "mainPath": main_path,
        "states": states_ir,
        "transitions": transitions_ir,
        "cards": cards_ir,
    }

    assert_zero_pii_or_row_leaks(
        lifecycle_ir,
        ontology=ont,
        redact_physical_bindings=redact_physical_bindings,
    )
    return lifecycle_ir


def generate_architecture_ir(
    ontology: dict[str, Any] | Path | None = None,
    *,
    output: str = "sdl-ontology-architecture.html",
    locale: str = "es",
    redact_physical_bindings: bool = True,
) -> dict[str, Any]:
    """
    Compiles an SDL ontology into a schema-valid Archify Architecture Intermediate Representation
    (architecture.schema.json, schema_version=1, layout.mode='auto'). Maps physical Iceberg
    table metadata, Governed Query Path gates, semantic views, and MCP / Arrow / BI consumers.
    """
    _validate_portable_output_path(output)
    ont = load_validated_ontology(ontology)
    version = ont["version"]
    object_types: dict[str, Any] = ont["objectTypes"]
    bindings: dict[str, Any] = ont.get("bindings", {})
    semantic_views: dict[str, Any] = ont.get("semanticViews", {})

    prod_bindings = next(iter(bindings.values()), {}) if bindings else {}

    components_ir: list[dict[str, Any]] = []
    connections_ir: list[dict[str, Any]] = []
    substrate_ids: list[str] = []
    semantic_ids: list[str] = ["governed_engine"]

    for obj_name, obj_def in object_types.items():
        comp_id = _sanitize_identifier(f"tbl_{obj_name.lower()}")
        substrate_ids.append(comp_id)
        bind_info = prod_bindings.get(obj_name, {})
        if redact_physical_bindings:
            mapped_count = len(bind_info.get("columns", {})) if isinstance(bind_info, dict) else 0
            sublabel_text = f"governed-substrate ({mapped_count} mapped props)"
        else:
            sublabel_text = (
                f"{bind_info['catalog']}.{bind_info['namespace']}.{bind_info['table']}"
                if {"catalog", "namespace", "table"}.issubset(bind_info)
                else f"substrate.{obj_name.lower()}"
            )
        t_mode = obj_def.get("temporalMode", "current_state")
        components_ir.append(
            {
                "id": comp_id,
                "type": "database",
                "label": f"{obj_name} Store",
                "sublabel": sublabel_text,
                "tag": t_mode,
            }
        )
        connections_ir.append(
            {
                "id": _sanitize_identifier(f"bind_{obj_name.lower()}"),
                "from": "governed_engine",
                "to": comp_id,
                "label": f"snapshot + RLS ({obj_def['freshnessSlaMinutes']}m SLA)",
            }
        )

    components_ir.append(
        {
            "id": "governed_engine",
            "type": "security",
            "label": "Governed Query Path",
            "sublabel": "DataConnector | RLS | PII | Pruning",
            "tag": f"Ontology v{version}",
            "emphasis": True,
        }
    )

    if semantic_views:
        components_ir.append(
            {
                "id": "semantic_views",
                "type": "backend",
                "label": "Semantic Views",
                "sublabel": f"{len(semantic_views)} vistas gobernadas",
                "tag": "Agentic SPOT",
            }
        )
        semantic_ids.append("semantic_views")
        connections_ir.append(
            {
                "id": "views_to_engine",
                "from": "semantic_views",
                "to": "governed_engine",
                "label": "governed links",
            }
        )

    consumers = [
        ("mcp_server", "backend", "MCP JSON-RPC Server", "sdl_query_objects (<=10k)", "AI Agents"),
        ("arrow_batch", "cloud", "Arrow Batch Stream", "BatchExportQuery (ML)", "Data Science"),
        ("bi_gateway", "frontend", "Headless BI Gateway", "Semantic SQL / Cube", "BI Analysts"),
    ]
    for cid, ctype, clabel, csub, ctag in consumers:
        components_ir.append(
            {
                "id": cid,
                "type": ctype,
                "label": clabel,
                "sublabel": csub,
                "tag": ctag,
            }
        )
        target_node = "semantic_views" if (cid == "bi_gateway" and semantic_views) else "governed_engine"
        connections_ir.append(
            {
                "id": f"{cid}_to_{target_node}",
                "from": cid,
                "to": target_node,
                "label": "read-only contract",
                "variant": "security" if cid == "mcp_server" else "emphasis",
            }
        )

    arch_ir: dict[str, Any] = {
        "schema_version": 1,
        "diagram_type": "architecture",
        "meta": {
            "title": f"Topología Lógico-Física SDL v{version}",
            "locale": locale,
            "output": output,
            "quality_profile": "showcase",
        },
        "layout": {"mode": "auto"},
        "components": components_ir,
        "boundaries": [
            {
                "kind": "region",
                "label": "Single Data Layer (Apache Iceberg Substrate)",
                "wraps": substrate_ids,
            },
            {
                "kind": "security-group",
                "label": "Semantic & Governance Plane",
                "wraps": semantic_ids,
            },
        ],
        "connections": connections_ir,
        "cards": [
            {
                "dot": "cyan",
                "title": "Separación Estricta Plano de Control vs. Datos",
                "items": [
                    "Este artefacto proyecta únicamente topología semántica neutral (cero bindings físicos).",
                    "Las consultas reales de negocio discurren por MCP, Arrow Flight o BI Gateway.",
                ],
            }
        ],
    }

    assert_zero_pii_or_row_leaks(
        arch_ir,
        ontology=ont,
        redact_physical_bindings=redact_physical_bindings,
    )
    return arch_ir


def discover_archify_schemas_dir(explicit_dir: Path | None = None) -> Path | None:
    """
    Locates the Archify JSON Schemas directory (containing erd.schema.json,
    lifecycle.schema.json, architecture.schema.json, and common.schema.json)
    via explicit path, ARCHIFY_SCHEMAS_DIR env var, workspace scratch folders,
    or bounded local cache directories.
    """
    candidates: list[Path] = []
    if explicit_dir is not None:
        candidates.append(explicit_dir)

    env_dir = os.environ.get("ARCHIFY_SCHEMAS_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))

    candidates.extend(
        [
            ROOT / "scratch" / "archify" / "archify" / "schemas",
            ROOT / "scratch" / "archify" / "schemas",
            ROOT.parent / "archify" / "schemas",
            ROOT.parent / "scratch" / "archify" / "archify" / "schemas",
        ]
    )

    # Bounded check inside hidden workspace scratch directories (depth <= 4, no deep scan)
    try:
        for dot_dir in Path.home().glob(".*"):
            if dot_dir.is_dir():
                for depth_pattern in (
                    "scratch/archify/archify/schemas",
                    "*/scratch/archify/archify/schemas",
                    "*/*/scratch/archify/archify/schemas",
                    "*/*/*/scratch/archify/archify/schemas",
                ):
                    candidates.extend(dot_dir.glob(depth_pattern))
    except OSError:
        pass

    required_files = {"common.schema.json", "erd.schema.json", "lifecycle.schema.json"}
    for cand in candidates:
        if cand.is_dir() and all((cand / fname).is_file() for fname in required_files):
            return cand.resolve()
    return None


def _validate_structural_fallback(ir_doc: dict[str, Any]) -> None:
    """Validates core Archify IR invariants when external Archify schema files are absent."""
    diagram_type = ir_doc.get("diagram_type")
    meta = ir_doc.get("meta", {})
    if not isinstance(meta, dict) or not str(meta.get("title", "")).strip():
        raise ArchifyProjectionError("Archify IR requires non-empty meta.title")

    if diagram_type == "erd":
        if ir_doc.get("schema_version") != 1:
            raise ArchifyProjectionError("ERD IR requires schema_version == 1")
        entities = ir_doc.get("entities", [])
        if not isinstance(entities, list) or not entities:
            raise ArchifyProjectionError("ERD IR requires non-empty entities list")
        entity_ids = set()
        for ent in entities:
            eid = ent.get("id", "")
            if not _ARCHIFY_ID_RE.match(eid):
                raise ArchifyProjectionError(f"Invalid entity id: {eid}")
            entity_ids.add(eid)
            for attr in ent.get("attributes", []):
                key = attr.get("key")
                has_fk = key == "fk" or (isinstance(key, list) and "fk" in key)
                if has_fk and not re.match(r"^[^.]+\.[^.]+$", str(attr.get("references", ""))):
                    raise ArchifyProjectionError(
                        f"FK attribute '{eid}.{attr.get('name')}' requires 'Entity.attr' references"
                    )
        for rel in ir_doc.get("relationships", []):
            if rel.get("from") not in entity_ids or rel.get("to") not in entity_ids:
                raise ArchifyProjectionError("Relationship references unknown entity id")
            if rel.get("identifying") is False and "variant" in rel and rel["variant"] != "dashed":
                raise ArchifyProjectionError("Non-identifying relationship must use dashed variant")

    elif diagram_type == "lifecycle":
        if ir_doc.get("schema_version") != 3:
            raise ArchifyProjectionError("Lifecycle IR requires schema_version == 3")
        _validate_portable_output_path(str(meta.get("output", "")))
        main_path = ir_doc.get("mainPath", [])
        states = ir_doc.get("states", [])
        transitions = ir_doc.get("transitions", [])
        if len(main_path) < 2 or len(states) < 2:
            raise ArchifyProjectionError("Lifecycle IR requires >= 2 states and mainPath entries")
        state_ids = {s["id"] for s in states}
        if not set(main_path).issubset(state_ids):
            raise ArchifyProjectionError("Lifecycle mainPath references undefined state id")
        edge_pairs = {(t["from"], t["to"]) for t in transitions}
        for idx in range(len(main_path) - 1):
            pair = (main_path[idx], main_path[idx + 1])
            if pair not in edge_pairs:
                raise ArchifyProjectionError(f"Missing consecutive mainPath transition: {pair}")

    elif diagram_type == "architecture":
        if ir_doc.get("schema_version") != 1:
            raise ArchifyProjectionError("Architecture IR requires schema_version == 1")
        _validate_portable_output_path(str(meta.get("output", "")))
        if not ir_doc.get("components"):
            raise ArchifyProjectionError("Architecture IR requires non-empty components list")
    else:
        raise ArchifyProjectionError(f"Unsupported Archify diagram_type: {diagram_type}")


def validate_archify_ir(
    ir_doc: dict[str, Any],
    schemas_dir: Path | None = None,
    *,
    require_real_schemas: bool = False,
) -> bool:
    """
    Validates an Archify IR dictionary against real Archify Draft 2020-12 JSON Schemas
    (resolving local $ref to common.schema.json via referencing.Registry) when available,
    plus structural & zero-PII invariants.

    Returns True when validated against real Archify schema files, or False when validated
    via structural fallback.
    """
    assert_zero_pii_or_row_leaks(ir_doc)
    _validate_structural_fallback(ir_doc)

    resolved_dir = discover_archify_schemas_dir(schemas_dir)
    if resolved_dir is None:
        if require_real_schemas:
            raise FileNotFoundError("Archify JSON Schemas directory could not be located")
        return False

    diagram_type = ir_doc["diagram_type"]
    target_schema_path = resolved_dir / f"{diagram_type}.schema.json"
    if not target_schema_path.is_file():
        raise FileNotFoundError(f"Missing Archify schema file: {target_schema_path}")

    resources: list[tuple[str, Resource[Any]]] = []
    for schema_file in resolved_dir.glob("*.schema.json"):
        contents = json.loads(schema_file.read_text(encoding="utf-8"))
        res = Resource.from_contents(contents)
        if "$id" in contents:
            resources.append((contents["$id"], res))
        resources.append((schema_file.name, res))

    registry = Registry().with_resources(resources)
    target_schema = json.loads(target_schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(target_schema, registry=registry).validate(ir_doc)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compile SDL ontology metadata into validated read-only Archify JSON IR"
    )
    parser.add_argument(
        "--ontology",
        type=Path,
        default=DEFAULT_ONTOLOGY_PATH,
        help="Path to SDL ontology JSON file (default: examples/ontology.example.json)",
    )
    parser.add_argument(
        "--diagram",
        choices=("erd", "lifecycle", "architecture", "all"),
        default="erd",
        help="Target Archify IR diagram type to compile",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Optional directory to write compiled *.json IR files (prints JSON to stdout if omitted)",
    )
    args = parser.parse_args(argv)

    builders = {
        "erd": ("sdl-ontology.erd.json", generate_erd_ir),
        "lifecycle": ("sdl-ontology.lifecycle.json", generate_lifecycle_ir),
        "architecture": ("sdl-ontology.architecture.json", generate_architecture_ir),
    }
    selected = list(builders.keys()) if args.diagram == "all" else [args.diagram]

    compiled: dict[str, dict[str, Any]] = {}
    for kind in selected:
        _, fn = builders[kind]
        ir_doc = fn(args.ontology)
        validate_archify_ir(ir_doc)
        compiled[kind] = ir_doc

    if args.out_dir is not None:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for kind, ir_doc in compiled.items():
            filename, _ = builders[kind]
            (args.out_dir / filename).write_text(
                json.dumps(ir_doc, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
    else:
        payload = compiled[selected[0]] if len(selected) == 1 else compiled
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
