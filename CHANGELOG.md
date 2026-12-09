# Changelog

Todos los cambios relevantes de la especificación **Single Data Layer (SDL)** / **Agentic SPOT** se versionan siguiendo **Semantic Versioning (SemVer)** y etiquetas Git anotadas para facilitar la comparación directa entre versiones.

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

[v2.5.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.4.0...v2.5.0
[v2.4.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.3.0...v2.4.0
[v2.3.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.2.0...v2.3.0
[v2.2.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.1.0...v2.2.0
[v2.1.0]: https://github.com/Badn3o/SingleDataLayer/compare/v2.0.0...v2.1.0
[v2.0.0]: https://github.com/Badn3o/SingleDataLayer/releases/tag/v2.0.0
