"""
Single Data Layer (SDL) — Standalone Read-Only HTML Ontology Graph Explorer Compiler
Author: David Sanz

Compiles a validated SDL ontology (ontology.json) into a single self-contained, zero-network
HTML artifact openable directly via file://.

Security & Agentic SPOT Invariants:
1. Zero-Server / Zero-Socket: Strict Content-Security-Policy (default-src 'none') with inline
   Vanilla JS + SVG force/layered layout. Zero npm dependencies and zero external CDNs.
2. Zero-Row / Zero-PII: Never reads snapshots or data rows; owner emails are sanitized to
   functional role slugs before serialization.
3. Zero-Physical-Binding: Strips catalog, namespace, table, and physical column names; only
   projects neutral semantic metadata and anonymous bound/unbound property counts, verified
   by assert_zero_pii_or_row_leaks(..., redact_physical_bindings=True).
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
from typing import Any

from poc.archify_adapter import (
    DEFAULT_ONTOLOGY_PATH,
    DEFAULT_ONTOLOGY_SCHEMA_PATH,
    ArchifyProjectionError,
    _extract_domain_slug,
    assert_zero_pii_or_row_leaks,
    generate_concept_graph_projection,
    load_validated_ontology,
)
from poc.sdl_engine import primary_key_parts, validate_ontology_invariants


def _sanitize_owner_role(owner_raw: str) -> str:
    local_part = str(owner_raw or "").strip().split("@", 1)[0]
    return local_part or "unassigned"


def build_explorer_payload(
    ontology: dict[str, Any] | Path | None = None,
    schema_path: Path | None = None,
) -> dict[str, Any]:
    """Builds the sanitized, zero-binding, zero-PII JSON model for the standalone HTML Explorer."""
    ont = load_validated_ontology(ontology, schema_path=schema_path)
    issues = validate_ontology_invariants(ont)
    if issues:
        detail = "; ".join(f"[{i.code}] {i.path}: {i.message}" for i in issues)
        raise ArchifyProjectionError(f"Cannot project ontology with invariant errors: {detail}")

    object_types: dict[str, Any] = ont["objectTypes"]
    groups_raw: dict[str, Any] = ont.get("groups", {})
    links_raw: dict[str, Any] = ont.get("links", {})
    bindings_raw: dict[str, Any] = ont.get("bindings", {})
    semantic_views_raw: dict[str, Any] = ont.get("semanticViews", {})

    primary_env = next(iter(bindings_raw.values()), {}) if bindings_raw else {}
    concept_graph = generate_concept_graph_projection(ont, schema_path=schema_path)

    groups_out: dict[str, dict[str, str]] = {}
    for gid, gdef in groups_raw.items():
        groups_out[gid] = {
            "label": str(gdef.get("label", gid)),
            "description": str(gdef.get("description", "")),
        }

    entities_out: list[dict[str, Any]] = []
    for obj_name, obj_def in object_types.items():
        domain_slug = _extract_domain_slug(
            obj_name,
            obj_def,
            bindings_raw,
            redact_physical_bindings=True,
        )
        if domain_slug not in groups_out:
            groups_out[domain_slug] = {
                "label": domain_slug.replace("_", " ").title(),
                "description": f"Dominio funcional {domain_slug}",
            }

        bind_def = primary_env.get(obj_name, {}) if isinstance(primary_env, dict) else {}
        bound_set = set(bind_def.get("columns", {}).keys()) if isinstance(bind_def, dict) else set()
        unbound_set = set(bind_def.get("unbound", [])) if isinstance(bind_def, dict) else set()

        scd2_props = {
            p
            for p in (
                obj_def.get("validFromProperty"),
                obj_def.get("validToProperty"),
                obj_def.get("isCurrentProperty"),
            )
            if isinstance(p, str) and p
        }

        props_out: list[dict[str, Any]] = []
        for prop_name, prop_def in obj_def["properties"].items():
            sensitivity = str(prop_def.get("sensitivity", "internal"))
            masking = str(prop_def.get("maskingPolicy", "none"))
            if sensitivity == "pii" and masking == "none":
                masking = "redact"

            std = prop_def.get("standard")
            std_label = (
                f"{std['system']}:{std['term']} ({std['match']})"
                if isinstance(std, dict) and "system" in std and "term" in std
                else None
            )
            vec = prop_def.get("vectorIndex")
            rag_info = (
                {
                    "embeddingModel": str(vec.get("embeddingModel", "")),
                    "preRetrievalRls": bool(vec.get("preRetrievalRls", False)),
                    "purgeOnErasure": bool(vec.get("purgeOnErasure", True)),
                }
                if isinstance(vec, dict)
                else None
            )

            props_out.append(
                {
                    "name": prop_name,
                    "type": str(prop_def["type"]),
                    "isPrimaryKey": prop_name in primary_key_parts(obj_def),
                    "isScd2Meta": prop_name in scd2_props,
                    "sensitivity": sensitivity,
                    "maskingPolicy": masking,
                    "standard": std_label,
                    "gs1Term": (
                        str(std["term"]).upper()
                        if isinstance(std, dict) and std.get("system") == "GS1"
                        else None
                    ),
                    "rag": rag_info,
                    "bindingState": (
                        "bound"
                        if prop_name in bound_set
                        else ("unbound" if prop_name in unbound_set else "unmapped")
                    ),
                    "deprecated": bool(prop_def.get("deprecated", False)),
                }
            )

        rls = obj_def.get("rlsPolicy", {})
        entities_out.append(
            {
                "id": obj_name,
                "label": str(obj_def.get("label", obj_name)),
                "description": str(obj_def.get("description", "")),
                "group": domain_slug,
                "ownerRole": _sanitize_owner_role(obj_def.get("owner", "")),
                "status": str(obj_def.get("status", "healthy")),
                "sunsetDate": obj_def.get("sunsetDate"),
                "freshnessSlaMinutes": int(obj_def["freshnessSlaMinutes"]),
                "largeTable": bool(obj_def.get("largeTable", False)),
                "primaryKey": "+".join(primary_key_parts(obj_def)),
                "temporalMode": str(obj_def.get("temporalMode", "current_state")),
                "rlsRequired": bool(rls.get("required", False)),
                "rlsProperty": rls.get("tenantProperty"),
                "boundCount": len(bound_set),
                "unboundCount": len(unbound_set),
                "properties": props_out,
            }
        )

    links_out: list[dict[str, Any]] = []
    for link_name, link_def in links_raw.items():
        links_out.append(
            {
                "id": link_name,
                "source": str(link_def["source"]),
                "target": str(link_def["target"]),
                "cardinality": str(link_def["cardinality"]),
                "sourceKey": str(link_def["joinKeys"]["source"]),
                "targetKey": str(link_def["joinKeys"]["target"]),
                "measuredCoverage": float(link_def["measuredCoverage"]),
                "temporalWindow": str(link_def["temporalWindow"]),
                "note": str(link_def.get("note", "")),
            }
        )

    views_out: list[dict[str, Any]] = []
    for sv_name, sv_def in semantic_views_raw.items():
        sources = sv_def.get("sourceObjectTypes") or [sv_def.get("baseObjectType")]
        views_out.append(
            {
                "id": sv_name,
                "description": str(sv_def.get("description", "")),
                "ownerRole": _sanitize_owner_role(sv_def.get("owner", "")),
                "sources": [str(s) for s in sources if s],
                "joinLinks": [str(j) for j in sv_def.get("joinLinks", [])],
                "grain": [str(g) for g in sv_def.get("grain", [])],
                "materialized": bool(sv_def.get("materialized", False)),
                "refreshSlaMinutes": sv_def.get("refreshSlaMinutes"),
                "metrics": [
                    {"name": m_name, "fn": str(m_def["fn"])}
                    for m_name, m_def in sv_def.get("metrics", {}).items()
                ],
            }
        )

    payload = {
        "version": str(ont["version"]),
        "groups": groups_out,
        "entities": entities_out,
        "links": links_out,
        "semanticViews": views_out,
        "businessConcepts": concept_graph["concepts"],
        "conceptRelationships": concept_graph["relationships"],
    }
    assert_zero_pii_or_row_leaks(payload, ontology=ont, redact_physical_bindings=True)
    return payload


def _safe_json_for_html_script(data: dict[str, Any]) -> str:
    """Serializes JSON escaping closing tags and HTML comment sequences to prevent script breakouts."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


