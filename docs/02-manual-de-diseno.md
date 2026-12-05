# 02 · Manual de Diseño: Especificación de Cada Elemento

**Autor:** David Sanz  
**Documento:** Manual de Diseño · Serie *Single Data Layer (SDL)*

---

## 1. Modelo Formal de la Ontología Neutral ($\mathcal{O}$)

La ontología reside fuera del motor de datos como un artefacto declarativo (`Ontology-as-Code`) validado por el esquema formal [`schemas/ontology.schema.json`](../schemas/ontology.schema.json) (JSON Schema Draft 2020-12). Formalmente:

$$\mathcal{O} = (E, R, B, S, G, V)$$

| Conjunto | Clave JSON | Responsabilidad |
|---|---|---|
| **$E$ (Entidades)** | `objectTypes` | Conceptos de negocio con `primaryKey`, `status` operativo (`healthy` \| `degraded` \| `deprecated`), `freshnessSlaMinutes` y propiedades tipadas. |
| **$R$ (Relaciones)** | `links` | Vínculos tipados (`1:1`, `1:N`, `N:1`, `N:M`) con `joinKeys`, `measuredCoverage` empírica y `temporalWindow` ISO-8601. |
| **$B$ (Enlaces)** | `bindings` | Mapeo por conector (`catalog`, `namespace`, `table`, `freshnessColumn`, `columns`) + lista explícita `unbound`. |
| **$S$ (Estándares)** | `standard` (por propiedad) | Asociación semántica verificada (`exact`, `approximate`, `related`) hacia `schema.org`, `GS1`, `ISO` o `FHIR`. |
| **$G$ (Gobierno)** | `owner`, `sensitivity`, `maskingPolicy`, `rlsPolicy` | Propietario de negocio, clasificación (`public`, `internal`, `confidential`, `pii`), política de enmascaramiento y aislamiento multi-tenant (RLS). |
| **$V$ (Vistas Semánticas)** | `semanticViews` | Cubos y métricas agregadas separadas de $E$ para evitar el antipatrón *"un término por cada tabla"*. |

### Diagrama Entidad-Relación de referencia

```mermaid
erDiagram
    ORDER ||--o{ SHIPMENT : "shipmentOfOrder (N:1, cov: 0.994)"
    ORDER {
        string orderId PK "schema.org:orderNumber"
        string tenantId "RLS Key"
        string customerEmail "PII: redact"
        number totalAmount "internal"
        timestamp updatedAt "freshnessColumn"
    }
    SHIPMENT {
        string shipmentId PK
        string tenantId "RLS Key"
        string orderId FK
        timestamp dispatchedAt "freshnessColumn"
    }
```

> Revisa un ejemplo completo y validado en [`examples/ontology.example.json`](../examples/ontology.example.json).

---

## 2. Regla de Oro de Modelado: Entidades vs. Vistas Semánticas

No todo conjunto de datos es un `objectType`:
- **Entidades ($E$):** Representan objetos operacionales con clave primaria única verificada (ej. `Order`, `Shipment`, `Customer`).
- **Vistas Semánticas ($V$):** Representan agregaciones o cubos multidimensionales con distinto grano (ej. `dailyOrdersByTenant`). Se declaran en `semanticViews` referenciando las entidades origen y sus expresiones de métrica.

---

## 3. Matriz de Evolución de Esquema y Versionado (SemVer)

La ontología evoluciona desacoplada del almacenamiento gracias a que Apache Iceberg rastrea columnas por `field-id` y no por nombre físico:

| Cambio en origen / ontología | Compatibilidad | Regla en SDL (`ontology.json` + Iceberg) | Acción en CI/CD |
|---|---|---|---|
| Añadir propiedad opcional | **FULL** | Nuevo `field-id` en Iceberg; propiedad opcional (**MINOR**). | Permitido automáticamente. |
| Ensanchar tipo (`INT` $\to$ `BIGINT`) | **BACKWARD** | Soportado por evolución de tipos Iceberg. | Permitido con test de contrato. |
| Renombrar columna física | **FULL** | Iceberg mantiene el `field-id`; actualizar `bindings` sin romper `objectTypes`. | Transparente para agentes. |
| Deprecar propiedad lógica | **FORWARD** | `deprecated: true` + `sunsetDate` $\ge 30\text{ d}$ (**MINOR**). | Alerta en trazas a consumidores. |
| Eliminar propiedad / cambiar `primaryKey` | **BREAKING** | Prohibido en la misma versión mayor (**MAJOR**). | Bloqueado (*Fail-Closed*) en CI/CD. |

---

## 4. Contrato Declarativo de Conector (`DataConnector` / `ObjectQuery`)

El contrato completo reside en [`contracts/connector.ts`](../contracts/connector.ts). Sus invariantes de diseño son:
1. **Cero SQL libre:** Los consumidores construyen un AST declarativo (`ObjectQuery`) con `properties` opcional cuando existe `aggregation`, unión discriminada `QueryFilter`, ventana temporal `window`, `limit` acotado por política y `traverse` limitado a `maxDepth: 1`.
2. **Reproducibilidad y aislamiento:** Soporte nativo de `snapshotId` (*Snapshot Pinning*) y `branch` (por defecto `main`, o una rama WAP durante auditoría).
3. **Contexto obligatorio (`ExecutionContext`):** Transporta `actorType`, `actorId`, `tenantId`, `userPermissions` y `traceId` (16 bytes hexadecimales).

---

## 5. Especificación del Plano de Control MCP (JSON-RPC 2.0)

El descriptor completo se encuentra en [`schemas/mcp-tools.json`](../schemas/mcp-tools.json):
- **Resources (`resources/list`, `resources/read`):**
  - `ontology://catalog` (`application/json`): Grafo completo de entidades, vínculos, coberturas y estado operativo (`healthy` / `degraded`).
  - `ontology://standards` (`application/json`): Mapeo a estándares externos.
- **Tools (`tools/list`, `tools/call`):**
  - `sdl_query_objects`: Ejecuta `ObjectQuery` con `readOnlyHint: true`, `destructiveHint: false`, fijando automáticamente el `snapshotId` vigente si no se especifica.
  - `sdl_check_freshness`: Devuelve el último timestamp y cumplimiento de SLA.
- **Códigos de error estandarizados:** `-32602` (parámetros fuera de ontología), `-32001` (sin permiso), `-32002` (PII/RLS denegada), `-32003` (cuota superada), `-32004` (*snapshot* expirado), `-32005` (*Pruning Gate* rechazado).

---

## 6. Trazas Agénticas (W3C Trace Context + OpenTelemetry GenAI)

Cada consulta o mutación emite un registro en `sdl.governance.agent_traces` alineado con **W3C Trace Context** y **OpenTelemetry GenAI Semantic Conventions**:
- Identificadores: `trace_id` (32 chars hex, 16 bytes) y `span_id` (16 chars hex, 8 bytes).
- Atributos GenAI/MCP: `gen_ai.provider.name`, `gen_ai.tool.name`, `mcp.method.name`.
- Atributos SDL: `sdl.object_type`, `sdl.query_hash`, `sdl.snapshot_id`, `sdl.branch`, `sdl.rows_returned`, `sdl.bytes_scanned`, `sdl.cache_hit`, `sdl.pii_columns_masked`, `sdl.latency_ms`, `sdl.status`.

---

## Siguiente paso
Continúa con el [Manual de Implementación](03-manual-de-implementacion.md) para desplegar cada capa paso a paso.
