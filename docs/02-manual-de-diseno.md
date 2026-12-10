# 02 · Manual de Diseño: Especificación de Cada Elemento

**Autor:** David Sanz  
**Documento:** Manual de Diseño · Serie *Single Data Layer (SDL)*

---

## 1. Modelo Formal de la Ontología Neutral ($\mathcal{O}$)

La ontología reside fuera del motor de datos como un artefacto declarativo (`Ontology-as-Code`) validado por el esquema formal [`schemas/ontology.schema.json`](../schemas/ontology.schema.json) (JSON Schema Draft 2020-12). Formalmente:

$$\mathcal{O} = (E, R, B, S, G, V)$$

| Conjunto | Clave JSON | Responsabilidad |
|---|---|---|
| **$E$ (Entidades)** | `objectTypes` | Conceptos de negocio con `primaryKey` (simple o compuesta desde v2.7.0), `status` operativo (`healthy` \| `degraded` \| `deprecated`), `temporalMode` (`current_state` \| `scd_type_2` \| `bitemporal` \| `append_only`), `freshnessSlaMinutes` y propiedades tipadas (incluyendo `documentRef`). |
| **$R$ (Relaciones)** | `links` | Vínculos tipados (`1:1`, `1:N`, `N:1`, `N:M`) con `joinKeys`, `measuredCoverage` empírica y `temporalWindow` ISO-8601. |
| **$B$ (Enlaces)** | `bindings` | Mapeo por conector (`catalog`, `namespace`, `table`, `freshnessColumn` (`null` en maestras desde v2.7.0), `columns`) + lista explícita `unbound` con `unboundEvidence` opcional. |
| **$S$ (Estándares)** | `standard` (por propiedad) | Asociación semántica verificada (`exact`, `approximate`, `related`) hacia `schema.org`, `GS1`, `ISO` o `FHIR`. |
| **$G$ (Gobierno)** | `owner`, `sensitivity`, `maskingPolicy`, `rlsPolicy`, `vectorIndex` | Propietario de negocio, clasificación (`public`, `internal`, `confidential`, `pii`), enmascaramiento, aislamiento multi-tenant (RLS) y reglas `preRetrievalRls` para RAG. |
| **$V$ (Vistas Semánticas)** | `semanticViews` | Cubos y métricas agregadas mono-entidad (`baseObjectType`) o multi-entidad (`sourceObjectTypes` + `joinLinks`) separadas de $E$. |

### Diagrama Entidad-Relación de referencia

