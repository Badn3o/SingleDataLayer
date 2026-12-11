"""
Single Data Layer (SDL) — Deterministic SDL <-> Snowflake Horizon Business Ontology Bridge (v2.8.0)
Author: David Sanz

Git-Upstream, Horizon-Downstream. 100 % offline: operates on JSON/SQL text only, never opens a connection.

- Egress:  compile_sdl_to_snowflake_sql()  -> ordered, byte-for-byte deterministic plan of scalar `SELECT SYSTEM$...;` calls.
- Ingress: reconcile_snowflake_graph_with_sdl() -> drift audit of a SYSTEM$GET_ONTOLOGY_GRAPH() export, either the
           official envelope (counts/error/errorMessage, terms[].termId/itemKind/subtitle, relationships[].sourceTermId/
           targetTermId/relationshipType, flat associations[]) or the simplified synthetic shape used by tests.

API_CONTRACT notes: DRAFT_ONTOLOGY_TERM takes 'domainName' (or 'domainId') and 'itemKind'; Snowflake truncates
descriptions to 270 characters; re-running CREATE_ONTOLOGY_RELATIONSHIP / DRAFT_ONTOLOGY_TERM on an already
provisioned account is not idempotent (the plan is for initial provisioning; updates use the DRAFT_*_UPDATE family).

CLI:
  python -m poc.snowflake_ontology_bridge egress    [--ontology P] [--binding-env E] [--semantic-view-prefix DB.SCHEMA]
                                                    [--source-type MANUAL] [--include-drafts] [--output plan.sql]
  python -m poc.snowflake_ontology_bridge reconcile --graph G.json [--ontology P] [--binding-env E]
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import unicodedata
from typing import Any

import jsonschema

from poc.sdl_engine import (
    CONCEPT_KINDS,
    canonical_formula,
    governed_format_checker,
    normalize_term,
    validate_ontology_invariants,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ONTOLOGY_PATH = ROOT / "examples" / "ontology.example.json"
DEFAULT_SCHEMA_PATH = ROOT / "schemas" / "ontology.schema.json"

SOURCE_TYPES = ("MANUAL", "SV_DEFINITION", "CORTEX_SENSE")
# Relationship types accepted by SYSTEM$CREATE_ONTOLOGY_RELATIONSHIP; 'is_a' has no native type.
_SNOWFLAKE_RELATIONSHIP_TYPES = {
    "has_variant": "HAS_VARIANT",
    "has_part": "HAS_PART",
    "derives": "DERIVES",
    "measures": "MEASURES",
    "identified_by": "IDENTIFIED_BY",
    "classifies": "CLASSIFIES",
    "applies_to": "APPLIES_TO",
    "scopes": "SCOPES",
    "equivalent_to": "EQUIVALENT_TO",
    "related_to": "RELATED_TO",
}
IS_A_CUSTOM_LABEL = "is a"
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_GRAPH_SECTIONS = ("domains", "terms", "relationships", "associations")
_GRAPH_ENVELOPE_KEYS = ("counts", "error", "errorMessage")
SNOWFLAKE_DESCRIPTION_LIMIT = 270
_STALE_VALIDITY = frozenset({"STALE", "TARGET_MISSING"})


class BridgeError(ValueError):
    """Raised (fail-closed) on any invalid input, unsafe literal or unmappable construct."""


# ---------------------------------------------------------------------------
# Safe SQL literal construction (CWE-89)
# ---------------------------------------------------------------------------
def _reject_controls(value: Any) -> None:
    """Recursively rejects NUL, C0/C1 control characters and lone surrogates in every string."""
    if isinstance(value, str):
        for ch in value:
            if unicodedata.category(ch) in ("Cc", "Cs"):
                raise BridgeError(f"Illegal control character U+{ord(ch):04X} in SQL literal")
    elif isinstance(value, dict):
        for key, item in value.items():
            _reject_controls(key)
            _reject_controls(item)
    elif isinstance(value, list):
        for item in value:
            _reject_controls(item)


def sql_literal(value: Any) -> str:
    """Single-quoted Snowflake literal. Rejects non-strings, NUL and every control character."""
    if not isinstance(value, str):
        raise BridgeError("SQL literal value must be a string")
    _reject_controls(value)
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def json_literal(payload: dict[str, Any]) -> str:
    """Canonical (sorted, compact, ASCII) JSON wrapped as a safe SQL literal (controls rejected first)."""
    _reject_controls(payload)
    return sql_literal(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True))


def _identifier(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER_RE.match(value):
        raise BridgeError(f"Invalid SQL identifier for {what}: {value!r}")
    return value.upper()


def _dotless(name: str) -> str:
    if "." in name:
        raise BridgeError(f"Domain and term names must not contain '.': {name!r}")
    return name


def _qualified_name(domain: str, label: str) -> str:
    return f"{_dotless(domain)}.{_dotless(label)}"


def _call(function: str, *args: str) -> str:
    return f"SELECT SYSTEM${function}({', '.join(args)});"


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------
def _validated_ontology(ontology: Any, binding_env: Any) -> dict[str, Any]:
    if not isinstance(ontology, dict):
        raise BridgeError("ontology must be a JSON object")
    schema = json.loads(DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema, format_checker=governed_format_checker())
    errors = sorted(validator.iter_errors(ontology), key=lambda e: list(e.path))
    if errors:
        raise BridgeError(f"Ontology schema violation: {errors[0].message}")
    issues = validate_ontology_invariants(ontology)
    if issues:
        raise BridgeError(f"Ontology invariant violation: [{issues[0].code}] {issues[0].path}")
    if not isinstance(binding_env, str) or binding_env not in ontology["bindings"]:
        raise BridgeError(f"Unknown binding_env: {binding_env!r}")
    return ontology


def _domain_of(ontology: dict[str, Any], group_id: str) -> str:
    return str(ontology["groups"][group_id]["label"])


def _term_name(ontology: dict[str, Any], cdef: dict[str, Any]) -> str:
    return _qualified_name(_domain_of(ontology, cdef["group"]), cdef["label"])


def _expected_formula(ontology: dict[str, Any], cdef: dict[str, Any]) -> str | None:
    if cdef.get("kind") != "metric":
        return None
    if "formula" in cdef:
        return str(cdef["formula"])
    rep = cdef.get("representation") or {}
    if rep.get("targetKind") == "semanticMetric":
        return str(ontology["semanticViews"][rep["semanticView"]]["metrics"][rep["metric"]]["expression"])
    return None


def _relationship_signature(rdef: dict[str, Any]) -> tuple[str, str | None]:
    """(SNOWFLAKE_TYPE, custom label or None). 'is_a' maps explicitly to CUSTOM 'is a'."""
    rtype = rdef["type"]
    if rtype == "custom":
        return "CUSTOM", str(rdef["label"])
    if rtype == "is_a":
        return "CUSTOM", IS_A_CUSTOM_LABEL
    return _SNOWFLAKE_RELATIONSHIP_TYPES[rtype], None


def _validated_semantic_view_map(ontology: dict[str, Any], semantic_view_map: Any) -> dict[str, str]:
    """semanticView id -> physical SQL view name ('VIEW' or fully qualified 'DB.SCHEMA.VIEW')."""
    if semantic_view_map is None:
        return {}
    if not isinstance(semantic_view_map, dict):
        raise BridgeError("semantic_view_map must be a mapping of semanticView id to physical view name")
    views = ontology.get("semanticViews") or {}
    out: dict[str, str] = {}
    for sv_id, physical in semantic_view_map.items():
        if sv_id not in views:
            raise BridgeError(f"semantic_view_map references unknown semanticView: {sv_id!r}")
        parts = physical.split(".") if isinstance(physical, str) else []
        if len(parts) not in (1, 3):
            raise BridgeError(f"semantic_view_map[{sv_id!r}] must be 'VIEW' or 'DATABASE.SCHEMA.VIEW'")
        out[sv_id] = ".".join(_identifier(p, "semantic_view_map") for p in parts)
    return out


def _validated_domain_ids(ontology: dict[str, Any], domain_ids: Any) -> dict[str, str]:
    """group id -> Snowflake domainId (string). Unknown groups or empty ids fail closed."""
    if domain_ids is None:
        return {}
    if not isinstance(domain_ids, dict):
        raise BridgeError("domain_ids must be a mapping of group id to Snowflake domainId")
    for gid, did in domain_ids.items():
        if gid not in (ontology.get("groups") or {}):
            raise BridgeError(f"domain_ids references unknown group: {gid!r}")
        if not isinstance(did, str) or not did.strip():
            raise BridgeError(f"domain_ids[{gid!r}] must be a non-empty string")
    return dict(domain_ids)


def _semantic_view_fqn(rep: dict[str, Any], sv_prefix: str | None, sv_map: dict[str, str]) -> str | None:
    physical = sv_map.get(rep["semanticView"])
    if physical is not None and physical.count(".") == 2:
        return physical
    if sv_prefix is None:
        return None
    return f"{sv_prefix}.{physical or _identifier(rep['semanticView'], 'semanticView')}"


def _asset_reference(
    ontology: dict[str, Any],
    rep: dict[str, Any],
    binding_env: str,
    sv_prefix: str | None,
    sv_map: dict[str, str] | None = None,
) -> tuple[dict[str, str] | None, str, str]:
    """Returns (assetRef, role, skipReason). assetRef is None when the representation is not projectable."""
    env = ontology["bindings"][binding_env]
    kind = rep["targetKind"]
    if kind == "semanticMetric":
        sv_fqn = _semantic_view_fqn(rep, sv_prefix, sv_map or {})
        if sv_fqn is None:
            return None, "", "NO_SEMANTIC_VIEW_PREFIX"
        ref = {
            "refType": "SEMANTIC_VIEW",
            "fqn": sv_fqn,
            "subObjectType": "METRIC",
            "subObjectName": _identifier(rep["metric"], "metric"),
        }
        return ref, "RELATED_SEMANTIC_VIEW", ""
    bind = env.get(rep["objectType"])
    if not isinstance(bind, dict):
        return None, "", "NO_BINDING"
    fqn = ".".join(
        _identifier(bind[part], part) for part in ("catalog", "namespace", "table")
    )
    if kind == "objectType":
        return {"refType": "TABLE", "fqn": fqn, "objectName": _identifier(bind["table"], "table")}, "DESCRIBES", ""
    column = bind.get("columns", {}).get(rep["property"])
    if column is None:
        return None, "", "UNBOUND_PROPERTY"
    return {"refType": "COLUMN", "fqn": fqn, "dimensionName": _identifier(column, "column")}, "DESCRIBES", ""


# ---------------------------------------------------------------------------
# Egress
# ---------------------------------------------------------------------------
def compile_sdl_to_snowflake_sql(
    ontology: dict[str, Any],
    *,
    binding_env: str,
    semantic_view_fqn_prefix: str | None = None,
    source_type: str = "MANUAL",
    include_drafts: bool = False,
    domain_ids: dict[str, str] | None = None,
    semantic_view_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Projects ontology.json (K, C, representations) into an ordered plan of scalar SELECT SYSTEM$... calls.

    DRAFT_ONTOLOGY_TERM payloads use the official keys 'domainName' (or 'domainId' when domain_ids maps the
    group) and 'itemKind'. semantic_view_map optionally maps a semanticView id to its physical SQL name.
    """
    ont = _validated_ontology(ontology, binding_env)
    dom_ids = _validated_domain_ids(ont, domain_ids)
    sv_map = _validated_semantic_view_map(ont, semantic_view_map)
    if source_type not in SOURCE_TYPES:
        raise BridgeError(f"source_type must be one of {SOURCE_TYPES}")
    if not isinstance(include_drafts, bool):
        raise BridgeError("include_drafts must be a boolean")
    sv_prefix: str | None = None
    if semantic_view_fqn_prefix is not None:
        if not isinstance(semantic_view_fqn_prefix, str):
            raise BridgeError("semantic_view_fqn_prefix must be 'DATABASE.SCHEMA'")
        parts = semantic_view_fqn_prefix.split(".")
        if len(parts) != 2:
            raise BridgeError("semantic_view_fqn_prefix must be 'DATABASE.SCHEMA'")
        sv_prefix = ".".join(_identifier(p, "semantic_view_fqn_prefix") for p in parts)

    concepts: dict[str, Any] = ont.get("businessConcepts") or {}
    relationships: dict[str, Any] = ont.get("conceptRelationships") or {}
    emitted_status = ("active", "draft") if include_drafts else ("active",)
    emitted = {cid: concepts[cid] for cid in sorted(concepts) if concepts[cid]["lifecycleStatus"] in emitted_status}
    src_literal = sql_literal(source_type)
    plan: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    warnings: list[dict[str, Any]] = []

    # Step 1 — domains referenced by emitted concepts
    for group_id in sorted({c["group"] for c in emitted.values()}):
        gdef = ont["groups"][group_id]
        domain = _dotless(_domain_of(ont, group_id))
        plan.append({
            "step": 1, "kind": "domain", "ref": group_id,
            "sql": _call("CREATE_ONTOLOGY_DOMAIN", sql_literal(domain), sql_literal(str(gdef.get("description", "")))),
        })

    # Step 2 — nodes (drafts are never approved)
    for cid, cdef in emitted.items():
        name = _term_name(ont, cdef)
        term: dict[str, Any] = {
            "name": cdef["label"],
            "itemKind": cdef["kind"].upper(),
            "description": cdef["description"],
            "synonyms": list(cdef.get("synonyms", [])),
            "sourceType": source_type,
        }
        if cdef["group"] in dom_ids:
            term["domainId"] = dom_ids[cdef["group"]]
        else:
            term["domainName"] = _domain_of(ont, cdef["group"])
        if len(cdef["description"]) > SNOWFLAKE_DESCRIPTION_LIMIT:
            warnings.append({"concept": cid, "code": "DESCRIPTION_TRUNCATED_BY_SNOWFLAKE",
                             "length": len(cdef["description"]), "limit": SNOWFLAKE_DESCRIPTION_LIMIT})
        if cdef["kind"] == "metric":
            formula = _expected_formula(ont, cdef)
            if formula is not None:
                term["formula"] = formula
            if "exclusions" in cdef:
                term["exclusions"] = list(cdef["exclusions"])
        plan.append({"step": 2, "kind": "term", "ref": cid, "sql": _call("DRAFT_ONTOLOGY_TERM", json_literal(term))})
        if cdef["lifecycleStatus"] == "active":
            plan.append({
                "step": 2, "kind": "approve", "ref": cid,
                "sql": _call("APPROVE_ONTOLOGY_TERM", sql_literal(name), sql_literal("ACTIVE")),
            })

    # Step 3 — relationships: only active ones (invariants guarantee both endpoints are active, i.e. approved)
    for rid in sorted(relationships):
        rdef = relationships[rid]
        if rdef["lifecycleStatus"] != "active":
            continue
        src, tgt = concepts[rdef["source"]], concepts[rdef["target"]]
        sf_type, label = _relationship_signature(rdef)
        plan.append({
            "step": 3, "kind": "relationship", "ref": rid,
            "sql": _call(
                "CREATE_ONTOLOGY_RELATIONSHIP",
                sql_literal(_term_name(ont, src)),
                sql_literal(_term_name(ont, tgt)),
                sql_literal(sf_type),
                "NULL" if label is None else sql_literal(label),
                src_literal,
            ),
        })

    # Step 4 — asset associations for active concepts
    for cid, cdef in emitted.items():
        rep = cdef.get("representation")
        if cdef["lifecycleStatus"] != "active" or not isinstance(rep, dict):
            continue
        ref, role, reason = _asset_reference(ont, rep, binding_env, sv_prefix, sv_map)
        if ref is None:
            skipped.append({"concept": cid, "reason": reason})
            continue
        plan.append({
            "step": 4, "kind": "association", "ref": cid,
            "sql": _call(
                "CREATE_ONTOLOGY_ASSOCIATION",
                sql_literal(_term_name(ont, cdef)), json_literal(ref), sql_literal(role), src_literal,
            ),
        })

    script = "".join(entry["sql"] + "\n" for entry in plan)
    return {
        "bindingEnv": binding_env,
        "sourceType": source_type,
        "includeDrafts": include_drafts,
        "plan": plan,
        "skipped": skipped,
        "warnings": warnings,
        "sql": script,
        "statementCount": len(plan),
        "sha256": hashlib.sha256(script.encode("utf-8")).hexdigest(),
    }


