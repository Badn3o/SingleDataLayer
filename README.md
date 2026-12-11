# Single Data Layer (SDL)

> **Superando el modelo Medallion mediante Ontología Neutral, Camino de Consulta Gobernado y Lakehouse Agéntico**

**Autor:** David Sanz · **Licencia:** [MIT](LICENSE) · **Versión:** 2.8.0

---

## Qué es la *Single Data Layer* (SDL) y *Agentic SPOT*

La arquitectura **Single Data Layer (SDL)** materializa el paradigma **Agentic SPOT (*Single Point of Truth*)**: un único punto de verdad semántico, transaccional y de gobierno para **BI tradicional, aplicaciones y agentes de IA**. Para lograrlo, sustituye la progresión física en tres capas del modelo *Medallion* (*Bronze → Silver → Gold*) por **un único sustrato de almacenamiento abierto y versionable** (Apache Iceberg) gobernado desde el exterior por una **Ontología Neutral de Plataforma (*Ontology-as-Code*)**, un **Camino de Consulta Declarativo** sin SQL libre y un **Plano de Control** unificado vía **Model Context Protocol (MCP)**.

![Single Data Layer vs Medallion](assets/sdl-linkedin.jpg)

```mermaid
flowchart LR
    subgraph ING["Modelos de Ingesta"]
        I1["Batch / Micro-Batch WAP"]
        I2["Streaming / CDC (Merge-on-Read)"]
        I3["Federado Virtual (DataConnector)"]
    end

    subgraph SDL["Sustrato Único Iceberg"]
        S1["Tablas Abiertas Únicas\n(Snapshots · WAP Branches · Quarantine · Tags)"]
    end

    subgraph GOV["Núcleo de Gobierno y Semántica"]
        S2["Governed Query Path\n(ObjectQuery · RLS/CLS · PII · FinOps)"]
        S3["Ontología Neutral\n(E, R, B, S, G, V, K, C)"]
    end

    subgraph EXP["Explotación Unificada"]
        E1["BI Tradicional (Arrow Flight / Postgres Wire)"]
        E2["Apps Web (REST / Declarativo)"]
        E3["Agentes IA (MCP JSON-RPC 2.0)"]
    end

    I1 --> S1
    I2 --> S1
    I3 -.-> S2
    S1 <--> S2
    S2 <--> S3
    S2 --> E1
    S2 --> E2
    S2 --> E3
```

---

## Mapa del Repositorio

### 1. Serie de Manuales Técnicos (Arquitectura, Diseño, Implementación, Ingesta, BI, Verificación y Operación)