```mermaid
erDiagram
    CUSTOMER ||--o{ ORDER : "orderOfCustomer (N:1, SCD2, cov: 0.987)"
    ORDER ||--o{ SHIPMENT : "shipmentOfOrder (N:1, cov: 0.994)"
    CUSTOMER {
        string customerVersionId PK "SCD2 surrogate key"
        string customerId "schema.org:identifier"
        string tenantId "RLS Key"
        string email "PII: partial"
        timestamp validFrom "SCD2 start"
        timestamp validTo "SCD2 end"
        boolean isCurrent "Active flag"
    }
    ORDER {
        string orderId PK "schema.org:orderNumber"
        string tenantId "RLS Key"
        string customerId FK
        string customerEmail "PII: redact"
        number totalAmount "internal"
        documentRef contractDocRef "RAG vectorIndex + preRetrievalRls"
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
- **Vistas Semánticas ($V$):** Representan agregaciones, cruces gobernados o cubos multidimensionales con distinto grano (ej. `dailyOrdersByTenant`, `orderFulfillmentSummary`). Se declaran en `semanticViews` referenciando las entidades origen y sus expresiones de métrica.

### 2.1. Temporalidad Histórica SCD Tipo 2 (`temporalMode`)

Aunque Apache Iceberg ofrece *Time Travel* por `snapshotId` (tiempo de transacción física), muchas auditorías de negocio y modelos analíticos necesitan reconstruir el estado histórico válido en el tiempo de negocio (*Valid Time*, p. ej., a qué segmento pertenecía un `Customer` en la fecha de compra). La SDL soporta **Slowly Changing Dimensions (SCD) Tipo 2** de forma declarativa en `objectTypes`:

- **`temporalMode`**: `"current_state"` (por defecto), `"scd_type_2"`, `"bitemporal"` o `"append_only"`.
- **`validFromProperty` y `validToProperty`** *(obligatorios por JSON Schema cuando `temporalMode` es `"scd_type_2"` o `"bitemporal"`)*: nombran las propiedades `date`/`timestamp` que delimitan el intervalo semiabierto $[\text{validFrom}, \text{validTo})$.
- **`isCurrentProperty`** *(opcional)*: propiedad booleana de atajo para consultar la versión vigente sin filtros de rango.
- **Invariante de clave y bitemporalidad:** En entidades `scd_type_2`, `primaryKey` identifica la versión única de fila (ej. `customerVersionId`), mientras el *Audit Gate* WAP verifica la no superposición de intervalos para una misma clave natural (`customerId`). Al combinar `snapshotId` (qué sabía la plataforma) con `[validFromProperty, validToProperty)` (qué era vigente en negocio), la SDL obtiene trazabilidad **bitemporal** nativa.

### 2.2. Vistas Semánticas Multi-Entidad (`sourceObjectTypes` y `joinLinks`)

Para evitar que analistas o agentes ejecuten *joins* SQL arbitrarios fuera de contrato, `semanticViews` soporta tanto vistas simples como vistas multi-entidad gobernadas:

- **Compatibilidad hacia atrás (mono-entidad):** las vistas clásicas siguen declarando `"baseObjectType": "Order"` (obligatorio solo si no se especifica `sourceObjectTypes`).
- **Vistas multi-entidad (`sourceObjectTypes` + `joinLinks`):** declaran el array de entidades participantes (p. ej. `["Order", "Shipment"]`) y `"joinLinks": ["shipmentOfOrder"]` (obligatorio en JSON Schema cuando `sourceObjectTypes` combina 2 o más entidades) referenciando exclusivamente vínculos tipados en `links` ($R$). Así, el compilador del *Semantic Gateway* resuelve el cruce heredando automáticamente las claves de unión (`joinKeys`), la cobertura medida (`measuredCoverage`) y las políticas RLS de cada entidad participante.

### 2.3. Propiedades Multimodales para RAG Gobernado (`documentRef` y `vectorIndex`)

Para unificar datos tabulares y no estructurados bajo **Agentic SPOT** (véase [09 · Datos No Estructurados y RAG](09-datos-no-estructurados-y-rag.md)), las propiedades de una entidad soportan:

- **`type: "documentRef"`:** declara una referencia tipada hacia documentos externos (contratos PDF, albaranes, tickets) mapeada en `bindings` a su URI o identificador documental.
- **`vectorIndex`:** bloque declarativo opcional que enlaza la propiedad con su índice vectorial (`indexName`, `embeddingModel`, `dimensions`, `chunkMetadataFields`), imponiendo por validación de esquema dos invariantes de gobierno:
  1. **`preRetrievalRls: true` (constante obligatoria):** prohíbe indexar o consultar fragmentos vectoriales sin filtrado previo por `tenant_id` y `sensitivity` antes de la recuperación semántica.
  2. **`purgeOnErasure: true` (por defecto):** acopla el ciclo de vida de los *chunks* vectoriales al protocolo GDPR de la entidad padre (véase [11 · Gobierno Computacional y DAMA-DMBOK2](11-gobierno-computacional-dama.md)).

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
Continúa con el [Manual de Implementación](03-manual-de-implementacion.md) para desplegar cada capa paso a paso, o revisa el [Manual de Gobierno Computacional y DAMA-DMBOK2](11-gobierno-computacional-dama.md).
