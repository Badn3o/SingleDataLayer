"""
Single Data Layer (SDL) — Local Executable Reference Engine (PoC)
Author: David Sanz

Demonstrates:
1. Ontology-as-Code validation against schemas/ontology.schema.json (Draft 2020-12)
2. Governed Query Path (whitelist-only, deterministic RLS, PII masking, Pruning Gate)
3. Snapshot Pinning (deterministic SHA-256 reproducibility) & Freshness SLA checks
4. Write-Audit-Publish (WAP) isolated branches + Audit Gate
5. Governed ML / Data Science Batch Export without the 10,000-row interactive cap
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import jsonschema


class OntologyValidationError(ValueError):
    """Raised when an objectType, property, link, or filter violates the ontology whitelist."""


class SnapshotNotFoundError(ValueError):
    """Raised when a requested snapshotId or branch does not exist or has expired."""


class PruningGateError(ValueError):
    """Raised when querying a largeTable without a partition or temporal window filter."""


class UnauthorizedAccessError(PermissionError):
    """Raised when ExecutionContext lacks a valid authenticated actor identity."""


class ForbiddenAccessError(PermissionError):
    """Raised when RLS or PII governance policy denies the operation."""


class QuotaExceededError(RuntimeError):
    """Raised when FinOps byte budget or actor rate-limit is exceeded."""


@dataclass
class ExecutionContext:
    actor_type: str  # 'human' | 'agent'
    actor_id: str
    tenant_id: str
    user_permissions: set[str] = field(default_factory=set)


@dataclass
class ObjectQuery:
    object_type: str
    properties: list[str] | None = None
    filters: list[dict[str, Any]] = field(default_factory=list)
    window: dict[str, str] | None = None
    traverse: dict[str, Any] | None = None
    limit: int = 100
    snapshot_id: str | None = None
    branch: str = "main"


@dataclass
class BatchExportQuery:
    object_type: str
    properties: list[str]
    snapshot_id: str
    filters: list[dict[str, Any]] = field(default_factory=list)
    window: dict[str, str] | None = None
    branch: str = "main"
    format: str = "arrow-ipc-stream"
    batch_size_rows: int = 1024
    max_bytes_scanned: int = 104_857_600
    pii_masking_mode: str = "enforce-ontology"  # 'enforce-ontology' | 'deterministic-hash'


@dataclass(frozen=True)
class OntologyInvariantIssue:
    code: str
    path: str
    message: str


_GS1_ALLOWED_LENGTHS: dict[str, set[int]] = {
    "GTIN": {8, 12, 13, 14},
    "GLN": {13},
    "SSCC": {18},
}


def validate_gs1_identifier(value: str, term: str = "GTIN") -> bool:
    """
    Validates GS1 Modulo-10 check digit (alternating weights 3 and 1 from right,
    excluding the trailing check digit) and canonical length for GTIN, GLN, or SSCC.
    """
    if not isinstance(value, str):
        return False
    digits = value.strip()
    if not digits.isdigit():
        return False
    normalized_term = term.strip().upper()
    allowed_lengths = _GS1_ALLOWED_LENGTHS.get(normalized_term)
    if allowed_lengths is not None and len(digits) not in allowed_lengths:
        return False
    if len(digits) < 8:
        return False

    body = digits[:-1]
    expected_check_digit = int(digits[-1])
    weighted_sum = 0
    for idx, ch in enumerate(reversed(body)):
        weight = 3 if idx % 2 == 0 else 1
        weighted_sum += int(ch) * weight
    computed_check_digit = (10 - (weighted_sum % 10)) % 10
    return computed_check_digit == expected_check_digit


def primary_key_parts(obj_def: dict[str, Any]) -> list[str]:
    pk = obj_def.get("primaryKey")
    if isinstance(pk, str):
        return [pk]
    if isinstance(pk, list):
        return list(pk)
    return []


def validate_ontology_invariants(ontology: dict[str, Any]) -> list[OntologyInvariantIssue]:
    """
    Imperative cross-reference validator complementing schemas/ontology.schema.json.
    Verifies referential integrity across objectTypes, groups, links, bindings
    (strict columns XOR unbound completeness), SCD2 temporal properties, and semanticViews.
    """
    issues: list[OntologyInvariantIssue] = []
    object_types: dict[str, Any] = ontology.get("objectTypes", {})
    groups: dict[str, Any] = ontology.get("groups", {})
    links: dict[str, Any] = ontology.get("links", {})
    bindings: dict[str, Any] = ontology.get("bindings", {})
    semantic_views: dict[str, Any] = ontology.get("semanticViews", {})

    for obj_name, obj_def in object_types.items():
        props: dict[str, Any] = obj_def.get("properties", {})
        for pk_part in primary_key_parts(obj_def):
            if pk_part not in props:
                issues.append(
                    OntologyInvariantIssue(
                        code="UNKNOWN_PRIMARY_KEY",
                        path=f"objectTypes.{obj_name}.primaryKey",
                        message=f"primaryKey component '{pk_part}' is not declared in {obj_name}.properties",
                    )
                )

        grp = obj_def.get("group")
        if grp is not None and groups and grp not in groups:
            issues.append(
                OntologyInvariantIssue(
                    code="UNKNOWN_GROUP",
                    path=f"objectTypes.{obj_name}.group",
                    message=f"group '{grp}' is not declared in top-level groups",
                )
            )

        rls = obj_def.get("rlsPolicy")
        if isinstance(rls, dict):
            tenant_prop = rls.get("tenantProperty")
            if tenant_prop not in props:
                issues.append(
                    OntologyInvariantIssue(
                        code="UNKNOWN_RLS_PROPERTY",
                        path=f"objectTypes.{obj_name}.rlsPolicy.tenantProperty",
                        message=f"RLS tenantProperty '{tenant_prop}' is not declared in {obj_name}.properties",
                    )
                )

        temporal_mode = obj_def.get("temporalMode", "current_state")
        if temporal_mode in ("scd_type_2", "bitemporal"):
            for field_name in ("validFromProperty", "validToProperty"):
                t_prop = obj_def.get(field_name)
                if t_prop not in props:
                    issues.append(
                        OntologyInvariantIssue(
                            code="INVALID_SCD2_PROPERTY",
                            path=f"objectTypes.{obj_name}.{field_name}",
                            message=f"{field_name} '{t_prop}' is not declared in {obj_name}.properties",
                        )
                    )
                elif props[t_prop].get("type") not in ("date", "timestamp"):
                    issues.append(
                        OntologyInvariantIssue(
                            code="INVALID_SCD2_PROPERTY",
                            path=f"objectTypes.{obj_name}.{field_name}",
                            message=f"{field_name} '{t_prop}' must have type 'date' or 'timestamp'",
                        )
                    )
            is_curr = obj_def.get("isCurrentProperty")
            if is_curr is not None:
                if is_curr not in props:
                    issues.append(
                        OntologyInvariantIssue(
                            code="INVALID_SCD2_PROPERTY",
                            path=f"objectTypes.{obj_name}.isCurrentProperty",
                            message=f"isCurrentProperty '{is_curr}' is not declared in {obj_name}.properties",
                        )
                    )
                elif props[is_curr].get("type") != "boolean":
                    issues.append(
                        OntologyInvariantIssue(
                            code="INVALID_SCD2_PROPERTY",
                            path=f"objectTypes.{obj_name}.isCurrentProperty",
                            message=f"isCurrentProperty '{is_curr}' must have type 'boolean'",
                        )
                    )

    for link_name, link_def in links.items():
        src_name = link_def.get("source")
        tgt_name = link_def.get("target")
        if src_name not in object_types:
            issues.append(
                OntologyInvariantIssue(
                    code="UNKNOWN_LINK_ENDPOINT",
                    path=f"links.{link_name}.source",
                    message=f"Link '{link_name}' references unknown source objectType '{src_name}'",
                )
            )
            continue
        if tgt_name not in object_types:
            issues.append(
                OntologyInvariantIssue(
                    code="UNKNOWN_LINK_ENDPOINT",
                    path=f"links.{link_name}.target",
                    message=f"Link '{link_name}' references unknown target objectType '{tgt_name}'",
                )
            )
            continue

        src_props = object_types[src_name]["properties"]
        tgt_props = object_types[tgt_name]["properties"]
        src_key = link_def["joinKeys"]["source"]
        tgt_key = link_def["joinKeys"]["target"]

        if src_key not in src_props:
            issues.append(
                OntologyInvariantIssue(
                    code="UNKNOWN_LINK_PROPERTY",
                    path=f"links.{link_name}.joinKeys.source",
                    message=f"Link '{link_name}' source key '{src_key}' not in {src_name}.properties",
                )
            )
        if tgt_key not in tgt_props:
            issues.append(
                OntologyInvariantIssue(
                    code="UNKNOWN_LINK_PROPERTY",
                    path=f"links.{link_name}.joinKeys.target",
                    message=f"Link '{link_name}' target key '{tgt_key}' not in {tgt_name}.properties",
                )
            )
        if src_key in src_props and tgt_key in tgt_props:
            if src_props[src_key]["type"] != tgt_props[tgt_key]["type"]:
                issues.append(
                    OntologyInvariantIssue(
                        code="LINK_TYPE_MISMATCH",
                        path=f"links.{link_name}.joinKeys",
                        message=(
                            f"Link '{link_name}' joins incompatible types: "
                            f"{src_name}.{src_key} ({src_props[src_key]['type']}) != "
                            f"{tgt_name}.{tgt_key} ({tgt_props[tgt_key]['type']})"
                        ),
                    )
                )

    for env_name, env_bindings in bindings.items():
        if not isinstance(env_bindings, dict):
            continue
        for obj_name, bind_def in env_bindings.items():
            if obj_name not in object_types:
                issues.append(
                    OntologyInvariantIssue(
                        code="UNKNOWN_BINDING_ENTITY",
                        path=f"bindings.{env_name}.{obj_name}",
                        message=f"Binding references unknown objectType '{obj_name}'",
                    )
                )
                continue
            declared_props = set(object_types[obj_name]["properties"].keys())
            mapped_props = set(bind_def.get("columns", {}).keys())
            unbound_props = set(bind_def.get("unbound", []))

            for evidence_prop in sorted(set(bind_def.get("unboundEvidence", {})) - unbound_props):
                issues.append(
                    OntologyInvariantIssue(
                        code="UNKNOWN_UNBOUND_EVIDENCE",
                        path=f"bindings.{env_name}.{obj_name}.unboundEvidence.{evidence_prop}",
                        message=f"Evidence for '{evidence_prop}' has no matching entry in unbound",
                    )
                )
            for unknown_col in sorted(mapped_props - declared_props):
                issues.append(
                    OntologyInvariantIssue(
                        code="UNKNOWN_BINDING_PROPERTY",
                        path=f"bindings.{env_name}.{obj_name}.columns.{unknown_col}",
                        message=f"Binding column '{unknown_col}' is not declared in {obj_name}.properties",
                    )
                )
            for unknown_unb in sorted(unbound_props - declared_props):
                issues.append(
                    OntologyInvariantIssue(
                        code="UNKNOWN_UNBOUND_PROPERTY",
                        path=f"bindings.{env_name}.{obj_name}.unbound",
                        message=f"Unbound property '{unknown_unb}' is not declared in {obj_name}.properties",
                    )
                )
            for conflict_prop in sorted(mapped_props & unbound_props):
                issues.append(
                    OntologyInvariantIssue(
                        code="UNBOUND_CONFLICT",
                        path=f"bindings.{env_name}.{obj_name}",
                        message=f"Property '{conflict_prop}' cannot be both bound in columns and listed in unbound",
                    )
                )
            for missing_prop in sorted(declared_props - (mapped_props | unbound_props)):
                issues.append(
                    OntologyInvariantIssue(
                        code="UNBOUND_PROPERTY",
                        path=f"bindings.{env_name}.{obj_name}",
                        message=(
                            f"Property '{missing_prop}' in {obj_name} is neither bound in columns "
                            f"nor explicitly listed in unbound"
                        ),
                    )
                )

    for sv_name, sv_def in semantic_views.items():
        base_obj = sv_def.get("baseObjectType")
        src_objs = sv_def.get("sourceObjectTypes") or ([base_obj] if base_obj else [])
        for src_obj in src_objs:
            if src_obj not in object_types:
                issues.append(
                    OntologyInvariantIssue(
                        code="UNKNOWN_VIEW_SOURCE",
                        path=f"semanticViews.{sv_name}",
                        message=f"Semantic view '{sv_name}' references unknown objectType '{src_obj}'",
                    )
                )
        for jlink in sv_def.get("joinLinks", []):
            if jlink not in links:
                issues.append(
                    OntologyInvariantIssue(
                        code="UNKNOWN_VIEW_LINK",
                        path=f"semanticViews.{sv_name}.joinLinks",
                        message=f"Semantic view '{sv_name}' references unknown link '{jlink}'",
                    )
                )

    issues.extend(validate_concept_invariants(ontology))
    return issues


CONCEPT_KINDS = ("term", "metric", "entity", "dimension", "policy")
SYMMETRIC_RELATIONSHIP_TYPES = ("equivalent_to", "related_to")
ACYCLIC_RELATIONSHIP_TYPES = ("derives", "has_part", "is_a")
_RELATIONSHIP_SOURCE_KIND = {"applies_to": "policy", "measures": "metric", "classifies": "dimension"}


_RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$"
)


def _is_rfc3339_date_time(value: object) -> bool:
    if not isinstance(value, str):
        return True  # format assertions only apply to strings (JSON Schema semantics)
    if not _RFC3339_RE.match(value):
        return False
    try:
        datetime.fromisoformat(value.replace("z", "Z").replace("Z", "+00:00").replace("t", "T"))
    except ValueError:
        return False
    return True


def governed_format_checker() -> jsonschema.FormatChecker:
    """FormatChecker with 'email' plus a dependency-free RFC 3339 'date-time' check (GAL-010)."""
    checker = jsonschema.FormatChecker()
    checker.checks("date-time")(_is_rfc3339_date_time)
    return checker


def normalize_term(text: Any) -> str:
    """Canonical comparison key for labels and synonyms (NFKC + collapsed whitespace + casefold)."""
    return " ".join(unicodedata.normalize("NFKC", str(text)).split()).casefold()


_FORMULA_TOKEN_RE = re.compile(r"'(?:[^']|'')*'|[A-Za-z0-9_$.]+|\S")
_FORMULA_WORD_RE = re.compile(r"[A-Za-z0-9_$.]+")


def canonical_formula(text: Any) -> str:
    """Canonical formula key (GAL-004).

    String literals '...' (with '' escapes) are kept verbatim; everything else is casefolded.
    Punctuation joins without spaces; adjacent word/identifier tokens keep exactly one space,
    so COUNT(DISTINCT x) != COUNT(distinctx). An unterminated literal fails closed by being
    kept verbatim as the remaining text.
    """
    source = unicodedata.normalize("NFKC", str(text))
    out: list[str] = []
    prev_word = False
    pos = 0
    while pos < len(source):
        if source[pos].isspace():
            pos += 1
            continue
        match = _FORMULA_TOKEN_RE.match(source, pos)
        token = match.group(0) if match else source[pos:]
        if token == "'":  # unterminated literal: keep the rest verbatim
            token = source[pos:]
        pos += len(token)
        is_literal = token.startswith("'")
        is_word = not is_literal and bool(_FORMULA_WORD_RE.fullmatch(token))
        if is_word and prev_word:
            out.append(" ")
        out.append(token if is_literal else token.casefold())
        prev_word = is_word
    return "".join(out)


def _issue(code: str, path: str, message: str) -> OntologyInvariantIssue:
    return OntologyInvariantIssue(code=code, path=path, message=message)


def validate_concept_invariants(ontology: dict[str, Any]) -> list[OntologyInvariantIssue]:
    """REQ-002: anti-drift and graph-quality invariants over businessConcepts (K) and conceptRelationships (C)."""
    concepts = ontology.get("businessConcepts") or {}
    relationships = ontology.get("conceptRelationships") or {}
    if not isinstance(concepts, dict) or not isinstance(relationships, dict):
        return [_issue("INVALID_CONCEPT_SECTION", "businessConcepts", "Concept sections must be JSON objects")]
    issues: list[OntologyInvariantIssue] = []
    groups: dict[str, Any] = ontology.get("groups") or {}
    object_types: dict[str, Any] = ontology.get("objectTypes") or {}
    semantic_views: dict[str, Any] = ontology.get("semanticViews") or {}

    # 1. Domain integrity, metric-only fields and representation anchoring
    for cid in sorted(concepts):
        cdef = concepts[cid]
        path = f"businessConcepts.{cid}"
        if cdef.get("group") not in groups:
            issues.append(_issue("UNKNOWN_CONCEPT_GROUP", f"{path}.group",
                                 f"group '{cdef.get('group')}' is not declared in top-level groups"))
        if cdef.get("kind") != "metric":
            for field_name in ("formula", "exclusions"):
                if field_name in cdef:
                    issues.append(_issue("METRIC_ONLY_FIELD", f"{path}.{field_name}",
                                         f"'{field_name}' is only allowed when kind == 'metric'"))
        issues.extend(_validate_representation(cid, cdef, object_types, semantic_views))

    # 2. Intra-domain label/synonym uniqueness among non-deprecated concepts
    owners_by_key: dict[tuple[str, str], tuple[str, str]] = {}
    for cid in sorted(concepts):
        cdef = concepts[cid]
        if cdef.get("lifecycleStatus") == "deprecated":
            continue
        grp = str(cdef.get("group"))
        terms = [("label", cdef.get("label", ""))] + [("synonym", s) for s in cdef.get("synonyms", [])]
        seen_local: set[str] = set()
        for role, raw in terms:
            key = normalize_term(raw)
            if key in seen_local:
                continue
            seen_local.add(key)
            prev = owners_by_key.get((grp, key))
            if prev is None:
                owners_by_key[(grp, key)] = (cid, role)
                continue
            code = "CONCEPT_LABEL_COLLISION" if role == "label" and prev[1] == "label" else "CONCEPT_SYNONYM_COLLISION"
            issues.append(_issue(code, path_of(cid),
                                 f"{role} '{raw}' collides with {prev[1]} of '{prev[0]}' in group '{grp}'"))

    # 3. Graph integrity
    seen_edges: set[tuple[Any, Any, Any]] = set()
    for rid in sorted(relationships):
        rdef = relationships[rid]
        path = f"conceptRelationships.{rid}"
        src, tgt, rtype = rdef.get("source"), rdef.get("target"), rdef.get("type")
        if (rtype == "custom") != ("label" in rdef):
            issues.append(_issue("CUSTOM_LABEL_RULE", f"{path}.label",
                                 "label is required for 'custom' and forbidden for canonical types"))
        missing = sorted(str(end) for end in (src, tgt) if end not in concepts)
        if missing:
            issues.append(_issue("UNKNOWN_RELATIONSHIP_ENDPOINT", path,
                                 f"Relationship '{rid}' references unknown concept(s) {missing}"))
            continue
        if src == tgt:
            issues.append(_issue("SELF_RELATIONSHIP", path, f"Relationship '{rid}' links '{src}' to itself"))
            continue
        edge = (src, tgt, rtype)
        if edge in seen_edges or (rtype in SYMMETRIC_RELATIONSHIP_TYPES and (tgt, src, rtype) in seen_edges):
            issues.append(_issue("DUPLICATE_RELATIONSHIP", path, f"Duplicate relationship {edge}"))
        seen_edges.add(edge)
        if rdef.get("lifecycleStatus") == "active":
            for end in (src, tgt):
                if concepts[end].get("lifecycleStatus") != "active":
                    issues.append(_issue("INACTIVE_RELATIONSHIP_ENDPOINT", path,
                                         f"Active relationship '{rid}' connects non-active concept '{end}'"))
        required_kind = _RELATIONSHIP_SOURCE_KIND.get(str(rtype))
        if required_kind is not None and concepts[src].get("kind") != required_kind:
            issues.append(_issue("RELATIONSHIP_ROLE_MISMATCH", f"{path}.source",
                                 f"'{rtype}' requires source.kind == '{required_kind}'"))

    # 4. Active metrics must be anchored to a semanticMetric or derived from an active governed metric
    for cid in sorted(concepts):
        cdef = concepts[cid]
        if cdef.get("kind") != "metric" or cdef.get("lifecycleStatus") != "active":
            continue
        if (cdef.get("representation") or {}).get("targetKind") == "semanticMetric":
            continue
        if not _has_active_metric_input(cid, concepts, relationships):
            issues.append(_issue("ORPHAN_ACTIVE_METRIC", path_of(cid),
                                 f"Active metric '{cid}' has no semanticMetric anchor nor active incoming 'derives'"))

    # 5. Strict DAG on derives / has_part / is_a
    for rtype in ACYCLIC_RELATIONSHIP_TYPES:
        cycle = _find_cycle(relationships, rtype)
        if cycle:
            issues.append(_issue("CONCEPT_CYCLE", f"conceptRelationships[{rtype}]",
                                 f"Cycle detected in '{rtype}' subgraph: {' -> '.join(cycle)}"))
    return issues


def path_of(cid: str) -> str:
    return f"businessConcepts.{cid}"


def _has_active_metric_input(cid: str, concepts: dict[str, Any], relationships: dict[str, Any]) -> bool:
    for rdef in relationships.values():
        source = concepts.get(rdef.get("source")) or {}
        if (
            rdef.get("type") == "derives"
            and rdef.get("target") == cid
            and rdef.get("lifecycleStatus") == "active"
            and source.get("kind") == "metric"
            and source.get("lifecycleStatus") == "active"
        ):
            return True
    return False


def _validate_representation(
    cid: str, cdef: dict[str, Any], object_types: dict[str, Any], semantic_views: dict[str, Any]
) -> list[OntologyInvariantIssue]:
    rep = cdef.get("representation")
    if rep is None:
        return []
    path = f"businessConcepts.{cid}.representation"
    kind = rep.get("targetKind")
    if kind in ("objectType", "property"):
        obj = object_types.get(rep.get("objectType"))
        if obj is None:
            return [_issue("UNKNOWN_REPRESENTATION_TARGET", path, f"objectType '{rep.get('objectType')}' does not exist")]
        if kind == "property" and rep.get("property") not in obj.get("properties", {}):
            return [_issue("UNKNOWN_REPRESENTATION_TARGET", path,
                           f"property '{rep.get('objectType')}.{rep.get('property')}' does not exist")]
        return []
    if kind == "semanticMetric":
        metric = (semantic_views.get(rep.get("semanticView")) or {}).get("metrics", {}).get(rep.get("metric"))
        if metric is None:
            return [_issue("UNKNOWN_REPRESENTATION_TARGET", path,
                           f"semantic metric '{rep.get('semanticView')}.{rep.get('metric')}' does not exist")]
        if "formula" in cdef and canonical_formula(cdef["formula"]) != canonical_formula(metric.get("expression", "")):
            return [_issue("FORMULA_DRIFT", f"businessConcepts.{cid}.formula",
                           "formula diverges from the governed semantic metric expression")]
        return []
    return [_issue("UNKNOWN_REPRESENTATION_TARGET", path, f"unsupported targetKind '{kind}'")]


def _find_cycle(relationships: dict[str, Any], rtype: str) -> list[str]:
    """Iterative, deterministic DFS returning the first cycle in the rtype subgraph, or []."""
    adjacency: dict[str, list[str]] = {}
    for rid in sorted(relationships):
        rdef = relationships[rid]
        if rdef.get("type") == rtype:
            adjacency.setdefault(str(rdef.get("source")), []).append(str(rdef.get("target")))
    state: dict[str, int] = {}  # 1 = on current path, 2 = fully explored
    for root in sorted(adjacency):
        if root in state:
            continue
        stack: list[list[Any]] = [[root, 0]]
        state[root] = 1
        while stack:
            node, idx = stack[-1]
            children = adjacency.get(node, [])
            if idx >= len(children):
                stack.pop()
                state[node] = 2
                continue
            stack[-1][1] = idx + 1
            child = children[idx]
            if state.get(child) == 1:
                path = [entry[0] for entry in stack]
                return path[path.index(child):] + [child]
            if child not in state:
                state[child] = 1
                stack.append([child, 0])
    return []


def owner_role(owner: Any) -> str:
    """Local alias before '@' (never the email domain)."""
    local = str(owner or "").strip().split("@", 1)[0]
    return local or "unassigned"


# Strict: every '@' plus the following non-space run (domain, IP-literal, '@@...') is dropped,
# so RFC forms like x@[10.0.0.1], "john doe"@corp.example or a@@b.co never keep an '@'.
_EMAIL_DOMAIN_RE = re.compile(r"@+\S*")


def redact_emails(text: str) -> str:
    """Strips every '@' and the domain run after it, keeping only the local alias."""
    return _EMAIL_DOMAIN_RE.sub("", text)


def public_concept(cid: str, cdef: dict[str, Any]) -> dict[str, Any]:
    """Logical, PII-free and binding-free projection of a business concept."""
    out: dict[str, Any] = {
        "id": cid,
        "kind": cdef["kind"],
        "label": redact_emails(cdef["label"]),
        "description": redact_emails(cdef["description"]),
        "group": cdef["group"],
        "ownerRole": owner_role(cdef.get("owner")),
        "lifecycleStatus": cdef["lifecycleStatus"],
        "synonyms": [redact_emails(x) for x in cdef.get("synonyms", [])],
    }
    if cdef["kind"] == "metric":
        for key in ("formula", "exclusions"):
            if key in cdef:
                out[key] = redact_emails(cdef[key]) if isinstance(cdef[key], str) else [redact_emails(x) for x in cdef[key]]
    if isinstance(cdef.get("representation"), dict):
        out["representation"] = dict(cdef["representation"])
    return out


def active_concept_graph(ontology: dict[str, Any]) -> dict[str, Any]:
    """Only active concepts and active relationships between active concepts (sorted, deterministic)."""
    concepts: dict[str, Any] = ontology.get("businessConcepts") or {}
    relationships: dict[str, Any] = ontology.get("conceptRelationships") or {}
    active = {cid: c for cid, c in concepts.items() if c.get("lifecycleStatus") == "active"}
    rels: list[dict[str, Any]] = []
    for rid in sorted(relationships):
        rdef = relationships[rid]
        if rdef.get("lifecycleStatus") != "active":
            continue
        if rdef.get("source") not in active or rdef.get("target") not in active:
            continue
        entry = {"id": rid, "source": rdef["source"], "target": rdef["target"], "type": rdef["type"]}
        for key in ("label", "rationale"):
            if key in rdef:
                entry[key] = redact_emails(rdef[key])
        rels.append(entry)
    return {"concepts": [public_concept(cid, active[cid]) for cid in sorted(active)], "relationships": rels}


class SDLEngine:
    MAX_POLICY_LIMIT = 10_000
    _HMAC_PII_SALT = b"sdl-governed-pseudonymization-v1"

    def __init__(self, ontology_path: Path, schema_path: Path, binding_env: str | None = None) -> None:
        self.ontology = json.loads(ontology_path.read_text(encoding="utf-8"))
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator(schema, format_checker=governed_format_checker()).validate(self.ontology)
        invariant_issues = validate_ontology_invariants(self.ontology)
        if invariant_issues:
            summary = "; ".join(f"[{iss.code}] {iss.path}: {iss.message}" for iss in invariant_issues)
            raise OntologyValidationError(f"Ontology cross-reference invariant failure: {summary}")

        self.binding_env = self._resolve_binding_env(binding_env)
        self._compile_mappings()
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        # Branch -> ordered list of snapshot_ids; snapshot_id -> entity rows
        self.branches: dict[str, list[str]] = {"main": ["snap_001"]}
        self.snapshots: dict[str, dict[str, list[dict[str, Any]]]] = {"snap_001": {}}
        # Append-only audit trail of governed agent reasoning calls (REQ-003)
        self.agent_traces: list[dict[str, Any]] = []

    def close(self) -> None:
        """Closes the in-memory SQLite connection (idempotent)."""
        conn = getattr(self, "conn", None)
        if conn is not None:
            conn.close()
            self.conn = None  # type: ignore[assignment]

    def __enter__(self) -> "SDLEngine":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def __del__(self) -> None:
        # Safety net only: callers should use close() / the context manager explicitly.
        self.close()

    def _resolve_binding_env(self, requested: str | None) -> str:
        envs: dict[str, Any] = self.ontology["bindings"]
        if requested is not None:
            if requested not in envs:
                raise OntologyValidationError(f"Unknown binding_env '{requested}'")
            return requested
        if "iceberg-prod" in envs:
            return "iceberg-prod"
        if not envs:
            raise OntologyValidationError("Ontology declares no bindings environment")
        return next(iter(envs))

    def _compile_mappings(self) -> None:
        self.object_types = self.ontology["objectTypes"]
        self.links = self.ontology.get("links", {})
        self.bindings = self.ontology["bindings"][self.binding_env]
        for obj_name, binding in self.bindings.items():
            if obj_name not in self.object_types:
                raise OntologyValidationError(f"Binding references unknown objectType: {obj_name}")
            declared_props = set(self.object_types[obj_name]["properties"].keys())
            for logical_prop in binding["columns"]:
                if logical_prop not in declared_props:
                    raise OntologyValidationError(
                        f"Binding column '{logical_prop}' not declared in {obj_name}"
                    )

    def seed_initial_snapshot(
        self,
        orders: list[dict[str, Any]],
        shipments: list[dict[str, Any]],
        customers: list[dict[str, Any]] | None = None,
    ) -> None:
        self.snapshots["snap_001"]["Order"] = [dict(r) for r in orders]
        self.snapshots["snap_001"]["Shipment"] = [dict(r) for r in shipments]
        if customers is not None:
            self.snapshots["snap_001"]["Customer"] = [dict(r) for r in customers]

    def create_wap_branch(self, branch_name: str, from_branch: str = "main") -> str:
        if branch_name in self.branches:
            raise ValueError(f"Branch '{branch_name}' already exists")
        head_snap = self.branches[from_branch][-1]
        self.branches[branch_name] = [head_snap]
        return head_snap

    def write_to_branch(self, branch_name: str, object_type: str, new_rows: list[dict[str, Any]]) -> str:
        if branch_name == "main":
            raise PermissionError("Direct writes to 'main' are forbidden; use a WAP branch.")
        if branch_name not in self.branches:
            raise ValueError(f"Unknown branch: {branch_name}")
        prev_snap = self.branches[branch_name][-1]
        new_snap = f"snap_{len(self.snapshots) + 1:03d}"
        copied_state = {k: [dict(r) for r in v] for k, v in self.snapshots[prev_snap].items()}
        copied_state.setdefault(object_type, []).extend([dict(r) for r in new_rows])
        self.snapshots[new_snap] = copied_state
        self.branches[branch_name].append(new_snap)
        return new_snap

    def audit_and_fast_forward(self, branch_name: str, object_type: str) -> tuple[bool, str]:
        """Audit Gate: enforces non-null/unique PK and GS1 Modulo-10 standards before fast-forward."""
        head_snap = self.branches[branch_name][-1]
        rows = self.snapshots[head_snap].get(object_type, [])
        obj_def = self.object_types[object_type]
        col_map = self.bindings[object_type]["columns"]
        pk_cols = []
        for pk_part in primary_key_parts(obj_def):
            if pk_part not in col_map:
                raise OntologyValidationError(f"Primary key '{pk_part}' of {object_type} is not bound")
            pk_cols.append(col_map[pk_part])

        gs1_checks: list[tuple[str, str, str]] = []
        for prop_name, prop_def in obj_def["properties"].items():
            std = prop_def.get("standard")
            if isinstance(std, dict) and std.get("system") == "GS1" and prop_name in col_map:
                term = str(std.get("term", "")).strip().upper()
                if term in _GS1_ALLOWED_LENGTHS:
                    gs1_checks.append((prop_name, col_map[prop_name], term))

        seen: set[Any] = set()
        for row in rows:
            pk_val = tuple(row.get(c) for c in pk_cols)
            if any(v is None or v == "" for v in pk_val):
                return False, "AUDIT_FAILED: NULL_PRIMARY_KEY"
            if pk_val in seen:
                return False, f"AUDIT_FAILED: DUPLICATE_PRIMARY_KEY ({', '.join(str(v) for v in pk_val)})"
            seen.add(pk_val)

            for prop_name, phys_col, gs1_term in gs1_checks:
                raw_gs1 = row.get(phys_col)
                if raw_gs1 is not None and str(raw_gs1).strip() != "":
                    if not validate_gs1_identifier(str(raw_gs1), gs1_term):
                        return False, f"AUDIT_FAILED: INVALID_GS1_{gs1_term} ({prop_name}={raw_gs1})"

        # Atomic fast-forward (metadata-only pointer advance)
        self.branches["main"].append(head_snap)
        return True, head_snap

    def _validate_actor_and_rls(self, obj_def: dict[str, Any], ctx: ExecutionContext) -> None:
        if ctx is None or not str(ctx.actor_id).strip():
            raise UnauthorizedAccessError("Authenticated actor_id is required")
        if "deny:all" in ctx.user_permissions:
            raise UnauthorizedAccessError("Actor lacks nominal query permission")
        rls = obj_def.get("rlsPolicy", {})
        if rls.get("required") and not str(ctx.tenant_id).strip():
            raise ForbiddenAccessError("RLS policy requires a valid tenant_id")

    @classmethod
    def _mask_value(cls, val: Any, policy: str) -> str:
        text = str(val)
        if policy == "hash":
            digest = hmac.new(cls._HMAC_PII_SALT, text.encode("utf-8"), hashlib.sha256).hexdigest()
            return f"hmac:{digest[:16]}"
        if policy == "partial":
            if "@" in text:
                local, _, domain = text.partition("@")
                prefix = local[0] if local else "*"
                return f"{prefix}***@{domain}"
            return f"{text[:2]}***" if len(text) > 2 else "***"
        return "***REDACTED***"

    def _build_query_plan(
        self,
        object_type: str,
        requested_props: list[str] | None,
        filters: list[dict[str, Any]],
        window: dict[str, str] | None,
        snapshot_id: str | None,
        branch: str,
        ctx: ExecutionContext,
    ) -> tuple[dict[str, Any], dict[str, Any], list[str], str, str, list[Any]]:
        if object_type not in self.object_types or object_type not in self.bindings:
            raise OntologyValidationError(f"Unknown objectType: {object_type}")
        if branch not in self.branches:
            raise OntologyValidationError(f"Unknown branch: {branch}")

        obj_def = self.object_types[object_type]
        self._validate_actor_and_rls(obj_def, ctx)

        binding = self.bindings[object_type]
        col_map: dict[str, str] = binding["columns"]
        props = list(requested_props) if requested_props else list(col_map.keys())
        if not props:
            raise OntologyValidationError("At least one property must be selected")

        for prop in props:
            if prop not in col_map:
                raise OntologyValidationError(
                    f"Property '{prop}' is not in ontology whitelist for {object_type}"
                )

        snap_id = snapshot_id or self.branches[branch][-1]
        if snap_id not in self.snapshots:
            raise SnapshotNotFoundError(f"Snapshot '{snap_id}' not found or expired")

        # Pruning Gate for largeTable entities (> 10 GB)
        if obj_def.get("largeTable", False):
            partition_phys = set(binding.get("partitionColumns", []))
            if binding["freshnessColumn"] is not None:
                partition_phys.add(binding["freshnessColumn"])
            has_pruning_filter = window is not None or any(
                flt.get("property") in col_map and col_map[flt["property"]] in partition_phys
                for flt in filters
            )
            if not has_pruning_filter:
                raise PruningGateError(
                    f"Pruning gate rejected unpartitioned scan on largeTable '{object_type}'"
                )

        raw_rows = self.snapshots[snap_id].get(object_type, [])
        phys_cols = list(col_map.values())
        cur = self.conn.cursor()
        cur.execute("DROP TABLE IF EXISTS _sdl_tmp")
        col_defs = ", ".join(f'"{c}" TEXT' for c in phys_cols)
        cur.execute(f"CREATE TEMP TABLE _sdl_tmp ({col_defs})")
        if raw_rows:
            placeholders = ", ".join("?" for _ in phys_cols)
            cur.executemany(
                f"INSERT INTO _sdl_tmp VALUES ({placeholders})",
                [[str(r.get(c)) if r.get(c) is not None else None for c in phys_cols] for r in raw_rows],
            )

        where_clauses: list[str] = []
        params: list[Any] = []

        rls = obj_def.get("rlsPolicy", {})
        if rls.get("required"):
            tenant_phys = col_map[rls["tenantProperty"]]
            where_clauses.append(f'"{tenant_phys}" = ?')
            params.append(ctx.tenant_id)

        if window is not None:
            w_prop = window.get("property", "")
            if w_prop not in col_map:
                raise OntologyValidationError(
                    f"Window property '{w_prop}' is not in ontology whitelist"
                )
            w_phys = col_map[w_prop]
            where_clauses.append(f'"{w_phys}" >= ? AND "{w_phys}" <= ?')
            params.extend([str(window["from"]), str(window["to"])])

        for flt in filters:
            prop = flt.get("property", "")
            if prop not in col_map:
                raise OntologyValidationError(
                    f"Filter property '{prop}' is not in ontology whitelist"
                )
            phys = col_map[prop]
            prop_type = obj_def["properties"][prop]["type"]
            is_numeric = prop_type in ("number", "integer")
            col_expr = f'CAST("{phys}" AS REAL)' if is_numeric else f'"{phys}"'
            op = flt.get("op")
            val = flt.get("value")

            if op == "eq":
                where_clauses.append(f'"{phys}" = ?')
                params.append(str(val))
            elif op == "neq":
                where_clauses.append(f'"{phys}" != ?')
                params.append(str(val))
            elif op == "gte":
                where_clauses.append(f"{col_expr} >= ?")
                params.append(float(val) if is_numeric else str(val))
            elif op == "lte":
                where_clauses.append(f"{col_expr} <= ?")
                params.append(float(val) if is_numeric else str(val))
            elif op == "in":
                if not isinstance(val, list) or not val:
                    raise OntologyValidationError("Filter op 'in' requires a non-empty list")
                ph = ", ".join("?" for _ in val)
                where_clauses.append(f'"{phys}" IN ({ph})')
                params.extend(str(item) for item in val)
            elif op == "between":
                if not isinstance(val, (list, tuple)) or len(val) != 2:
                    raise OntologyValidationError("Filter op 'between' requires a 2-element range")
                where_clauses.append(f"{col_expr} BETWEEN ? AND ?")
                if is_numeric:
                    params.extend([float(val[0]), float(val[1])])
                else:
                    params.extend([str(val[0]), str(val[1])])
            elif op == "is_null":
                where_clauses.append(f'"{phys}" IS NULL')
            elif op == "is_not_null":
                where_clauses.append(f'"{phys}" IS NOT NULL')
            else:
                raise OntologyValidationError(f"Unsupported filter op: {op}")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        return obj_def, binding, props, snap_id, where_sql, params

    def fetch(self, query: ObjectQuery, ctx: ExecutionContext) -> dict[str, Any]:
        if query.limit < 1:
            raise OntologyValidationError("Query limit must be >= 1")

        obj_def, binding, props, snap_id, where_sql, params = self._build_query_plan(
            object_type=query.object_type,
            requested_props=query.properties,
            filters=query.filters,
            window=query.window,
            snapshot_id=query.snapshot_id,
            branch=query.branch,
            ctx=ctx,
        )
        col_map = binding["columns"]
        effective_limit = min(query.limit, self.MAX_POLICY_LIMIT)

        # Include join source key internally if 1-hop traversal is requested
        traverse_cfg = query.traverse
        extra_source_key: str | None = None
        if traverse_cfg is not None:
            link_name = traverse_cfg.get("link", "")
            if link_name not in self.links:
                raise OntologyValidationError(f"Unknown ontology link: {link_name}")
            if traverse_cfg.get("maxDepth") != 1:
                raise OntologyValidationError("Only bounded 1-hop traversal (maxDepth=1) is allowed")
            link_def = self.links[link_name]
            if link_def["source"] != query.object_type:
                raise OntologyValidationError(
                    f"Link '{link_name}' starts at '{link_def['source']}', not '{query.object_type}'"
                )
            src_key = link_def["joinKeys"]["source"]
            if src_key not in props:
                extra_source_key = src_key

        select_props = [*props, extra_source_key] if extra_source_key else list(props)
        select_sql = ", ".join(f'"{col_map[p]}" AS "{p}"' for p in select_props)

        cur = self.conn.cursor()
        cur.execute(
            f"SELECT {select_sql} FROM _sdl_tmp {where_sql} LIMIT ?",
            [*params, effective_limit + 1],
        )
        raw_fetched = [dict(r) for r in cur.fetchall()]
        truncated = len(raw_fetched) > effective_limit
        fetched = raw_fetched[:effective_limit]

        # Server-side PII Masking
        pii_masked: list[str] = []
        can_read_pii = "pii:read" in ctx.user_permissions
        for prop in props:
            prop_def = obj_def["properties"][prop]
            if prop_def["sensitivity"] == "pii" and not can_read_pii:
                pii_masked.append(prop)
                policy = prop_def.get("maskingPolicy", "redact")
                if policy == "none":
                    policy = "redact"
                for row in fetched:
                    if row[prop] is not None:
                        row[prop] = self._mask_value(row[prop], policy)

        # Optional 1-hop governed traversal
        if traverse_cfg is not None:
            link_name = traverse_cfg["link"]
            link_def = self.links[link_name]
            target_type = link_def["target"]
            target_props = traverse_cfg.get("targetProperties", [])
            src_key = link_def["joinKeys"]["source"]
            tgt_key = link_def["joinKeys"]["target"]
            target_select = list(dict.fromkeys([*target_props, tgt_key]))

            target_res = self.fetch(
                ObjectQuery(
                    object_type=target_type,
                    properties=target_select,
                    limit=self.MAX_POLICY_LIMIT,
                    snapshot_id=snap_id,
                    branch=query.branch,
                ),
                ctx,
            )
            for masked_tprop in target_res["piiColumnsMasked"]:
                if masked_tprop in target_props:
                    pii_masked.append(f"{link_name}.{masked_tprop}")

            target_index: dict[Any, list[dict[str, Any]]] = {}
            for trow in target_res["rows"]:
                k_val = trow.get(tgt_key)
                projected = {tp: trow.get(tp) for tp in target_props}
                target_index.setdefault(k_val, []).append(projected)

            is_to_one = link_def["cardinality"] in ("1:1", "N:1")
            for row in fetched:
                fk_val = row.get(src_key)
                matches = target_index.get(fk_val, [])
                row[link_name] = (matches[0] if matches else None) if is_to_one else matches
                if extra_source_key:
                    row.pop(extra_source_key, None)

        payload_hash = hashlib.sha256(
            json.dumps(fetched, sort_keys=True).encode("utf-8")
        ).hexdigest()

        return {
            "objectType": query.object_type,
            "snapshotId": snap_id,
            "branch": query.branch,
            "rows": fetched,
            "rowCount": len(fetched),
            "truncated": truncated,
            "piiColumnsMasked": pii_masked,
            "sha256": payload_hash,
        }

    def check_freshness(
        self,
        object_type: str,
        ctx: ExecutionContext,
        reference_time_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if object_type not in self.object_types or object_type not in self.bindings:
            raise OntologyValidationError(f"Unknown objectType: {object_type}")

        obj_def = self.object_types[object_type]
        self._validate_actor_and_rls(obj_def, ctx)
        binding = self.bindings[object_type]
        freshness_col = binding["freshnessColumn"]
        col_map = binding["columns"]

        head_snap = self.branches["main"][-1]
        rows = self.snapshots[head_snap].get(object_type, [])

        rls = obj_def.get("rlsPolicy", {})
        if rls.get("required"):
            tenant_phys = col_map[rls["tenantProperty"]]
            rows = [r for r in rows if r.get(tenant_phys) == ctx.tenant_id]

        sla_minutes = int(obj_def["freshnessSlaMinutes"])
        now_dt = reference_time_utc or datetime.now(timezone.utc)
        latest_ts: str | None = None
        within_sla = obj_def.get("status", "healthy") != "deprecated"
        if freshness_col is not None:
            timestamps = [str(r[freshness_col]) for r in rows if r.get(freshness_col)]
            latest_ts = max(timestamps) if timestamps else None
            within_sla = False
            if latest_ts is not None:
                parsed_dt = datetime.fromisoformat(latest_ts.replace("Z", "+00:00"))
                age_minutes = (now_dt - parsed_dt).total_seconds() / 60.0
                within_sla = age_minutes <= sla_minutes

        declared_status = obj_def.get("status", "healthy")
        if declared_status == "deprecated":
            effective_status = "deprecated"
        elif not within_sla:
            effective_status = "degraded"
        else:
            effective_status = declared_status

        return {
            "objectType": object_type,
            "status": effective_status,
            "latestTimestampUtc": latest_ts,
            "slaMinutes": sla_minutes,
            "withinSla": within_sla,
        }

    def export_batch(
        self,
        query: BatchExportQuery,
        ctx: ExecutionContext,
    ) -> dict[str, Any]:
        """
        Governed ML / Data Science columnar batch stream export.
        Bypasses the 10,000-row JSON cap while enforcing mandatory Snapshot Pinning,
        RLS, server-side PII masking/deterministic hashing, and maxBytesScanned FinOps budget.
        """
        if not query.snapshot_id or not str(query.snapshot_id).strip():
            raise OntologyValidationError(
                "BatchExportQuery requires an explicit snapshotId for ML reproducibility"
            )
        if query.batch_size_rows < 1:
            raise OntologyValidationError("batch_size_rows must be >= 1")
        if query.max_bytes_scanned < 1:
            raise OntologyValidationError("max_bytes_scanned must be >= 1")

        obj_def, binding, props, snap_id, where_sql, params = self._build_query_plan(
            object_type=query.object_type,
            requested_props=query.properties,
            filters=query.filters,
            window=query.window,
            snapshot_id=query.snapshot_id,
            branch=query.branch,
            ctx=ctx,
        )
        col_map = binding["columns"]
        select_sql = ", ".join(f'"{col_map[p]}" AS "{p}"' for p in props)

        cur = self.conn.cursor()
        cur.execute(f"SELECT {select_sql} FROM _sdl_tmp {where_sql}", params)

        can_read_pii = "pii:read" in ctx.user_permissions
        pii_props: dict[str, str] = {}
        for prop in props:
            prop_def = obj_def["properties"][prop]
            if prop_def["sensitivity"] == "pii" and not can_read_pii:
                if query.pii_masking_mode == "deterministic-hash":
                    pii_props[prop] = "hash"
                else:
                    policy = prop_def.get("maskingPolicy", "redact")
                    pii_props[prop] = "redact" if policy == "none" else policy

        def _chunk_iterator() -> Iterator[dict[str, Any]]:
            bytes_scanned = 0
            chunk_idx = 0
            while True:
                batch = cur.fetchmany(query.batch_size_rows)
                if not batch:
                    break
                rows_out = [dict(r) for r in batch]
                for prop, policy in pii_props.items():
                    for row in rows_out:
                        if row[prop] is not None:
                            row[prop] = self._mask_value(row[prop], policy)

                # Columnar batch representation (property -> column vector) encoded as UTF-8 bytes
                columnar_batch = {p: [r[p] for r in rows_out] for p in props}
                payload_bytes = json.dumps(columnar_batch, separators=(",", ":")).encode("utf-8")
                bytes_scanned += len(payload_bytes)
                if bytes_scanned > query.max_bytes_scanned:
                    raise QuotaExceededError(
                        f"Batch export exceeded maxBytesScanned budget ({query.max_bytes_scanned} bytes)"
                    )
                yield {
                    "chunkIndex": chunk_idx,
                    "rowCount": len(rows_out),
                    "byteLength": len(payload_bytes),
                    "columns": columnar_batch,
                    "payload": payload_bytes,
                }
                chunk_idx += 1

        return {
            "objectType": query.object_type,
            "snapshotId": snap_id,
            "branch": query.branch,
            "format": query.format,
            "rlsEnforced": bool(obj_def.get("rlsPolicy", {}).get("required", False)),
            "piiColumnsMasked": list(pii_props.keys()),
            "chunks": _chunk_iterator(),
        }

    # ------------------------------------------------------------------
    # v2.8.0 — Business Ontology (K, C): governed resolution and lineage
    # ------------------------------------------------------------------
    MAX_LINEAGE_HOPS = 3
    _MAX_CONCEPT_QUERY_LENGTH = 256
    _METRIC_EXPRESSION_RE = re.compile(
        r"^\s*(COUNT|SUM|AVG|MIN|MAX)\s*\(\s*(DISTINCT\s+)?(?:(?:([A-Za-z]\w*)\.)?([A-Za-z]\w*)|(\*))\s*\)\s*$",
        re.IGNORECASE,
    )

    @staticmethod
    def _require_actor(ctx: ExecutionContext | None) -> None:
        if ctx is None or not isinstance(ctx.actor_id, str) or not ctx.actor_id.strip():
            raise UnauthorizedAccessError("Authenticated actor_id is required")
        if "deny:all" in ctx.user_permissions:
            raise UnauthorizedAccessError("Actor lacks nominal query permission")

    def resolve_concept(
        self,
        query: str,
        group: str | None = None,
        ctx: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        """Resolves an active concept by id, 'group.id', label or synonym (case-insensitive)."""
        if ctx is not None:
            self._require_actor(ctx)
        if not isinstance(query, str) or not query.strip() or len(query) > self._MAX_CONCEPT_QUERY_LENGTH:
            raise OntologyValidationError("Concept query must be a non-empty string of at most 256 characters")
        if group is not None and (not isinstance(group, str) or group not in (self.ontology.get("groups") or {})):
            raise OntologyValidationError(f"Unknown group: {group}")

        concepts: dict[str, Any] = self.ontology.get("businessConcepts") or {}
        candidates = {
            cid: cdef
            for cid, cdef in concepts.items()
            if cdef.get("lifecycleStatus") == "active" and (group is None or cdef.get("group") == group)
        }
        text = query.strip()
        if text in candidates:
            return {**public_concept(text, candidates[text]), "matchedBy": "id"}
        grp_part, dot, id_part = text.partition(".")
        if dot and id_part in candidates and candidates[id_part].get("group") == grp_part:
            return {**public_concept(id_part, candidates[id_part]), "matchedBy": "group.id"}

        key = normalize_term(text)
        matches: list[tuple[str, str]] = []
        for cid in sorted(candidates):
            cdef = candidates[cid]
            if normalize_term(cdef.get("label", "")) == key:
                matches.append((cid, "label"))
            elif any(normalize_term(s) == key for s in cdef.get("synonyms", [])):
                matches.append((cid, "synonym"))
        if not matches:
            raise OntologyValidationError(f"Unknown or non-active business concept: {text}")
        if len(matches) > 1:
            raise OntologyValidationError(
                f"Ambiguous business concept '{text}' across groups; qualify it as 'group.id'"
            )
        cid, matched_by = matches[0]
        return {**public_concept(cid, candidates[cid]), "matchedBy": matched_by}

    @staticmethod
    def _validate_window(window: Any) -> dict[str, str] | None:
        if window is None:
            return None
        if (
            not isinstance(window, dict)
            or set(window) != {"property", "from", "to"}
            or not all(isinstance(v, str) and v.strip() for v in window.values())
        ):
            raise OntologyValidationError("window must be {'property', 'from', 'to'} with non-empty strings")
        return dict(window)

    def trace_concept_lineage(
        self,
        concept_id: str,
        direction: str,
        max_hops: int = 3,
        window: dict[str, str] | None = None,
        snapshot_id: str | None = None,
        branch: str = "main",
        ctx: ExecutionContext | None = None,
    ) -> dict[str, Any]:
        """Bounded (<= 3 hops) root-cause / impact walk over active relationships, pinned to one snapshot."""
        self._require_actor(ctx)
        if direction not in ("root_cause", "impact"):
            raise OntologyValidationError("direction must be 'root_cause' or 'impact'")
        if isinstance(max_hops, bool) or not isinstance(max_hops, int) or not 1 <= max_hops <= self.MAX_LINEAGE_HOPS:
            raise OntologyValidationError("max_hops must be an integer between 1 and 3")
        safe_window = self._validate_window(window)
        if not isinstance(branch, str) or branch not in self.branches:
            raise OntologyValidationError(f"Unknown branch: {branch}")
        snap_id = snapshot_id if snapshot_id is not None else self.branches[branch][-1]
        if not isinstance(snap_id, str) or snap_id not in self.snapshots:
            raise SnapshotNotFoundError(f"Snapshot '{snap_id}' not found or expired")

        graph = active_concept_graph(self.ontology)
        concepts = {c["id"]: c for c in graph["concepts"]}
        if not isinstance(concept_id, str) or concept_id not in concepts:
            raise OntologyValidationError(f"Unknown or non-active business concept: {concept_id}")
        rels: list[dict[str, Any]] = graph["relationships"]

        def neighbours(node: str) -> list[tuple[str, dict[str, Any]]]:
            out: list[tuple[str, dict[str, Any]]] = []
            for rel in rels:
                if direction == "root_cause":
                    if rel["type"] == "derives" and rel["target"] == node:
                        out.append((rel["source"], rel))
                    elif rel["type"] == "has_part" and rel["source"] == node:
                        out.append((rel["target"], rel))
                else:
                    if rel["type"] == "derives" and rel["source"] == node:
                        out.append((rel["target"], rel))
                    elif rel["type"] == "has_part" and rel["target"] == node:
                        out.append((rel["source"], rel))
            return out

        visited = {concept_id}
        frontier = [concept_id]
        nodes: list[dict[str, Any]] = []
        edges: dict[str, dict[str, Any]] = {}
        for hop in range(1, max_hops + 1):
            next_frontier: list[str] = []
            for node in frontier:
                for neighbour, rel in neighbours(node):
                    edges.setdefault(rel["id"], rel)
                    if neighbour in visited:
                        continue
                    visited.add(neighbour)
                    next_frontier.append(neighbour)
                    nodes.append({"concept": concepts[neighbour], "hop": hop, "via": rel["id"]})
            frontier = sorted(next_frontier)
            if not frontier:
                break

        context: list[dict[str, Any]] = []
        if direction == "root_cause":
            for rel in rels:
                if rel["target"] == concept_id and rel["type"] in ("applies_to", "scopes"):
                    context.append({"concept": concepts[rel["source"]], "relationship": rel["id"], "type": rel["type"]})

        metrics: dict[str, Any] = {}
        for cid in [concept_id] + [n["concept"]["id"] for n in nodes]:
            evaluation = self._evaluate_concept_metric(concepts[cid], safe_window, snap_id, branch, ctx)
            if evaluation is not None:
                metrics[cid] = evaluation

        result: dict[str, Any] = {
            "conceptId": concept_id,
            "direction": direction,
            "maxHops": max_hops,
            "snapshotId": snap_id,
            "branch": branch,
            "window": safe_window,
            "root": concepts[concept_id],
            "nodes": nodes,
            "edges": [edges[k] for k in sorted(edges)],
            "context": context,
            "metrics": metrics,
        }
        result["sha256"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode("utf-8")).hexdigest()
        self.agent_traces.append(
            {
                "operation": "trace_concept_lineage",
                "actorType": ctx.actor_type,
                "actorId": ctx.actor_id,
                "tenantId": ctx.tenant_id,
                "conceptId": concept_id,
                "direction": direction,
                "maxHops": max_hops,
                "snapshotId": snap_id,
                "branch": branch,
                "window": safe_window,
                "nodeCount": len(nodes),
                "evaluatedMetrics": sorted(k for k, v in metrics.items() if v["evaluated"]),
                "sha256": result["sha256"],
            }
        )
        return result

    def _evaluate_concept_metric(
        self,
        concept: dict[str, Any],
        window: dict[str, str] | None,
        snap_id: str,
        branch: str,
        ctx: ExecutionContext,
    ) -> dict[str, Any] | None:
        """Aggregates a semanticMetric-anchored concept on a mono-entity view under the pinned snapshot."""
        rep = concept.get("representation") or {}
        if rep.get("targetKind") != "semanticMetric":
            return None
        sv_def = self.ontology["semanticViews"][rep["semanticView"]]
        metric_def = sv_def["metrics"][rep["metric"]]
        base = {"semanticView": rep["semanticView"], "metric": rep["metric"], "fn": metric_def["fn"]}
        sources = sv_def.get("sourceObjectTypes") or [sv_def.get("baseObjectType")]
        if len(sources) != 1:
            return {**base, "evaluated": False, "reason": "MULTI_ENTITY_VIEW"}
        obj_type = sources[0]
        match = self._METRIC_EXPRESSION_RE.match(metric_def["expression"])
        if match is None or (match.group(3) is not None and match.group(3) != obj_type):
            return {**base, "evaluated": False, "reason": "UNSUPPORTED_EXPRESSION"}
        count_star = match.group(5) is not None
        if count_star and (match.group(1).upper() != "COUNT" or match.group(2) or metric_def["fn"] != "count"):
            return {**base, "evaluated": False, "reason": "UNSUPPORTED_EXPRESSION"}
        if count_star:
            # COUNT(*) counts rows: project any bound non-PII property (sorted for determinism).
            props = self.object_types.get(obj_type, {}).get("properties", {})
            bound = self.bindings.get(obj_type, {}).get("columns", {})
            safe = sorted(p for p in bound if p in props and props[p]["sensitivity"] != "pii")
            if not safe:
                return {**base, "evaluated": False, "reason": "UNBOUND_PROPERTY"}
            prop = safe[0]
        else:
            prop = match.group(4)
        prop_def = self.object_types.get(obj_type, {}).get("properties", {}).get(prop)
        if prop_def is None or prop not in self.bindings.get(obj_type, {}).get("columns", {}):
            return {**base, "evaluated": False, "reason": "UNBOUND_PROPERTY"}
        if prop_def["sensitivity"] == "pii":
            return {**base, "evaluated": False, "reason": "PII_PROPERTY"}

        res = self.fetch(
            ObjectQuery(
                object_type=obj_type,
                properties=[prop],
                window=window,
                limit=self.MAX_POLICY_LIMIT,
                snapshot_id=snap_id,
                branch=branch,
            ),
            ctx,
        )
        if res["truncated"]:
            raise QuotaExceededError("Metric evaluation exceeds the 10,000-row governed cap")
        values = [row[prop] for row in res["rows"] if row[prop] is not None]
        fn = metric_def["fn"]
        if count_star:
            value: float | int | None = len(res["rows"])
        elif fn == "count":
            value = len(values)
        elif fn == "count_distinct":
            if prop_def.get("type") in ("number", "integer"):
                try:
                    values = [float(v) for v in values]
                except ValueError as exc:
                    raise OntologyValidationError(f"Non-numeric value in metric property '{prop}'") from exc
            value = len(set(values))
        else:
            try:
                numbers = [float(v) for v in values]
            except ValueError as exc:
                raise OntologyValidationError(f"Non-numeric value in metric property '{prop}'") from exc
            if not all(math.isfinite(n) for n in numbers):
                raise OntologyValidationError(f"Non-finite value (NaN/inf) in metric property '{prop}'")
            if not numbers:
                value = None  # SQL aggregates (SUM included) over an empty set are NULL
            elif fn == "sum":
                value = sum(numbers)
            elif fn == "avg":
                value = sum(numbers) / len(numbers)
            elif fn == "min":
                value = min(numbers)
            else:
                value = max(numbers)
        if isinstance(value, float) and not math.isfinite(value):
            raise OntologyValidationError(f"Metric '{rep['metric']}' overflowed to a non-finite value")
        return {**base, "evaluated": True, "objectType": obj_type, "value": value,
                "rowCount": res["rowCount"], "snapshotId": res["snapshotId"]}
