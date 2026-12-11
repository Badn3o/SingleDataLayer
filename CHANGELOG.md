# Changelog

Todos los cambios relevantes de la especificación **Single Data Layer (SDL)** / **Agentic SPOT** se versionan siguiendo **Semantic Versioning (SemVer)** y etiquetas Git anotadas para facilitar la comparación directa entre versiones.

---

## [v2.8.0] — 2026-12-10

### Añadido
- **Capa de significado gobernado (`schemas/ontology.schema.json`):** $\mathcal{O}=(E,R,B,S,G,V,K,C)$ con `businessConcepts` ($K$) y `conceptRelationships` ($C$) opcionales, `additionalProperties: false`, `formula`/`exclusions` solo en `metric`, `representation` discriminada por `targetKind` y `label` obligatorio solo en `custom`.
- **Invariantes anti-deriva (`poc/sdl_engine.py`):** `validate_concept_invariants()` (integrada en `validate_ontology_invariants()`) con `UNKNOWN_CONCEPT_GROUP`, `CONCEPT_LABEL_COLLISION`, `CONCEPT_SYNONYM_COLLISION`, `METRIC_ONLY_FIELD`, `UNKNOWN_REPRESENTATION_TARGET`, `FORMULA_DRIFT`, `ORPHAN_ACTIVE_METRIC`, `UNKNOWN_RELATIONSHIP_ENDPOINT`, `SELF_RELATIONSHIP`, `DUPLICATE_RELATIONSHIP`, `INACTIVE_RELATIONSHIP_ENDPOINT`, `RELATIONSHIP_ROLE_MISMATCH`, `CUSTOM_LABEL_RULE` y `CONCEPT_CYCLE`.
- **Razonamiento gobernado (`SDLEngine`):** `resolve_concept()` y `trace_concept_lineage()` (`root_cause` / `impact`, `maxHops <= 3`) con evaluación de métricas ancladas bajo un único `snapshot_id`, RLS, *Pruning Gate* y registro en `agent_traces`.
- **MCP (`schemas/mcp-tools.json`, `poc/mcp_server.py`):** recurso `ontology://concepts` y herramienta `sdl_trace_concept`, publicados en la segunda página de `resources/list` / `tools/list` (cursor `sdl-v2.8.0`) para mantener intacta la primera página; `ontology://catalog` incluye `businessConceptsSummary`.
- **Contratos TypeScript (`contracts/connector.ts`):** `ConceptKind`, `ConceptRelationshipType`, `BusinessConcept`, `ConceptRelationship`, `ConceptLineageDirection`, `ConceptLineageQuery` y `ConceptLineageResult`.
- **Puente Snowflake (`poc/snowflake_ontology_bridge.py`):** Egress a `SELECT SYSTEM$*_ONTOLOGY_*` con escapado anti-inyección y rechazo de controles; Ingress con clasificación `in_sync`, `definition_drift`, `formula_drift`, `orphan_representation` y `untracked_in_git` + candidatos `draft`; CLI `egress` / `reconcile`.
- **Integraciones:** resumen de conceptos y Egress en seco en `poc/inspector.py`; `generate_concept_graph_projection()` en `poc/archify_adapter.py`; conceptos activos en el payload de `poc/ontology_explorer.py`.
- **Ejemplo (`examples/ontology.example.json`, `version: 1.3.0`):** grafo de 12 conceptos y 14 relaciones sobre `commercial` y `fulfillment`, con un concepto y una relación `draft`.
- **Documentación:** `docs/14-business-ontology-e-interoperabilidad.md`.