# ---------------------------------------------------------------------------
# Ingress & drift reconciliation
# ---------------------------------------------------------------------------
def _string(value: Any, what: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip():
        raise BridgeError(f"Snowflake graph field '{what}' must be a non-empty string")
    return value


def _string_list(value: Any, what: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise BridgeError(f"Snowflake graph field '{what}' must be a list of strings")
    return list(value)


def _validated_graph(graph: Any) -> dict[str, list[dict[str, Any]]]:
    """Accepts the official GET_ONTOLOGY_GRAPH() envelope or the simplified shape; fails closed on error=true."""
    if not isinstance(graph, dict):
        raise BridgeError("snowflake_graph_json must be a JSON object")
    unknown = sorted(set(graph) - set(_GRAPH_SECTIONS) - set(_GRAPH_ENVELOPE_KEYS))
    if unknown:
        raise BridgeError(f"Unknown Snowflake graph sections: {unknown}")
    if "error" in graph and not isinstance(graph["error"], bool):
        raise BridgeError("Snowflake graph field 'error' must be a boolean")
    if graph.get("error") is True:
        message = graph.get("errorMessage")
        detail = message[:200] if isinstance(message, str) and message.strip() else "no errorMessage"
        raise BridgeError(f"SYSTEM$GET_ONTOLOGY_GRAPH() returned an error envelope: {detail}")
    if "counts" in graph and not isinstance(graph["counts"], dict):
        raise BridgeError("Snowflake graph field 'counts' must be an object")
    out: dict[str, list[dict[str, Any]]] = {}
    for section in _GRAPH_SECTIONS:
        items = graph.get(section, [])
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise BridgeError(f"Snowflake graph section '{section}' must be a list of objects")
        out[section] = items
    return out


def _normalized_terms(graph: dict[str, list[dict[str, Any]]]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Unifies terms[] (official: termId/itemKind/subtitle/domainId; simplified: domain/type/description).

    Returns (terms, termId -> 'Domain.Name'). 'synonyms' is None when the export does not carry it, so its
    absence (official GET_ONTOLOGY_GRAPH) is never mistaken for an empty synonym list.
    """
    domain_by_id: dict[str, str] = {}
    for dom in graph["domains"]:
        did, name = dom.get("domainId"), dom.get("name")
        if did is not None and isinstance(name, str) and name.strip():
            domain_by_id[str(did)] = name
    terms: list[dict[str, Any]] = []
    by_term_id: dict[str, str] = {}
    for raw in graph["terms"]:
        domain = raw.get("domain") if raw.get("domain") is not None else raw.get("domainName")
        if domain is None and raw.get("domainId") is not None:
            domain = domain_by_id.get(str(raw["domainId"]))
        domain = _string(domain, "terms[].domain")
        name = _string(raw.get("name"), "terms[].name")
        desc_key = "description" if "description" in raw else "subtitle"
        description = raw.get(desc_key)
        if description is not None and not isinstance(description, str):
            raise BridgeError(f"Snowflake graph field 'terms[].{desc_key}' must be a string")
        kind = raw.get("itemKind", raw.get("type", "TERM"))
        if not isinstance(kind, str):
            raise BridgeError("Snowflake graph field 'terms[].itemKind' must be a string")
        term = {
            "domain": domain,
            "name": name,
            "qualified": f"{domain}.{name}",
            "kind": kind,
            "description": description,
            "synonyms": _string_list(raw["synonyms"], "terms[].synonyms") if "synonyms" in raw else None,
            "formula": _string(raw.get("formula"), "terms[].formula", optional=True),
        }
        if raw.get("termId") is not None:
            by_term_id[str(raw["termId"])] = term["qualified"]
        terms.append(term)
    return terms, by_term_id


def _resolve_term_id(by_term_id: dict[str, str], term_id: Any, what: str) -> str:
    key = str(term_id)
    if key not in by_term_id:
        raise BridgeError(f"Snowflake graph field '{what}' references termId absent from terms[]: {key!r}")
    return by_term_id[key]


def _normalized_relationships(
    graph: dict[str, list[dict[str, Any]]], by_term_id: dict[str, str]
) -> list[tuple[str, str, str, str | None]]:
    out: list[tuple[str, str, str, str | None]] = []
    for rel in graph["relationships"]:
        if "sourceTermId" in rel or "targetTermId" in rel:
            source = _resolve_term_id(by_term_id, rel.get("sourceTermId"), "relationships[].sourceTermId")
            target = _resolve_term_id(by_term_id, rel.get("targetTermId"), "relationships[].targetTermId")
        else:
            source = _string(rel.get("source"), "relationships[].source")
            target = _string(rel.get("target"), "relationships[].target")
        rtype_raw = rel.get("relationshipType") if "relationshipType" in rel else rel.get("type")
        rtype = str(_string(rtype_raw, "relationships[].type")).upper()
        label = _string(rel.get("label"), "relationships[].label", optional=True)
        out.append((str(source), str(target), rtype, label))
    return out


def _normalized_associations(
    graph: dict[str, list[dict[str, Any]]], by_term_id: dict[str, str]
) -> list[tuple[str, str, dict[str, Any], str | None]]:
    """(term, role, assetRef, validity). Official flat rows are rebuilt into the egress assetRef shape."""
    out: list[tuple[str, str, dict[str, Any], str | None]] = []
    for assoc in graph["associations"]:
        if "termId" in assoc:
            term = _resolve_term_id(by_term_id, assoc.get("termId"), "associations[].termId")
            role = str(_string(assoc.get("associationRole"), "associations[].associationRole"))
            obj_type = str(_string(assoc.get("objectType"), "associations[].objectType"))
            ref_type = "_".join(obj_type.upper().split())
            ref: dict[str, Any] = {"refType": ref_type, "fqn": _string(assoc.get("fqn"), "associations[].fqn")}
            if ref_type == "TABLE":
                ref["objectName"] = _string(assoc.get("objectName"), "associations[].objectName")
            elif ref_type == "COLUMN":
                ref["dimensionName"] = _string(assoc.get("dimensionName"), "associations[].dimensionName")
            elif ref_type == "SEMANTIC_VIEW":
                ref["subObjectType"] = _string(assoc.get("subObjectType"), "associations[].subObjectType")
                ref["subObjectName"] = _string(assoc.get("subObjectName"), "associations[].subObjectName")
            validity = _string(assoc.get("validity"), "associations[].validity", optional=True)
        else:
            term = str(_string(assoc.get("term"), "associations[].term"))
            role = str(_string(assoc.get("role"), "associations[].role"))
            ref = _parse_asset_ref(assoc.get("assetRef"))
            validity = _string(assoc.get("validity"), "associations[].validity", optional=True)
        out.append((term, role, ref, validity.upper() if validity else None))
    return out


def _parse_asset_ref(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BridgeError("association assetRef is not valid JSON") from exc
    if not isinstance(raw, dict):
        raise BridgeError("association assetRef must be a JSON object")
    return raw


def _association_key(term: str, ref: dict[str, Any], role: str) -> str:
    return json.dumps([normalize_term(term), {k: normalize_term(v) for k, v in ref.items()}, role.upper()], sort_keys=True)


def _asset_exists(ontology: dict[str, Any], binding_env: str, ref: dict[str, Any], sv_map: dict[str, str]) -> bool:
    """True only when the asset points to a bound table / mapped column / governed semantic metric."""
    ref_type = ref.get("refType")
    fqn = ref.get("fqn")
    if not isinstance(fqn, str):
        return False
    parts = fqn.split(".")
    if ref_type in ("TABLE", "COLUMN"):
        if len(parts) != 3:
            return False
        for bind in ontology["bindings"][binding_env].values():
            phys = (bind["catalog"], bind["namespace"], bind["table"])
            if tuple(p.casefold() for p in parts) != tuple(p.casefold() for p in phys):
                continue
            if ref_type == "TABLE":
                return True
            column = ref.get("dimensionName")
            mapped = {str(c).casefold() for c in bind.get("columns", {}).values()}
            return isinstance(column, str) and column.casefold() in mapped
        return False
    if ref_type == "SEMANTIC_VIEW":
        # Only governed METRIC sub-objects are representations (GAL-005: subObjectType is part of identity).
        if str(ref.get("subObjectType", "")).upper() != "METRIC":
            return False
        sv_name, metric = parts[-1].casefold(), str(ref.get("subObjectName", "")).casefold()
        for name, sv_def in (ontology.get("semanticViews") or {}).items():
            physical = sv_map.get(name, name).split(".")[-1]
            if sv_name in (name.casefold(), physical.casefold()):
                return any(m.casefold() == metric for m in sv_def.get("metrics", {}))
        return False
    return False


def _candidate_id(name: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode())
    if not words:
        return "untrackedConcept"
    ident = words[0].lower() + "".join(w[:1].upper() + w[1:] for w in words[1:])
    return ident if ident[0].isalpha() else f"c{ident}"


DRAFT_OWNER_PLACEHOLDER = "unassigned@example.invalid"


def _draft_relationship_type(rtype: str, label: str | None) -> tuple[str, str | None]:
    """Maps a Snowflake relationship type back to a schema-valid SDL (type, label) pair."""
    if rtype == "CUSTOM" and label is not None and normalize_term(label) == normalize_term(IS_A_CUSTOM_LABEL):
        return "is_a", None
    inverse = {sf: sdl for sdl, sf in _SNOWFLAKE_RELATIONSHIP_TYPES.items()}
    if rtype != "CUSTOM" and rtype in inverse:
        return inverse[rtype], None
    return "custom", label or rtype.lower()


_SYMMETRIC_SF_TYPES = frozenset({"EQUIVALENT_TO", "RELATED_TO"})


def _description_matches(snowflake_desc: str, git_desc: str) -> bool:
    """Equality tolerant to Snowflake's silent 270-character truncation (GAL-003)."""
    sf, git = snowflake_desc.strip(), git_desc.strip()
    if sf == git:
        return True
    return len(git) > SNOWFLAKE_DESCRIPTION_LIMIT and sf == git[:SNOWFLAKE_DESCRIPTION_LIMIT].strip()


def reconcile_snowflake_graph_with_sdl(
    ontology: dict[str, Any],
    snowflake_graph_json: dict[str, Any] | str,
    *,
    binding_env: str,
    semantic_view_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Classifies a SYSTEM$GET_ONTOLOGY_GRAPH() export against ontology.json (Git stays the source of truth).

    Only lifecycleStatus == 'active' concepts/relationships are expected in Snowflake; a draft or deprecated
    Git item found published is reported as definition_drift (field 'lifecycleStatus'), never as in_sync.
    """
    ont = _validated_ontology(ontology, binding_env)
    sv_map = _validated_semantic_view_map(ont, semantic_view_map)
    if isinstance(snowflake_graph_json, str):
        try:
            snowflake_graph_json = json.loads(snowflake_graph_json)
        except json.JSONDecodeError as exc:
            raise BridgeError("snowflake_graph_json is not valid JSON") from exc
    graph = _validated_graph(snowflake_graph_json)
    sf_terms, by_term_id = _normalized_terms(graph)
    sf_relationships = _normalized_relationships(graph, by_term_id)
    sf_associations = _normalized_associations(graph, by_term_id)
    concepts: dict[str, Any] = ont.get("businessConcepts") or {}
    relationships: dict[str, Any] = ont.get("conceptRelationships") or {}
    group_by_domain = {normalize_term(g["label"]): gid for gid, g in (ont.get("groups") or {}).items()}
    sdl_by_name = {normalize_term(_term_name(ont, c)): (cid, c) for cid, c in concepts.items()}

    report: dict[str, list[dict[str, Any]]] = {
        "in_sync": [], "definition_drift": [], "formula_drift": [], "orphan_representation": [], "untracked_in_git": [],
    }
    candidate_concepts: dict[str, Any] = {}
    candidate_relationships: dict[str, Any] = {}
    candidate_groups: dict[str, Any] = {}
    id_by_name = {name: cid for name, (cid, _) in sdl_by_name.items()}

    for term in sf_terms:
        domain, name, qualified = term["domain"], term["name"], term["qualified"]
        description, synonyms, formula = term["description"], term["synonyms"], term["formula"]
        match = sdl_by_name.get(normalize_term(qualified))
        if match is None:
            kind = term["kind"].lower()
            cid = _candidate_id(name)
            while cid in concepts or cid in candidate_concepts:
                cid += "_"
            candidate: dict[str, Any] = {
                "kind": kind if kind in CONCEPT_KINDS else "term",
                "label": name,
                "description": (description or "").strip() or f"Draft imported from Snowflake term {qualified}",
                "owner": DRAFT_OWNER_PLACEHOLDER,
                "group": _draft_group(domain, group_by_domain, ont, candidate_groups),
                "lifecycleStatus": "draft",
                "synonyms": sorted({s for s in (synonyms or []) if s.strip()}),
            }
            if formula is not None and candidate["kind"] == "metric":
                candidate["formula"] = formula
            candidate_concepts[cid] = candidate
            id_by_name[normalize_term(qualified)] = cid
            report["untracked_in_git"].append({"entity": "term", "name": qualified, "candidateId": cid, "severity": "medium"})
            continue
        cid, cdef = match
        drift = False
        if cdef["lifecycleStatus"] != "active":
            report["definition_drift"].append({
                "concept": cid, "name": qualified, "field": "lifecycleStatus",
                "gitLifecycleStatus": cdef["lifecycleStatus"], "severity": "high",
            })
            drift = True
        if description is not None and not _description_matches(description, cdef["description"]):
            report["definition_drift"].append({"concept": cid, "name": qualified, "field": "description", "severity": "medium"})
            drift = True
        if synonyms is not None and (
            sorted(normalize_term(s) for s in synonyms) != sorted(normalize_term(s) for s in cdef.get("synonyms", []))
        ):
            report["definition_drift"].append({"concept": cid, "name": qualified, "field": "synonyms", "severity": "medium"})
            drift = True
        expected = _expected_formula(ont, cdef)
        if formula is not None and (expected is None or canonical_formula(formula) != canonical_formula(expected)):
            report["formula_drift"].append({
                "concept": cid, "name": qualified, "snowflakeFormula": formula, "governedFormula": expected, "severity": "high",
            })
            drift = True
        if not drift:
            report["in_sync"].append({"entity": "term", "concept": cid, "name": qualified})

    expected_rels: dict[tuple[str, str, str, str], str] = {}
    for rid, rdef in relationships.items():
        src, tgt = concepts[rdef["source"]], concepts[rdef["target"]]
        sf_type, label = _relationship_signature(rdef)
        key = (normalize_term(_term_name(ont, src)), normalize_term(_term_name(ont, tgt)), sf_type, normalize_term(label or ""))
        expected_rels[key] = rid
        if sf_type in _SYMMETRIC_SF_TYPES:
            # Symmetric edges are direction-free: Snowflake may store them reversed.
            expected_rels.setdefault((key[1], key[0], key[2], key[3]), rid)
    seen_candidate_rels: dict[tuple[Any, ...], str] = {}
    for source, target, rtype, label in sf_relationships:
        key = (normalize_term(source), normalize_term(target), rtype, normalize_term(label or ""))
        if key in expected_rels:
            rid = expected_rels[key]
            status = relationships[rid]["lifecycleStatus"]
            if status == "active":
                report["in_sync"].append({"entity": "relationship", "relationship": rid})
            else:
                report["definition_drift"].append({
                    "relationship": rid, "field": "lifecycleStatus", "gitLifecycleStatus": status, "severity": "high",
                })
            continue
        src_id, tgt_id = id_by_name.get(normalize_term(source)), id_by_name.get(normalize_term(target))
        if src_id is None or tgt_id is None:
            report["untracked_in_git"].append({
                "entity": "relationship", "source": source, "target": target, "type": rtype,
                "unresolvedEndpoints": True, "severity": "medium",
            })
            continue
        sdl_type, sdl_label = _draft_relationship_type(rtype, label)
        cand_key = (src_id, tgt_id, sdl_type, sdl_label)
        if sdl_type in ("equivalent_to", "related_to"):
            cand_key = (*sorted((src_id, tgt_id)), sdl_type, sdl_label)
        if cand_key in seen_candidate_rels:
            report["untracked_in_git"].append({
                "entity": "relationship", "candidateId": seen_candidate_rels[cand_key], "duplicateOfCandidate": True,
                "severity": "medium",
            })
            continue
        rid = _candidate_id(f"{source} {rtype} {target}")
        while rid in relationships or rid in candidate_relationships:
            rid += "_"
        seen_candidate_rels[cand_key] = rid
        candidate_rel: dict[str, Any] = {"source": src_id, "target": tgt_id, "type": sdl_type, "lifecycleStatus": "draft"}
        if sdl_label is not None:
            candidate_rel["label"] = sdl_label
        elif label is not None:
            candidate_rel["rationale"] = f"Snowflake label: {label}"
        candidate_relationships[rid] = candidate_rel
        report["untracked_in_git"].append({"entity": "relationship", "candidateId": rid, "severity": "medium"})

    expected_assoc: dict[str, str] = {}
    for cid, cdef in concepts.items():
        rep = cdef.get("representation")
        if cdef["lifecycleStatus"] != "active" or not isinstance(rep, dict):
            continue
        if rep["targetKind"] == "semanticMetric":
            view = sv_map.get(rep["semanticView"], rep["semanticView"])
            ref = {"refType": "SEMANTIC_VIEW", "fqn": view, "subObjectType": "METRIC", "subObjectName": rep["metric"]}
            role = "RELATED_SEMANTIC_VIEW"
        else:
            ref, role, _ = _asset_reference(ont, rep, binding_env, None)
            if ref is None:
                continue
        expected_assoc[_association_key(_term_name(ont, cdef), _assoc_identity(ref), role)] = cid
    for term_name, role, ref, validity in sf_associations:
        if validity in _STALE_VALIDITY or not _asset_exists(ont, binding_env, ref, sv_map):
            entry: dict[str, Any] = {"term": term_name, "assetRef": ref, "severity": "high"}
            if validity is not None:
                entry["validity"] = validity
            report["orphan_representation"].append(entry)
            continue
        key = _association_key(term_name, _assoc_identity(ref), role)
        if key in expected_assoc:
            report["in_sync"].append({"entity": "association", "concept": expected_assoc[key]})
        else:
            report["untracked_in_git"].append({"entity": "association", "term": term_name, "assetRef": ref, "severity": "medium"})

    rejected = _sanitize_candidates(ont, candidate_groups, candidate_concepts, candidate_relationships)
    for item in report["untracked_in_git"]:
        reason = rejected.get(item.get("candidateId", ""))
        if reason is not None:
            item["rejectedCandidateId"] = item.pop("candidateId")
            item["rejectionReason"] = reason

    result: dict[str, Any] = {key: sorted(items, key=lambda i: json.dumps(i, sort_keys=True)) for key, items in report.items()}
    result["summary"] = {key: len(items) for key, items in report.items()}
    result["draftCandidates"] = {
        "groups": dict(sorted(candidate_groups.items())),
        "businessConcepts": dict(sorted(candidate_concepts.items())),
        "conceptRelationships": dict(sorted(candidate_relationships.items())),
        "rejected": dict(sorted(rejected.items())),
        "note": "Candidates are draft-only proposals to be reviewed and merged via Pull Request in Git.",
    }
    result["sha256"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode("utf-8")).hexdigest()
    return result


def _merge_issues(ont: dict[str, Any], groups: dict[str, Any], concepts: dict[str, Any], rels: dict[str, Any]) -> list[str]:
    """Schema + invariant error codes of ontology.json once the given candidates are merged (sorted)."""
    trial = dict(ont)
    trial["groups"] = {**(ont.get("groups") or {}), **groups}
    trial["businessConcepts"] = {**(ont.get("businessConcepts") or {}), **concepts}
    trial["conceptRelationships"] = {**(ont.get("conceptRelationships") or {}), **rels}
    schema = json.loads(DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema, format_checker=governed_format_checker())
    codes = ["SCHEMA_VIOLATION" for _ in validator.iter_errors(trial)]
    codes.extend(issue.code for issue in validate_ontology_invariants(trial))
    return sorted(set(codes))


def _sanitize_candidates(
    ont: dict[str, Any], groups: dict[str, Any], concepts: dict[str, Any], rels: dict[str, Any]
) -> dict[str, str]:
    """GAL-005: keeps only candidates that merge into ontology.json without schema/invariant issues.

    Deterministic greedy pass (sorted ids): colliding synonyms are dropped first; a concept or relationship
    that still breaks the merge is removed and reported as rejected (id -> first issue code). Mutates in place.
    """
    rejected: dict[str, str] = {}
    kept_concepts: dict[str, Any] = {}
    for cid in sorted(concepts):
        cand = concepts[cid]
        synonyms, cand["synonyms"] = cand["synonyms"], []
        issues = _merge_issues(ont, groups, {**kept_concepts, cid: cand}, {})
        if issues:
            rejected[cid] = issues[0]
            continue
        for syn in synonyms:
            cand["synonyms"].append(syn)
            if _merge_issues(ont, groups, {**kept_concepts, cid: cand}, {}):
                cand["synonyms"].pop()
        kept_concepts[cid] = cand
    kept_rels: dict[str, Any] = {}
    for rid in sorted(rels):
        rdef = rels[rid]
        known = set(ont.get("businessConcepts") or {}) | set(kept_concepts)
        if rdef["source"] not in known or rdef["target"] not in known:
            rejected[rid] = "CANDIDATE_ENDPOINT_REJECTED"
            continue
        issues = _merge_issues(ont, groups, kept_concepts, {**kept_rels, rid: rdef})
        if issues:
            rejected[rid] = issues[0]
            continue
        kept_rels[rid] = rdef
    used_groups = {c["group"] for c in kept_concepts.values()}
    for gid in [g for g in groups if g not in used_groups]:
        del groups[gid]
    concepts.clear()
    concepts.update(kept_concepts)
    rels.clear()
    rels.update(kept_rels)
    return rejected


def _draft_group(domain: str, group_by_domain: dict[str, str], ont: dict[str, Any], candidate_groups: dict[str, Any]) -> str:
    """Existing group id for a Snowflake domain, or a new draft group (never null)."""
    key = normalize_term(domain)
    if key in group_by_domain:
        return group_by_domain[key]
    for gid, gdef in candidate_groups.items():
        if normalize_term(gdef["label"]) == key:
            return gid
    gid = _candidate_id(domain)
    while gid in (ont.get("groups") or {}) or gid in candidate_groups:
        gid += "_"
    candidate_groups[gid] = {"label": domain}
    return gid


def _assoc_identity(ref: dict[str, Any]) -> dict[str, Any]:
    """Comparable identity of an asset reference; semantic views compare by view name, sub-object type and name."""
    if ref.get("refType") == "SEMANTIC_VIEW":
        fqn = str(ref.get("fqn", ""))
        return {
            "refType": "SEMANTIC_VIEW",
            "view": fqn.split(".")[-1],
            "subObjectType": str(ref.get("subObjectType", "")).upper(),
            "metric": str(ref.get("subObjectName", "")),
        }
    return {k: str(v) for k, v in ref.items() if k != "description"}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BridgeError(f"Cannot read JSON file '{path.name}'") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline SDL <-> Snowflake Horizon Business Ontology bridge")
    sub = parser.add_subparsers(dest="command", required=True)
    egress = sub.add_parser("egress", help="Compile ontology.json into SELECT SYSTEM$... statements")
    egress.add_argument("--ontology", type=Path, default=DEFAULT_ONTOLOGY_PATH)
    egress.add_argument("--binding-env", default="iceberg-prod")
    egress.add_argument("--semantic-view-prefix", default=None)
    egress.add_argument("--source-type", default="MANUAL", choices=SOURCE_TYPES)
    egress.add_argument("--include-drafts", action="store_true")
    egress.add_argument("--output", type=Path, default=None, help="Optional .sql output file")
    recon = sub.add_parser("reconcile", help="Audit a SYSTEM$GET_ONTOLOGY_GRAPH() JSON export for drift")
    recon.add_argument("--ontology", type=Path, default=DEFAULT_ONTOLOGY_PATH)
    recon.add_argument("--binding-env", default="iceberg-prod")
    recon.add_argument("--graph", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        ontology = _load_json(args.ontology)
        if args.command == "egress":
            result = compile_sdl_to_snowflake_sql(
                ontology,
                binding_env=args.binding_env,
                semantic_view_fqn_prefix=args.semantic_view_prefix,
                source_type=args.source_type,
                include_drafts=args.include_drafts,
            )
            if args.output is not None:
                if args.output.suffix.lower() != ".sql":
                    raise BridgeError("--output must be a .sql file")
                args.output.write_text(result["sql"], encoding="utf-8")
                print(json.dumps({"written": args.output.name, "statementCount": result["statementCount"],
                                  "sha256": result["sha256"]}, indent=2))
            else:
                sys.stdout.write(result["sql"])
        else:
            result = reconcile_snowflake_graph_with_sdl(ontology, _load_json(args.graph), binding_env=args.binding_env)
            print(json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True))
    except BridgeError as exc:
        print(f"bridge error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
