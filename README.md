# Single Data Layer (SDL)

> **Superando el modelo Medallion mediante Ontología Neutral, Camino de Consulta Gobernado y Lakehouse Agéntico**

**Autor:** David Sanz · **Licencia / Uso:** Especificación abierta de arquitectura de datos · **Versión:** 2.0

---

## Qué es la *Single Data Layer* (SDL)

La arquitectura **Single Data Layer (SDL)** propone sustituir la progresión física en tres capas del modelo *Medallion* (*Bronze → Silver → Gold*) por **un único sustrato de almacenamiento abierto y versionable** (Apache Iceberg) gobernado desde el exterior por una **Ontología Neutral de Plataforma (*Ontology-as-Code*)**, un **Camino de Consulta Declarativo** sin SQL libre y un **Plano de Control Agéntico** expuesto vía **Model Context Protocol (MCP)**.

```mermaid
flowchart LR
    subgraph MED["Modelo Medallion Tradicional (3 copias físicas)"]
        direction LR
        M0["Fuentes"] --> M1["Bronze"] --> M2["Silver"] --> M3["Gold"] --> M4["BI / SQL libre"]
    end

    subgraph SDL["Single Data Layer (1 sustrato + Ontología + Control Agéntico)"]
        direction LR
        S0["Fuentes"] --> S1["Sustrato Único Iceberg\n(Snapshots · WAP Branches · Tags)"]
        S1 <--> S2["Conector Declarativo\n(ObjectQuery · RLS/CLS · PII)"]
        S2 <--> S3["Ontología Neutral\n(Ontology-as-Code)"]
        S2 --> S4["BI / Apps / Agentes IA (MCP)"]
    end
```

---

## Mapa del Repositorio

### 1. Serie de Manuales Técnicos

| Documento | Alcance | Contenido principal |
|---|---|---|
| [`docs/01-arquitectura-y-tesis.md`](docs/01-arquitectura-y-tesis.md) | **Arquitectura y Tesis** | Crítica al modelo Medallion, definición formal $\text{SDL} = \langle \mathcal{S}_{\text{físico}}, \mathcal{O}, \mathcal{Q}_{\text{gov}}, \mathcal{C}_{\text{agéntico}} \rangle$, comparativa Iceberg/Delta/Hudi, límites y matriz de decisión. |
| [`docs/02-manual-de-diseno.md`](docs/02-manual-de-diseno.md) | **Manual de Diseño** | Especificación $\mathcal{O}=(E,R,B,S,G,V)$, diagrama ER, entidades vs. vistas semánticas, evolución de esquema (SemVer), contratos TypeScript, MCP JSON-RPC 2.0 y trazas OpenTelemetry GenAI. |
| [`docs/03-manual-de-implementacion.md`](docs/03-manual-de-implementacion.md) | **Manual de Implementación** | Guía paso a paso: DDL Iceberg, compilación *Scoped Fail-Closed*, *Governed Query Path* (RLS/CLS + PII), servidor MCP de solo lectura y flujo WAP con diagrama de secuencia. |
| [`docs/04-manual-de-verificacion.md`](docs/04-manual-de-verificacion.md) | **Manual de Verificación** | Matriz de pruebas en 5 niveles (integridad ontológica, seguridad adversaria, *snapshot pinning*, puertas WAP, ráfagas agénticas) y marco cuantitativo (SAF, $L_{e2e}$, TCO). |
| [`docs/05-manual-de-operacion.md`](docs/05-manual-de-operacion.md) | **Manual de Operación (SRE)** | Mantenimiento autónomo (*compaction*, *expire_snapshots*), SLIs/SLOs, diagrama de estados, modelo FinOps (*Pruning Gate* + *Circuit Breaker*), *runbooks* y BCP/DR. |
| [`docs/manual-single-data-layer.md`](docs/manual-single-data-layer.md) | **Edición Consolidada** | Documento íntegro en un único fichero para lectura continua o exportación académica. |

### 2. Artefactos Técnicos, Contratos y Esquemas