### Endurecido (auditoría Galactus `GAL-001`..`GAL-010`)
- **Contrato real de Snowflake (`poc/snowflake_ontology_bridge.py`):** `SYSTEM$DRAFT_ONTOLOGY_TERM` emite `domainName` / `domainId` e `itemKind`; `semantic_view_map` opcional para vistas semánticas físicas; aviso por el límite de 270 caracteres.
- **Ingress:** sobre oficial de `SYSTEM$GET_ONTOLOGY_GRAPH()` (`counts`, `error`, `errorMessage`, `termId`, `sourceTermId` / `targetTermId`, asociaciones planas con `validity`) junto al formato simplificado; solo se esperan elementos `active`; `subObjectType` en la identidad de `SEMANTIC_VIEW`; `draftCandidates` saneados con `rejected`.
- **Motor (`poc/sdl_engine.py`):** `normalize_term` con NFKC y espacios colapsados; `canonical_formula` léxica que preserva literales `'...'` y fronteras de palabra; `COUNT(*)`, `count_distinct` numérico canónico y `SUM` vacío igual a `NULL`; `SDLEngine.close()` y gestor de contexto.
- **Fugas físicas y formatos:** `description` y `label` / `rationale` de relaciones entran en el escaneo de tokens físicos; `sdl_trace_concept` falla cerrado con `-32603`; `FormatChecker` (`email`, `date-time` RFC 3339) en bridge, Archify y entradas MCP.
- **Explorer (`poc/ontology_explorer.py`):** panel de conceptos y relaciones activos construido con `textContent`, selector `.badge-warn` corregido y escapado de `U+2028` / `U+2029`.

---

## [v2.7.0] — 2026-12-09

### Añadido
- **Clave primaria compuesta (`schemas/ontology.schema.json`, `poc/sdl_engine.py`):** `objectTypes.<Name>.primaryKey` acepta una cadena o un array de al menos dos propiedades distintas. `validate_ontology_invariants()` verifica que cada componente exista en `properties`; `audit_and_fast_forward()` aplica unicidad sobre la tupla completa y rechaza componentes nulos o vacíos.
- **Frescura nula (`freshnessColumn: null`):** las entidades maestras sin columna temporal declaran `null`. `check_freshness()` devuelve `latestTimestampUtc: null` y `withinSla: true` salvo que el estado declarado sea `deprecated`.
- **Evidencia de propiedades no enlazadas (`bindings.<env>.<Name>.unboundEvidence`):** diccionario tipado por propiedad `unbound`, con campos obligatorios `reason`, `source` y `measuredOn`. `validate_ontology_invariants()` rechaza evidencias sin entrada correspondiente en `unbound`.
- **Estándares ampliados:** `standard.system` admite `GS1-EPCIS`.
- **Selección de entorno de bindings (`SDLEngine(binding_env=...)`):** por defecto usa `iceberg-prod` si existe, o el primer entorno declarado. Un entorno inexistente produce `OntologyValidationError`.
- **Inspector (`poc/inspector.py`):** opción `--binding-env` en `simulate`.
- **Diagrama ERD (`poc/archify_adapter.py`):** rejilla plana de 13 celdas por columna con capacidad de 169 entidades. Ya no falla por más de 13 bloques o entidades. Las claves compuestas marcan `pk` en cada atributo integrante.
- **Explorador (`poc/ontology_explorer.py`):** `primaryKey` compuesto se muestra como `a+b` y marca `isPrimaryKey` en cada componente.

### Corregido
- **Falso positivo de fuga física en Archify:** `extract_physical_binding_tokens()` ya no añade el literal `None` cuando `freshnessColumn` es nulo, y los términos de `standard.term` se consideran vocabulario lógico.
- **Ventana en el inspector:** `simulate --with-window` emite las claves `from` y `to`, conformes a `schemas/mcp-tools.json`.
- **Simulación sintética:** usa el entorno seleccionado y completa la columna de frescura cuando no está mapeada.

---

## [v2.6.0] — 2026-12-08

### Añadido
- **Licencia Open-Source Explícita (`LICENSE`):** Publicación formal bajo **MIT License**.
- **Validador Imperativo de Invariantes Cruzados y Estándares GS1 (`poc/sdl_engine.py`, `schemas/ontology.schema.json`):**
  - `validate_ontology_invariants()`: verificación referencial estricta de `primaryKey`, `rlsPolicy.tenantProperty`, bloques funcionales `groups`, propiedades temporales SCD2, igualdad de tipos en `links` (`LINK_TYPE_MISMATCH`), partición exhaustiva `columns` $\oplus$ `unbound` (`UNBOUND_PROPERTY` / `UNBOUND_CONFLICT`) y referencias de `semanticViews`.
  - `validate_gs1_identifier()`: validación matemática módulo-10 (`GTIN-8/12/13/14`, `GLN-13`, `SSCC-18`) integrada en la puerta de auditoría WAP (`audit_and_fast_forward`).