_EXPLORER_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="__LOCALE__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;">
<title>__TITLE__</title>
<style>
:root {
  --bg: #0b1020;
  --panel: #121a2f;
  --panel-alt: #18233f;
  --border: #26355c;
  --text: #e6edf7;
  --muted: #93a4c3;
  --accent: #38bdf8;
  --ok: #10b981;
  --warn: #f59e0b;
  --danger: #f43f5e;
  --violet: #a78bfa;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 18px;
  background: var(--panel);
  border-bottom: 1px solid var(--border);
  flex-wrap: wrap;
}
.topbar-title { display: flex; align-items: center; gap: 10px; }
.topbar-title h1 { font-size: 15px; font-weight: 700; letter-spacing: 0.2px; }
.badge {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--panel-alt);
  border: 1px solid var(--border);
  color: var(--accent);
}
.badge-ok { color: var(--ok); border-color: rgba(16,185,129,0.4); }
.badge-warn { color: var(--warn); border-color: rgba(245,158,11,0.4); }
.badge-danger { color: var(--danger); border-color: rgba(244,63,94,0.4); }
.controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
input[type="search"], input[type="text"], select {
  background: var(--bg);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 12px;
}
button {
  background: var(--panel-alt);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 6px 11px;
  font-size: 12px;
  cursor: pointer;
}
button.active {
  background: rgba(56,189,248,0.18);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}