| Documento | Alcance | Contenido principal |
|---|---|---|
| [`docs/00-manifiesto-agentic-spot.md`](docs/00-manifiesto-agentic-spot.md) | **Manifiesto Agentic SPOT** | El paradigma *Single Point of Truth* para IA agéntica (Estado, Semántica, Gobierno, Fiabilidad), cómo encaja e interfiere con SDL y blindaje frente a SPOF/Data Mesh. |
| [`docs/01-arquitectura-y-tesis.md`](docs/01-arquitectura-y-tesis.md) | **Arquitectura y Tesis** | Crítica al modelo Medallion, definición formal $\text{SDL} = \langle \mathcal{S}_{\text{físico}}, \mathcal{O}, \mathcal{Q}_{\text{gov}}, \mathcal{C}_{\text{agéntico}} \rangle$, comparativa Iceberg/Delta/Hudi, límites y matriz de decisión. |
| [`docs/02-manual-de-diseno.md`](docs/02-manual-de-diseno.md) | **Manual de Diseño** | Especificación $\mathcal{O}=(E,R,B,S,G,V)$, diagrama ER, entidades vs. vistas semánticas, evolución de esquema (SemVer), contratos TypeScript, MCP JSON-RPC 2.0 y trazas OpenTelemetry GenAI. |
| [`docs/03-manual-de-implementacion.md`](docs/03-manual-de-implementacion.md) | **Manual de Implementación** | Guía paso a paso: DDL Iceberg, compilación *Scoped Fail-Closed*, *Governed Query Path* (RLS/CLS + PII), servidor MCP de solo lectura y flujo WAP con diagrama de secuencia. |
| [`docs/04-manual-de-verificacion.md`](docs/04-manual-de-verificacion.md) | **Manual de Verificación** | Matriz de pruebas en 5 niveles (integridad ontológica, seguridad adversaria, *snapshot pinning*, puertas WAP, ráfagas agénticas) y marco cuantitativo (SAF, $L_{e2e}$, TCO). |
| [`docs/05-manual-de-operacion.md`](docs/05-manual-de-operacion.md) | **Manual de Operación (SRE)** | Mantenimiento autónomo (*compaction*, *expire_snapshots*), SLIs/SLOs, diagrama de estados, modelo FinOps (*Pruning Gate* + *Circuit Breaker*), *runbooks* y BCP/DR. |
| [`docs/06-ingesta-y-modelos-de-carga.md`](docs/06-ingesta-y-modelos-de-carga.md) | **Ingesta y Modelos de Carga** | Cinco modelos (*Batch WAP*, *Streaming CDC Merge-on-Read*, *Federado Virtual*, *Raw Archive*, *Enriquecimiento Agéntico*), *SchemaContractGate* y ramas de cuarentena. |
| [`docs/07-integracion-bi-y-visualizacion.md`](docs/07-integracion-bi-y-visualizacion.md) | **BI y Visualización** | Encaje de Power BI, Tableau, Looker y Superset mediante *Headless Semantic Gateway* (Arrow Flight SQL), materializaciones selectivas y gobierno de *Import/Extract*. |
| [`docs/08-migracion-desde-medallion.md`](docs/08-migracion-desde-medallion.md) | **Migración desde Medallion** | Estrategia *Strangler Fig* en 3 fases (envolver, desviar nuevas fuentes, apagar capas redundantes), paridad en sombra y riesgos de transición. |
| [`docs/09-datos-no-estructurados-y-rag.md`](docs/09-datos-no-estructurados-y-rag.md) | **Multimodalidad y RAG** | Integración de documentos y *embeddings* en la ontología, filtrado RLS/PII *pre-retrieval*, trazabilidad y gestión GDPR. |
| [`docs/10-modelo-operativo-y-antipatrones.md`](docs/10-modelo-operativo-y-antipatrones.md) | **Modelo Operativo y RACI** | Gobierno federado en Git (`CODEOWNERS`), matriz RACI, catálogo de 5 antipatrones SDL y límites de adopción. |
| [`docs/11-gobierno-computacional-dama.md`](docs/11-gobierno-computacional-dama.md) | **Gobierno DAMA (Pilar 4)** | Mapeo completo de las 11 áreas DAMA-DMBOK2 a SDL / Agentic SPOT, *Policy-as-Code*, Consejo Federado vs. CI/CD, Sandbox ML y GDPR (*crypto-shredding*). |
| [`docs/12-ontologia-visible-archify.md`](docs/12-ontologia-visible-archify.md) | **Ontología Visible (Archify)** | Proyección derivada de solo lectura hacia Archify IR (`erd`, `lifecycle`, `architecture`, `sequence`/`waterfall`, *Explainers*, PR diffs y *Code Analysis*), escenarios de encaje y líneas rojas *Zero-PII*. |
| [`docs/13-explorador-operativo-e-inspector.md`](docs/13-explorador-operativo-e-inspector.md) | **Explorer `file://` *(Alpha)* e Inspector CLI** | Explorador interactivo autocontenido en **etapa temprana (*Alpha* experimental)** (`file://`, doble lente Negocio/Gobernanza, cero `npm`, cero sockets), Inspector CLI *in-process*, invariantes referenciales cruzados y validación GS1 módulo-10. |
| [`docs/14-business-ontology-e-interoperabilidad.md`](docs/14-business-ontology-e-interoperabilidad.md) | **Business Ontology e Interoperabilidad (v2.8.0)** | Capa de significado gobernado $\mathcal{O}=(E,R,B,S,G,V,K,C)$ (`businessConcepts`, `conceptRelationships`), invariantes anti-deriva, linaje causal acotado, MCP `ontology://concepts` / `sdl_trace_concept` y puente determinista con Snowflake Horizon (`SELECT SYSTEM$...`, reconciliación de deriva). |
| [`docs/manual-single-data-layer.md`](docs/manual-single-data-layer.md) | **Edición Consolidada** | Documento núcleo unificado para lectura continua o exportación académica. |

### 2. Contratos, Esquemas, SQL y Ejemplos