- **Explorador Visual Interactivo `file://` Zero-Server — *Etapa Temprana / Alpha Experimental* (`poc/ontology_explorer.py`, `docs/13-explorador-operativo-e-inspector.md`):**
  - Primera iteración experimental (**etapa muy temprana / *Alpha***) del compilador en Python `stdlib` (cero `npm`, cero CDNs externos, CSP `default-src 'none'`) con grafo interactivo básico, filtro por `groups`/`status`, buscador, conmutador **Lente Negocio vs. Lente Gobernanza**, verificador GS1 y simulador estático de políticas RLS/PII/Pruning con **cero filas y cero bindings físicos**.
- **Inspector y Simulador CLI *In-Process* (`poc/inspector.py`) y Pipeline CI (`.github/workflows/ci.yml`):**
  - Comandos sin sockets de red (`validate`, `simulate`, `export-html`) y puertas automatizadas *Zero-Binding*, *Zero-Socket* (AST) y *Zero-Leak* en `poc/test_sdl_poc.py`.

### Corregido / Seguridad
- **Ocultación por defecto de *bindings* físicos en Archify (`poc/archify_adapter.py`):** `redact_physical_bindings=True` activo por defecto evita exponer `catalog.namespace.table` o `namespace` físico en diagramas públicos, y `assert_zero_pii_or_row_leaks()` bloquea activamente cualquier token físico de `bindings`.
- **Alineación de `examples/ontology.example.json` (`v1.2.0`):** declaración explícita de `Order.taxBreakdown` (coherente con `unbound`), `Shipment.packageGtin` (`GS1:GTIN`) y bloques `groups`.

---

## [v2.5.0] — 2026-12-07

### Añadido
- **Ontología Visible e Integración con Archify (`docs/12-ontologia-visible-archify.md`):**
  - Definición de la proyección unidireccional de solo lectura $\Pi_{\text{Archify}}: (\mathcal{O}_{\text{sanitizado}}, \mathcal{M}_{\text{meta}}, \mathcal{C}_{\text{estático}}) \to \text{IR}_{\text{Archify}} \to \text{HTML}$ sin alterar **Agentic SPOT**.
  - Matriz explícita de **5 escenarios de encaje** (`erd`/`architecture` v1, `lifecycle` v3, `sequence`/`waterfall` de trazas OTel sanitizadas, `pr-pack`/`explainer` en PRs `CODEOWNERS` y *Code Analysis* de fronteras `DataConnector`) y **4 líneas rojas** (prohibido como BI operacional, prohibido exportar filas/PII en HTML, prohibido como segunda fuente de verdad y prohibido como sustituto del *Audit Gate* WAP).
- **Compilador de Proyección Derivada (`poc/archify_adapter.py`, `poc/test_sdl_poc.py`):**
  - Generadores `generate_erd_ir()`, `generate_lifecycle_ir()` y `generate_architecture_ir()` desde `examples/ontology.example.json`, validados contra los esquemas reales de Archify (`erd.schema.json` v1, `lifecycle.schema.json` v3, `architecture.schema.json` v1 y `common.schema.json`) y guardia estricta *Zero-PII / Zero-Row*.
  - Ampliación de la suite del PoC a **13 pruebas unitarias**.

---

## [v2.4.0] — 2026-12-06

### Añadido
- **Pilar 4 · Gobierno Computacional DAMA (`docs/11-gobierno-computacional-dama.md`):** Mapeo completo de las 11 áreas de conocimiento **DAMA-DMBOK2** a SDL / Agentic SPOT, Carta de Principios, Catálogo *Policy-as-Code*, Ciclo de Vida Dato+Agente y Cuadro de Mando de KPIs.
  - Definición explícita de gobierno federado (*CI/CD First, Council by Exception*), *Sandbox* ML sobre ramas aisladas y cumplimiento GDPR Art. 17 (*Bóveda PII + crypto-shredding + purga coordinada RAG*).
- **Pilar 2 · Modelización Avanzada (`schemas/ontology.schema.json`, `examples/ontology.example.json`, `docs/02-manual-de-diseno.md`):**
  - Soporte de temporalidad histórica **SCD Tipo 2** y bitemporal (`temporalMode`, `validFromProperty`, `validToProperty`, `isCurrentProperty`).
  - Vistas semánticas multi-entidad (`sourceObjectTypes` + `joinLinks`) manteniendo retrocompatibilidad con `baseObjectType`.
  - Propiedades `documentRef` y bloque `vectorIndex` con `preRetrievalRls: true` y `purgeOnErasure` para RAG gobernado.