| Ruta | Tipo | Descripción |
|---|---|---|
| [`schemas/ontology.schema.json`](schemas/ontology.schema.json) | JSON Schema (Draft 2020-12) | Esquema formal para validar instancias de ontología (`objectTypes`, `links`, `bindings`, `semanticViews`). |
| [`schemas/mcp-tools.json`](schemas/mcp-tools.json) | Especificación MCP | Definición JSON-RPC 2.0 de *Resources* (`ontology://catalog`, `ontology://standards`), *Tools* (`sdl_query_objects`, `sdl_check_freshness`) y códigos de error. |
| [`contracts/connector.ts`](contracts/connector.ts) | Contratos TypeScript | Interfaces `DataConnector`, `ObjectQuery`, `QueryFilter`, `ExecutionContext`, `ObjectSet`, `ConnectorResult<T>` y `ConnectorHealth`. |
| [`examples/ontology.example.json`](examples/ontology.example.json) | Ejemplo validado | Instancia completa de ontología con `Order`, `Shipment`, vínculo `shipmentOfOrder`, *bindings* Iceberg y `semanticViews`. |
| [`sql/01-iceberg-ddl.sql`](sql/01-iceberg-ddl.sql) | DDL Apache Iceberg | Creación de *namespaces*, tablas con *hidden partitioning*, `write.wap.enabled = true` y tabla de trazas `agent_traces`. |
| [`sql/02-wap-and-maintenance.sql`](sql/02-wap-and-maintenance.sql) | SQL Operativo / WAP | Flujo completo *Write-Audit-Publish* (`CREATE BRANCH`, `fast_forward`, `cherrypick_snapshot`), *Tags* y procedimientos `CALL sdl.system.*`. |

---

## Pilares de la Arquitectura

1. **Sustrato Físico Único ($\mathcal{S}_{\text{físico}}$):** Una única ingesta sobre **Apache Iceberg** con *snapshots* inmutables, *time-travel*, *hidden partitioning* y ramas WAP sin duplicación física.
2. **Ontología Neutral ($\mathcal{O}$):** El significado del negocio, las claves de unión verificadas con cobertura empírica, los estándares (`schema.org`, `GS1`, `ISO`, `FHIR`) y la clasificación PII viven fuera del motor como código versionado.
3. **Camino de Consulta Gobernado ($\mathcal{Q}_{\text{gov}}$):** Cero SQL libre; consultas declarativas (`ObjectQuery`) con listas blancas, RLS/CLS determinista, enmascaramiento PII y control FinOps.
4. **Plano de Control Agéntico ($\mathcal{C}_{\text{agéntico}}$):** Exposición vía **MCP** en solo lectura por defecto, *snapshot pinning* para reproducibilidad determinista y trazabilidad **W3C Trace Context / OpenTelemetry GenAI**.

---

## Validación Rápida del Ejemplo de Ontología

```bash
python -c "import json, jsonschema; s=json.load(open('schemas/ontology.schema.json')); d=json.load(open('examples/ontology.example.json')); jsonschema.validate(d, s); print('VALIDATED OK')"
```

---

## Referencias Fundamentales

- **Armbrust, M., Ghodsi, A., Xin, R., & Zaharia, M. (2021).** *Lakehouse: A New Generation of Open Platforms that Unify Data Warehousing and Advanced Analytics*. CIDR 2021.
- **Dehghani, Z. (2022).** *Data Mesh: Delivering Data-Driven Value at Scale*. O'Reilly Media.
- **Saring, J. (2025).** *Agentic AI Lakehouse: A Guide*. ITNEXT / LakeOps.
- **Apache Software Foundation.** *Apache Iceberg Table Specification (v2/v3)*. https://iceberg.apache.org/spec/
- **Anthropic / Agentic AI Foundation (Linux Foundation).** *Model Context Protocol (MCP) Specification*. https://modelcontextprotocol.io/
- **CNCF.** *OpenTelemetry Semantic Conventions for Generative AI (`gen_ai.*`)*. https://opentelemetry.io/docs/specs/semconv/gen-ai/
- **Kimball, R., & Ross, M. (2013).** *The Data Warehouse Toolkit* (3rd ed.). Wiley.
- **Inmon, W. H. (1992).** *Building the Data Warehouse*. QED / John Wiley & Sons.