| Ruta | Tipo | Descripción |
|---|---|---|
| [`schemas/ontology.schema.json`](schemas/ontology.schema.json) | JSON Schema (Draft 2020-12) | Esquema formal para validar instancias de ontología (`objectTypes`, `links`, `bindings`, `semanticViews`). |
| [`schemas/mcp-tools.json`](schemas/mcp-tools.json) | Especificación MCP | Definición JSON-RPC 2.0 de *Resources*, *Tools* y códigos de error (`-32602`..`-32005`). |
| [`schemas/bi-gateway.json`](schemas/bi-gateway.json) | Esquema Gateway BI | Configuración de transporte (Arrow Flight SQL / Postgres Wire), caché y política estricta de *Import/Extract*. |
| [`contracts/connector.ts`](contracts/connector.ts) | Contratos TypeScript | Interfaces `DataConnector`, `ObjectQuery`, `QueryFilter`, `ExecutionContext`, `ObjectSet`, `ConnectorResult<T>` y `ConnectorHealth`. |
| [`contracts/ingestion-pipeline.ts`](contracts/ingestion-pipeline.ts) | Contratos Ingesta | Interfaces `IngestionJobConfig`, `IngestionMode`, `SchemaContractGate` y `IngestionAuditResult`. |
| [`examples/ontology.example.json`](examples/ontology.example.json) | Ejemplo validado | Instancia completa de ontología con `Order`, `Shipment`, vínculo `shipmentOfOrder`, *bindings* Iceberg y `semanticViews`. |
| [`sql/01-iceberg-ddl.sql`](sql/01-iceberg-ddl.sql) | DDL Apache Iceberg | Creación de *namespaces*, tablas con *hidden partitioning*, `write.wap.enabled = true` y tabla de trazas `agent_traces`. |
| [`sql/02-wap-and-maintenance.sql`](sql/02-wap-and-maintenance.sql) | SQL Operativo / WAP | Flujo *Write-Audit-Publish* (`CREATE BRANCH`, `fast_forward`, `cherrypick_snapshot`), *Tags* y procedimientos `CALL sdl.system.*`. |
| [`sql/03-streaming-cdc-and-bi-views.sql`](sql/03-streaming-cdc-and-bi-views.sql) | SQL CDC y Vistas BI | Tabla Iceberg `merge-on-read` para streaming CDC, rama de cuarentena y proyección `sv_daily_orders_by_tenant`. |
| [`poc/snowflake_ontology_bridge.py`](poc/snowflake_ontology_bridge.py) | Puente Snowflake (Python, offline) | Egress `compile_sdl_to_snowflake_sql` (solo `SELECT SYSTEM$*_ONTOLOGY_*`) e Ingress `reconcile_snowflake_graph_with_sdl` (deriva de definición, fórmula, representaciones huérfanas y nodos fuera de Git). |
| [`poc/`](poc/README.md) | PoC Ejecutable (Python) | Implementación local (`sdl_engine.py`, `mcp_server.py`, `archify_adapter.py`, `test_sdl_poc.py`) con RLS, PII masking, *BatchExport*, *Snapshot Pinning*, WAP, servidor MCP y compilador Archify IR. |

---

## Validación Rápida y PoC Ejecutable

```bash
# Validar esquemas y ejemplo de ontología
python -c "import json, jsonschema; s=json.load(open('schemas/ontology.schema.json')); d=json.load(open('examples/ontology.example.json')); jsonschema.validate(d, s); print('VALIDATED OK')"

# Ejecutar suite de verificación del PoC local (RLS, PII, Inyección, WAP, Snapshot Pinning)
python -m unittest discover -s poc -v
```

---

## Referencias Fundamentales

- **Armbrust, M., Ghodsi, A., Xin, R., & Zaharia, M. (2021).** *Lakehouse: A New Generation of Open Platforms that Unify Data Warehousing and Advanced Analytics*. CIDR 2021.
- **Dehghani, Z. (2022).** *Data Mesh: Delivering Data-Driven Value at Scale*. O'Reilly Media.
- **Fowler, M. (2004 / 2024).** *Strangler Fig Application*. martinfowler.com.
- **Kleppmann, M. (2017).** *Designing Data-Intensive Applications*. O'Reilly Media.
- **Lewis, P., Perez, E., Piktus, A., et al. (2020).** *Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks*. NeurIPS 2020.
- **Saring, J. (2025).** *Agentic AI Lakehouse: A Guide*. ITNEXT / LakeOps.
- **Apache Software Foundation.** *Apache Iceberg Table Specification (v2/v3)*. https://iceberg.apache.org/spec/
- **Anthropic / Agentic AI Foundation (Linux Foundation).** *Model Context Protocol (MCP) Specification*. https://modelcontextprotocol.io/
- **CNCF.** *OpenTelemetry Semantic Conventions for Generative AI (`gen_ai.*`)*. https://opentelemetry.io/docs/specs/semconv/gen-ai/
- **Kimball, R., & Ross, M. (2013).** *The Data Warehouse Toolkit* (3rd ed.). Wiley.
- **Inmon, W. H. (1992).** *Building the Data Warehouse*. QED / John Wiley & Sons.