- **Pilar 1 · Ingesta Resiliente (`contracts/ingestion-pipeline.ts`, `docs/06-ingesta-y-modelos-de-carga.md`):**
  - Contrato `WatermarkPolicy` para *late-arriving data* sobre particiones cerradas e invalidación incremental de vistas.
  - Protocolo `backfill-wap` (`BackfillPolicy`) con `preBackfillTag`, troceo por partición, *throttling* y compactación previa al `fast_forward`.
- **Pilar 3 · Explotación Masiva ML y Servidor MCP Ejecutable (`contracts/connector.ts`, `docs/07-integracion-bi-y-visualizacion.md`, `poc/mcp_server.py`):**
  - Contrato `BatchExportQuery` / `exportBatch` (Arrow Flight / Stream gobernado sin el tope de 10.000 filas, con `snapshotId` obligatorio, RLS y HMAC PII).
  - Servidor **MCP JSON-RPC 2.0 ejecutable** por `stdio` (`python -m poc.mcp_server`) y ampliación de la suite a **10 pruebas unitarias**.

---

## [v2.3.0] — 2026-12-05

### Añadido
- **Manifiesto Agentic SPOT (`docs/00-manifiesto-agentic-spot.md`):** Definición del paradigma *Single Point of Truth* para humanos, BI y agentes de IA (Estado, Semántica, Gobierno y Fiabilidad), su encaje e invariantes sobre SDL y blindaje frente a SPOF y Data Mesh.

---

## [v2.2.0] — 2026-12-05

### Añadido
- **Guía de Migración desde Medallion (`docs/08-migracion-desde-medallion.md`):** Estrategia *Strangler Fig* en 3 fases.
- **Multimodalidad y RAG (`docs/09-datos-no-estructurados-y-rag.md`):** Filtrado RLS/PII *pre-retrieval* y gestión de índices vectoriales.
- **Modelo Operativo y Antipatrones (`docs/10-modelo-operativo-y-antipatrones.md`):** Gobierno federado en Git (`CODEOWNERS`), matriz RACI y catálogo de antipatrones.
- **PoC Ejecutable Local (`poc/`):** Motor de referencia en Python (`sdl_engine.py`, `test_sdl_poc.py`) con RLS, enmascaramiento PII, lista blanca anti-inyección, WAP y *Snapshot Pinning*.

---

## [v2.1.0] — 2026-12-05

### Añadido
- **Manual de Ingesta (`docs/06-ingesta-y-modelos-de-carga.md`):** Cinco modelos de carga sin capas físicas intermedias, `contracts/ingestion-pipeline.ts` y `sql/03-streaming-cdc-and-bi-views.sql`.
- **Manual de BI y Visualización (`docs/07-integracion-bi-y-visualizacion.md`):** *Headless Semantic Gateway* (Arrow Flight SQL / Postgres Wire), materializaciones selectivas, política *Import/Extract* y `schemas/bi-gateway.json`.
- **Infografía comparativa (`assets/sdl-linkedin.jpg`).**

---

## [v2.0.0] — 2026-12-05

### Añadido
- Estructura modular completa de **Single Data Layer (SDL)**:
  - `docs/01-arquitectura-y-tesis.md` a `docs/05-manual-de-operacion.md` y edición consolidada `docs/manual-single-data-layer.md`.
  - Esquemas formales `schemas/ontology.schema.json` y `schemas/mcp-tools.json`.
  - Contratos `contracts/connector.ts`, ejemplo `examples/ontology.example.json` y DDL Apache Iceberg `sql/01-iceberg-ddl.sql`, `sql/02-wap-and-maintenance.sql`.

---

[v2.8.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.7.0...v2.8.0
[v2.7.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.6.0...v2.7.0
[v2.6.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.5.0...v2.6.0
[v2.5.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.4.0...v2.5.0
[v2.4.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.3.0...v2.4.0
[v2.3.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.2.0...v2.3.0
[v2.2.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.1.0...v2.2.0
[v2.1.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.0.0...v2.1.0
[v2.0.0]: https://github.com/Badn3o/SingleDataLayer/releases/tag/v2.0.0