main {
  flex: 1;
  display: grid;
  grid-template-columns: 1fr 410px;
  min-height: 0;
}
#canvas-wrap {
  position: relative;
  overflow: hidden;
  background: radial-gradient(circle at center, #111b33 0%, #0b1020 75%);
}
#graph-svg { width: 100%; height: 100%; cursor: grab; display: block; }
#graph-svg:active { cursor: grabbing; }
.hud {
  position: absolute;
  left: 14px;
  bottom: 14px;
  background: rgba(18,26,47,0.9);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 11px;
  color: var(--muted);
  display: flex;
  gap: 14px;
}
aside {
  background: var(--panel);
  border-left: 1px solid var(--border);
  overflow-y: auto;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.card {
  background: var(--panel-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
}
.card h2 { font-size: 14px; margin-bottom: 4px; }
.card h3 { font-size: 12px; color: var(--accent); text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 8px; }
.sub { font-size: 12px; color: var(--muted); line-height: 1.45; }
.prop-list { display: flex; flex-direction: column; gap: 6px; margin-top: 8px; }
.prop-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  background: rgba(11,16,32,0.55);
  border: 1px solid rgba(38,53,92,0.7);
  border-radius: 6px;
  font-size: 12px;
}
.prop-tags { display: flex; gap: 4px; flex-wrap: wrap; justify-content: flex-end; }
.tag {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
  border: 1px solid var(--border);
  color: var(--muted);
}
.tag-pii { color: var(--danger); border-color: rgba(244,63,94,0.5); }
.tag-pk { color: var(--accent); border-color: rgba(56,189,248,0.5); }
.tag-warn { color: var(--warn); border-color: rgba(245,158,11,0.5); }
.tag-ok { color: var(--ok); border-color: rgba(16,185,129,0.5); }
.sim-output {
  margin-top: 8px;
  padding: 8px;
  border-radius: 6px;
  background: #080c18;
  border: 1px solid var(--border);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 11px;
  line-height: 1.45;
  white-space: pre-wrap;
}
</style>
</head>
<body>
<header>
  <div class="topbar-title">
    <h1>SDL Ontology Explorer</h1>
    <span class="badge" id="ont-version"></span>
    <span class="badge" style="color:var(--warn);border-color:rgba(245,158,11,0.45);">Alpha · Early Stage</span>
    <span class="badge badge-ok">Zero-Row · Zero-Binding · file://</span>
  </div>
  <div class="controls">
    <input type="search" id="search-input" placeholder="Buscar entidad o propiedad..." aria-label="Buscar">
    <select id="group-filter" aria-label="Filtrar dominio"></select>
    <select id="status-filter" aria-label="Filtrar estado">
      <option value="all">Todos los estados</option>
      <option value="healthy">healthy</option>
      <option value="degraded">degraded</option>
      <option value="deprecated">deprecated</option>
    </select>
    <button id="lens-business" class="active" type="button">Lente Negocio</button>
    <button id="lens-gov" type="button">Lente Gobernanza</button>
    <button id="reset-view" type="button">Centrar</button>
  </div>
</header>
<main>
  <div id="canvas-wrap">
    <svg id="graph-svg" viewBox="0 0 960 640" aria-label="Grafo Semántico SDL"></svg>
    <div class="hud" id="hud-stats"></div>
  </div>
  <aside>
    <div class="card" id="entity-detail"></div>
    <div class="card">
      <h3>Simulador Estático de Políticas (Q_gov)</h3>
      <div class="sub" style="margin-bottom:8px;">Evalúa sobre metadatos declarativos qué permite o bloquea el motor sin leer filas reales.</div>
      <div style="display:flex; gap:6px; flex-wrap:wrap;">
        <select id="sim-role">
          <option value="agent">Agente IA (sin pii:read)</option>
          <option value="ds_hmac">Data Science Batch (HMAC)</option>
          <option value="steward">PII Steward (pii:read)</option>
          <option value="no_tenant">Actor sin contexto RLS (tenantId vacío)</option>
        </select>
        <label style="font-size:11px; display:flex; align-items:center; gap:4px; color:var(--muted);">
          <input type="checkbox" id="sim-window" checked> Filtro ventana/partición
        </label>
      </div>
      <div class="sim-output" id="sim-result"></div>
    </div>
    <div class="card">
      <h3>Verificador Matemático GS1 (Módulo-10)</h3>
      <div style="display:flex; gap:6px; margin-top:4px;">
        <select id="gs1-kind">
          <option value="GTIN">GTIN (8/12/13/14)</option>
          <option value="GLN">GLN (13)</option>
          <option value="SSCC">SSCC (18)</option>
        </select>
        <input type="text" id="gs1-input" value="4006381333931" style="flex:1;" aria-label="Código GS1">
      </div>
      <div class="sim-output" id="gs1-result"></div>
    </div>
    <div class="card" id="views-panel"></div>
    <div class="card" id="concepts-panel"></div>
  </aside>
</main>
<script id="sdl-catalog-payload" type="application/json">__JSON_PAYLOAD__</script>
<script>
(function () {
  "use strict";
  const DATA = JSON.parse(document.getElementById("sdl-catalog-payload").textContent);
  const svg = document.getElementById("graph-svg");
  const NS = "http://www.w3.org/2000/svg";

  let lens = "business";
  let selectedId = DATA.entities.length ? DATA.entities[0].id : null;
  let searchQuery = "";
  let groupFilter = "all";
  let statusFilter = "all";
  let panX = 0, panY = 0, scale = 1;

  document.getElementById("ont-version").textContent = "v" + DATA.version;

  const groupSelect = document.getElementById("group-filter");
  const allOpt = document.createElement("option");
  allOpt.value = "all";
  allOpt.textContent = "Todos los dominios";
  groupSelect.appendChild(allOpt);
  Object.keys(DATA.groups).forEach(function (gid) {
    const opt = document.createElement("option");
    opt.value = gid;
    opt.textContent = DATA.groups[gid].label + " (" + gid + ")";
    groupSelect.appendChild(opt);
  });

  const positions = {};
  (function computeDeterministicLayout() {
    const W = 960, H = 640;
    const n = DATA.entities.length || 1;
    DATA.entities.forEach(function (ent, i) {
      const angle = (2 * Math.PI * i) / n - Math.PI / 2;
      const rx = Math.min(310, 140 + n * 24);
      const ry = Math.min(210, 110 + n * 16);
      positions[ent.id] = {
        x: W / 2 + rx * Math.cos(angle),
        y: H / 2 + ry * Math.sin(angle),
        vx: 0,
        vy: 0
      };
    });
    for (let iter = 0; iter < 120; iter++) {
      for (let i = 0; i < DATA.entities.length; i++) {
        for (let j = i + 1; j < DATA.entities.length; j++) {
          const a = positions[DATA.entities[i].id];
          const b = positions[DATA.entities[j].id];
          let dx = b.x - a.x, dy = b.y - a.y;
          const dist = Math.max(1, Math.hypot(dx, dy));
          const repulse = 18000 / (dist * dist);
          const fx = (dx / dist) * repulse, fy = (dy / dist) * repulse;
          a.vx -= fx; a.vy -= fy;
          b.vx += fx; b.vy += fy;
        }
      }
      DATA.links.forEach(function (lnk) {
        const a = positions[lnk.source], b = positions[lnk.target];
        if (!a || !b) return;
        const dx = b.x - a.x, dy = b.y - a.y;
        const dist = Math.max(1, Math.hypot(dx, dy));
        const force = (dist - 240) * 0.035;
        const fx = (dx / dist) * force, fy = (dy / dist) * force;
        a.vx += fx; a.vy += fy;
        b.vx -= fx; b.vy -= fy;
      });
      DATA.entities.forEach(function (ent) {
        const p = positions[ent.id];
        p.vx = (p.vx + (W / 2 - p.x) * 0.01) * 0.75;
        p.vy = (p.vy + (H / 2 - p.y) * 0.01) * 0.75;
        p.x = Math.max(110, Math.min(W - 110, p.x + p.vx));
        p.y = Math.max(70, Math.min(H - 70, p.y + p.vy));
      });
    }
  })();

  function matchesFilters(ent) {
    if (groupFilter !== "all" && ent.group !== groupFilter) return false;
    if (statusFilter !== "all" && ent.status !== statusFilter) return false;
    if (!searchQuery) return true;
    const q = searchQuery.toLowerCase();
    if (ent.id.toLowerCase().includes(q) || ent.label.toLowerCase().includes(q)) return true;
    return ent.properties.some(function (p) { return p.name.toLowerCase().includes(q); });
  }

  function statusColor(st) {
    if (st === "healthy") return "#10b981";
    if (st === "degraded") return "#f59e0b";
    return "#94a3b8";
  }

  function renderGraph() {
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    const defs = document.createElementNS(NS, "defs");
    const marker = document.createElementNS(NS, "marker");
    marker.setAttribute("id", "arrow");
    marker.setAttribute("viewBox", "0 0 10 10");
    marker.setAttribute("refX", "9");
    marker.setAttribute("refY", "5");
    marker.setAttribute("markerWidth", "6");
    marker.setAttribute("markerHeight", "6");
    marker.setAttribute("orient", "auto-start-reverse");
    const mpath = document.createElementNS(NS, "path");
    mpath.setAttribute("d", "M 0 1 L 10 5 L 0 9 z");
    mpath.setAttribute("fill", "#64748b");
    marker.appendChild(mpath);
    defs.appendChild(marker);
    svg.appendChild(defs);

    const rootG = document.createElementNS(NS, "g");
    rootG.setAttribute("transform", "translate(" + panX + "," + panY + ") scale(" + scale + ")");
    svg.appendChild(rootG);

    const visibleSet = new Set(DATA.entities.filter(matchesFilters).map(function (e) { return e.id; }));
    const neighborSet = new Set();
    if (selectedId) {
      neighborSet.add(selectedId);
      DATA.links.forEach(function (l) {
        if (l.source === selectedId) neighborSet.add(l.target);
        if (l.target === selectedId) neighborSet.add(l.source);
      });
    }

    let piiPropsTotal = 0;
    DATA.entities.forEach(function (e) {
      e.properties.forEach(function (p) { if (p.sensitivity === "pii") piiPropsTotal++; });
    });
    document.getElementById("hud-stats").textContent =
      "Entidades visibles: " + visibleSet.size + "/" + DATA.entities.length +
      " · Vínculos: " + DATA.links.length +
      " · Vistas Semánticas: " + DATA.semanticViews.length +
      " · Atributos PII gobernados: " + piiPropsTotal;

    DATA.links.forEach(function (lnk) {
      if (!visibleSet.has(lnk.source) || !visibleSet.has(lnk.target)) return;
      const a = positions[lnk.source], b = positions[lnk.target];
      const line = document.createElementNS(NS, "line");
      line.setAttribute("x1", a.x);
      line.setAttribute("y1", a.y);
      line.setAttribute("x2", b.x);
      line.setAttribute("y2", b.y);
      const incomplete = lnk.measuredCoverage < 1.0;
      const highlighted = selectedId && (lnk.source === selectedId || lnk.target === selectedId);
      line.setAttribute("stroke", incomplete ? "#f59e0b" : (highlighted ? "#38bdf8" : "#475569"));
      line.setAttribute("stroke-width", highlighted ? "2.4" : "1.5");
      if (incomplete) line.setAttribute("stroke-dasharray", "6,4");
      line.setAttribute("marker-end", "url(#arrow)");
      rootG.appendChild(line);

      const lbl = document.createElementNS(NS, "text");
      lbl.setAttribute("x", (a.x + b.x) / 2);
      lbl.setAttribute("y", (a.y + b.y) / 2 - 7);
      lbl.setAttribute("text-anchor", "middle");
      lbl.setAttribute("fill", incomplete ? "#fbbf24" : "#93a4c3");
      lbl.setAttribute("font-size", "10");
      lbl.textContent = lens === "business"
        ? lnk.id + " (" + lnk.cardinality + ")"
        : lnk.cardinality + " · " + (lnk.measuredCoverage * 100).toFixed(1) + "% (" + lnk.temporalWindow + ")";
      rootG.appendChild(lbl);
    });

    DATA.entities.forEach(function (ent) {
      if (!visibleSet.has(ent.id)) return;
      const p = positions[ent.id];
      const isSelected = ent.id === selectedId;
      const dimmed = selectedId && !neighborSet.has(ent.id);

      const g = document.createElementNS(NS, "g");
      g.setAttribute("transform", "translate(" + (p.x - 92) + "," + (p.y - 34) + ")");
      g.style.cursor = "pointer";
      g.style.opacity = dimmed ? "0.42" : "1";

      const rect = document.createElementNS(NS, "rect");
      rect.setAttribute("width", "184");
      rect.setAttribute("height", "68");
      rect.setAttribute("rx", "10");
      rect.setAttribute("fill", isSelected ? "#1d2d52" : "#131d36");
      rect.setAttribute("stroke", isSelected ? "#38bdf8" : statusColor(ent.status));
      rect.setAttribute("stroke-width", isSelected ? "2.4" : "1.4");
      if (ent.unboundCount > 0 && lens === "gov") {
        rect.setAttribute("stroke-dasharray", "5,3");
      }
      g.appendChild(rect);

      const title = document.createElementNS(NS, "text");
      title.setAttribute("x", "12");
      title.setAttribute("y", "24");
      title.setAttribute("fill", "#e6edf7");
      title.setAttribute("font-size", "13");
      title.setAttribute("font-weight", "700");
      title.textContent = lens === "business" ? ent.label : ent.id;
      g.appendChild(title);

      const sub1 = document.createElementNS(NS, "text");
      sub1.setAttribute("x", "12");
      sub1.setAttribute("y", "42");
      sub1.setAttribute("fill", "#93a4c3");
      sub1.setAttribute("font-size", "10.5");
      sub1.textContent = lens === "business"
        ? (DATA.groups[ent.group] ? DATA.groups[ent.group].label : ent.group) + " · SLA " + ent.freshnessSlaMinutes + "m"
        : ent.temporalMode + " · PK:" + ent.primaryKey;
      g.appendChild(sub1);

      const sub2 = document.createElementNS(NS, "text");
      sub2.setAttribute("x", "12");
      sub2.setAttribute("y", "57");
      sub2.setAttribute("fill", "#38bdf8");
      sub2.setAttribute("font-size", "10");
      const piiCount = ent.properties.filter(function (pr) { return pr.sensitivity === "pii"; }).length;
      sub2.textContent = lens === "business"
        ? ent.properties.length + " propiedades · owner:" + ent.ownerRole
        : "bound:" + ent.boundCount + " unbound:" + ent.unboundCount + " · PII:" + piiCount + (ent.largeTable ? " · PruningGate" : "");
      g.appendChild(sub2);

      g.addEventListener("click", function () {
        selectedId = ent.id;
        renderAll();
      });
      rootG.appendChild(g);
    });
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function renderSidebar() {
    const container = document.getElementById("entity-detail");
    while (container.firstChild) container.removeChild(container.firstChild);
    const ent = DATA.entities.find(function (e) { return e.id === selectedId; });
    if (!ent) {
      container.appendChild(el("div", "sub", "Selecciona una entidad en el grafo."));
      return;
    }

    container.appendChild(el("h3", "", lens === "business" ? "Pasaporte Semántico" : "Contrato Técnico y Gobierno"));
    container.appendChild(el("h2", "", ent.label + " (" + ent.id + ")"));
    container.appendChild(el("p", "sub", ent.description || "Sin descripción declarada."));

    const metaWrap = el("div", "prop-tags");
    metaWrap.style.justifyContent = "flex-start";
    metaWrap.style.marginTop = "8px";
    metaWrap.appendChild(el("span", "tag tag-ok", "status:" + ent.status));
    metaWrap.appendChild(el("span", "tag", "SLA:" + ent.freshnessSlaMinutes + "m"));
    metaWrap.appendChild(el("span", "tag", "mode:" + ent.temporalMode));
    if (ent.rlsRequired) metaWrap.appendChild(el("span", "tag tag-pk", "RLS:" + ent.rlsProperty));
    if (ent.largeTable) metaWrap.appendChild(el("span", "tag tag-warn", "PruningGate:required"));
    if (ent.unboundCount > 0) metaWrap.appendChild(el("span", "tag tag-warn", "unbound:" + ent.unboundCount));
    container.appendChild(metaWrap);

    const list = el("div", "prop-list");
    ent.properties.forEach(function (pr) {
      const row = el("div", "prop-row");
      const left = el("div", "");
      left.appendChild(el("strong", "", pr.name));
      left.appendChild(el("div", "sub", pr.type + (pr.standard ? " · " + pr.standard : "")));
      row.appendChild(left);

      const tags = el("div", "prop-tags");
      if (pr.isPrimaryKey) tags.appendChild(el("span", "tag tag-pk", "PK"));
      if (pr.isScd2Meta) tags.appendChild(el("span", "tag", "SCD2"));
      if (pr.sensitivity === "pii") {
        tags.appendChild(el("span", "tag tag-pii", "PII:" + pr.maskingPolicy));
      } else if (pr.sensitivity !== "internal") {
        tags.appendChild(el("span", "tag", pr.sensitivity));
      }
      if (pr.rag) tags.appendChild(el("span", "tag tag-ok", "RAG:preRLS"));
      if (lens === "gov" && pr.bindingState === "unbound") {
        tags.appendChild(el("span", "tag tag-warn", "unbound"));
      }
      row.appendChild(tags);
      list.appendChild(row);
    });
    container.appendChild(list);

    renderPolicySim(ent);
    renderViewsPanel(ent);
  }

  function renderPolicySim(ent) {
    const out = document.getElementById("sim-result");
    const role = document.getElementById("sim-role").value;
    const hasWindow = document.getElementById("sim-window").checked;

    if (ent.rlsRequired && role === "no_tenant") {
      out.textContent = "DENIED [-32002 ForbiddenAccessError]\\nMotivo: rlsPolicy.required=true exige contexto de aislamiento válido (" + ent.rlsProperty + ").";
      return;
    }
    if (ent.largeTable && !hasWindow) {
      out.textContent = "DENIED [-32005 PruningGateError]\\nMotivo: largeTable=true rechaza escaneo completo sin window o filtro de partición.";
      return;
    }

    const lines = ["ALLOWED · Proyección Gobernada (" + ent.id + "):"];
    ent.properties.forEach(function (pr) {
      if (pr.bindingState === "unbound") {
        lines.push("  • " + pr.name + " -> [UNBOUND: no expuesto en sustrato]");
      } else if (pr.sensitivity === "pii" && role !== "steward") {
        const mode = role === "ds_hmac" ? "hmac:<sha256-16hex>" : ("masked:" + pr.maskingPolicy);
        lines.push("  • " + pr.name + " -> " + mode);
      } else {
        lines.push("  • " + pr.name + " -> clear (" + pr.type + ")");
      }
    });
    out.textContent = lines.join("\\n");
  }

  function renderViewsPanel(ent) {
    const vp = document.getElementById("views-panel");
    while (vp.firstChild) vp.removeChild(vp.firstChild);
    vp.appendChild(el("h3", "", "Vistas Semánticas Relacionadas"));
    const matching = DATA.semanticViews.filter(function (v) { return v.sources.indexOf(ent.id) !== -1; });
    if (!matching.length) {
      vp.appendChild(el("div", "sub", "Ninguna vista semántica referencia directamente esta entidad."));
      return;
    }
    matching.forEach(function (v) {
      const item = el("div", "prop-row");
      const box = el("div", "");
      box.appendChild(el("strong", "", v.id));
      box.appendChild(el("div", "sub", "Grano: [" + v.grain.join(", ") + "] · Métricas: " + v.metrics.map(function (m) { return m.name + "(" + m.fn + ")"; }).join(", ")));
      item.appendChild(box);
      vp.appendChild(item);
    });
  }

  function validateGs1(val, kind) {
    const digits = (val || "").trim();
    if (!/^\\d+$/.test(digits)) return { ok: false, msg: "Solo dígitos numéricos permitidos." };
    const allowed = { GTIN: [8, 12, 13, 14], GLN: [13], SSCC: [18] }[kind] || [];
    if (allowed.indexOf(digits.length) === -1) {
      return { ok: false, msg: "Longitud inválida (" + digits.length + ") para " + kind + "." };
    }
    const body = digits.slice(0, -1);
    const expected = parseInt(digits.slice(-1), 10);
    let sum = 0;
    for (let i = 0; i < body.length; i++) {
      const ch = parseInt(body.charAt(body.length - 1 - i), 10);
      sum += ch * (i % 2 === 0 ? 3 : 1);
    }
    const calc = (10 - (sum % 10)) % 10;
    return {
      ok: calc === expected,
      msg: calc === expected
        ? "VÁLIDO · Check-digit módulo-10 verificado (" + calc + ")."
        : "INVÁLIDO · Esperado dígito " + calc + ", recibido " + expected + "."
    };
  }

  function updateGs1Box() {
    const res = validateGs1(
      document.getElementById("gs1-input").value,
      document.getElementById("gs1-kind").value
    );
    document.getElementById("gs1-result").textContent = res.msg;
  }

  function renderConceptsPanel() {
    // Active businessConcepts / conceptRelationships only; DOM built only via createElement + textContent.
    const cp = document.getElementById("concepts-panel");
    while (cp.firstChild) cp.removeChild(cp.firstChild);
    cp.appendChild(el("h3", "", "Conceptos de Negocio"));
    const concepts = DATA.businessConcepts || [];
    const relationships = DATA.conceptRelationships || [];
    const ent = DATA.entities.find(function (e) { return e.id === selectedId; });
    const inGroup = ent ? concepts.filter(function (c) { return c.group === ent.group; }) : [];
    const shown = inGroup.length ? inGroup : concepts;
    if (!shown.length) {
      cp.appendChild(el("div", "sub", "Sin conceptos de negocio activos."));
      return;
    }
    const byId = {};
    concepts.forEach(function (c) { byId[c.id] = c; });
    const shownIds = new Set(shown.map(function (c) { return c.id; }));
    shown.forEach(function (c) {
      const item = el("div", "prop-row");
      const box = el("div", "");
      box.appendChild(el("strong", "", c.label));
      box.appendChild(el("span", "badge", c.kind));
      box.appendChild(el("div", "sub", c.description));
      if (c.synonyms && c.synonyms.length) box.appendChild(el("div", "sub", "Sinónimos: " + c.synonyms.join(", ")));
      if (c.formula) box.appendChild(el("div", "sub", "Fórmula: " + c.formula));
      item.appendChild(box);
      cp.appendChild(item);
    });
    const rels = relationships.filter(function (r) { return shownIds.has(r.source) || shownIds.has(r.target); });
    if (rels.length) {
      cp.appendChild(el("h3", "", "Relaciones entre Conceptos"));
      rels.forEach(function (r) {
        const src = byId[r.source] ? byId[r.source].label : r.source;
        const tgt = byId[r.target] ? byId[r.target].label : r.target;
        const row = el("div", "sub", src + " —" + (r.label || r.type) + "→ " + tgt);
        if (r.rationale) row.title = r.rationale;
        cp.appendChild(row);
      });
    }
  }

  function renderAll() {
    renderGraph();
    renderSidebar();
    renderConceptsPanel();
    updateGs1Box();
  }

  document.getElementById("search-input").addEventListener("input", function (e) {
    searchQuery = e.target.value.trim();
    renderGraph();
  });
  groupSelect.addEventListener("change", function (e) {
    groupFilter = e.target.value;
    renderGraph();
  });
  document.getElementById("status-filter").addEventListener("change", function (e) {
    statusFilter = e.target.value;
    renderGraph();
  });
  document.getElementById("lens-business").addEventListener("click", function () {
    lens = "business";
    this.classList.add("active");
    document.getElementById("lens-gov").classList.remove("active");
    renderAll();
  });
  document.getElementById("lens-gov").addEventListener("click", function () {
    lens = "gov";
    this.classList.add("active");
    document.getElementById("lens-business").classList.remove("active");
    renderAll();
  });
  document.getElementById("reset-view").addEventListener("click", function () {
    panX = 0; panY = 0; scale = 1;
    renderGraph();
  });
  document.getElementById("sim-role").addEventListener("change", renderSidebar);
  document.getElementById("sim-window").addEventListener("change", renderSidebar);
  document.getElementById("gs1-input").addEventListener("input", updateGs1Box);
  document.getElementById("gs1-kind").addEventListener("change", updateGs1Box);

  let dragging = false, startX = 0, startY = 0;
  svg.addEventListener("mousedown", function (e) {
    if (e.target === svg) { dragging = true; startX = e.clientX - panX; startY = e.clientY - panY; }
  });
  window.addEventListener("mousemove", function (e) {
    if (!dragging) return;
    panX = e.clientX - startX; panY = e.clientY - startY;
    renderGraph();
  });
  window.addEventListener("mouseup", function () { dragging = false; });
  svg.addEventListener("wheel", function (e) {
    e.preventDefault();
    scale = Math.max(0.4, Math.min(2.4, scale * (e.deltaY < 0 ? 1.08 : 0.92)));
    renderGraph();
  }, { passive: false });

  renderAll();
})();
</script>
</body>
</html>
"""


def generate_explorer_html(
    ontology: dict[str, Any] | Path | None = None,
    *,
    schema_path: Path | None = None,
    locale: str = "es",
    title: str | None = None,
) -> str:
    """
    Compiles a validated SDL ontology into a single self-contained HTML Explorer string
    and enforces Zero-PII, Zero-Row, and Zero-Physical-Binding guardrails on the final HTML.
    """
    ont = load_validated_ontology(ontology, schema_path=schema_path)
    payload = build_explorer_payload(ont, schema_path=schema_path)
    safe_locale = "en" if locale == "en" else "es"
    resolved_title = html.escape(title or f"SDL Ontology Explorer v{payload['version']}")

    rendered = (
        _EXPLORER_HTML_TEMPLATE.replace("__LOCALE__", safe_locale)
        .replace("__TITLE__", resolved_title)
        .replace("__JSON_PAYLOAD__", _safe_json_for_html_script(payload))
    )
    assert_zero_pii_or_row_leaks(rendered, ontology=ont, redact_physical_bindings=True)
    return rendered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compile SDL ontology metadata into a standalone file:// HTML Graph Explorer"
    )
    parser.add_argument(
        "--ontology",
        type=Path,
        default=DEFAULT_ONTOLOGY_PATH,
        help="Path to SDL ontology JSON file (default: examples/ontology.example.json)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("sdl-ontology-explorer.html"),
        help="Target HTML output path",
    )
    parser.add_argument(
        "--locale",
        choices=("es", "en"),
        default="es",
        help="HTML document locale",
    )
    args = parser.parse_args(argv)

    html_doc = generate_explorer_html(args.ontology, locale=args.locale)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(html_doc, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
