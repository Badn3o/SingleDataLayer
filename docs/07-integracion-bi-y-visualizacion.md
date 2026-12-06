# 07 · Manual de Integración con BI Tradicional, Visualización y Ciencia de Datos (ML)

**Autor:** David Sanz  
**Documento:** Manual de Explotación (BI, Visualización y ML) · Serie *Single Data Layer (SDL)*

---

## 1. El Problema: ¿Dónde Encajan Power BI, Tableau, Looker, Superset y los Pipelines de ML en SDL?

Una duda recurrente al abandonar el modelo Medallion es: *«Si eliminamos la capa Gold física y limitamos `ObjectQuery` a 10.000 filas en JSON para agentes, ¿a qué se conectan Power BI, Tableau, Looker, Superset o los entornos de entrenamiento de Machine Learning (PyTorch, Polars, Spark, Ray)?»*

Si conectamos estas herramientas o *notebooks* directamente a los ficheros Parquet del sustrato único mediante credenciales S3/ADLS o SQL libre, **destruimos la arquitectura SDL**:
1. **Fuga de semántica y *train-serving skew*:** cada analista en DAX/LookML y cada científico de datos en Python reescribe su propia definición de "ingreso neto" o "cliente activo", provocando divergencia entre el *dashboard*, el modelo predictivo y el agente de IA.
2. **Evasión de seguridad y PII:** el BI tradicional o un *notebook* de entrenamiento podría leer columnas sensibles (`pii`) en claro o saltarse el aislamiento multi-tenant (RLS).
3. **Extracciones descontroladas (*Import Mode* / copias CSV):** descargar millones de filas en ficheros locales (`.pbix`, `.hyper`, `.parquet` sueltos) crea copias opacas sin reproducibilidad ni trazabilidad.

**Principio rector en SDL:** *Las herramientas de BI tradicional, las aplicaciones operativas y los pipelines de Ciencia de Datos / ML son consumidores de primer orden del **Camino de Consulta Gobernado ($\mathcal{Q}_{\text{gov}}$)**, igual que los agentes de IA. Comparten la misma Ontología ($\mathcal{O}$) y las mismas reglas RLS/PII, variando únicamente el protocolo de transporte y el perfil de caudal.*

```mermaid
flowchart TB
    subgraph Clients["Consumidores de Explotación"]
        BI["BI Tradicional\n(Power BI · Tableau · Superset · Looker)"]
        ML["Ciencia de Datos y ML\n(Polars · PyArrow · PyTorch · Spark · Ray)"]
        APP["Aplicaciones Web / Lentes Operativas"]
        AGT["Agentes de IA Autónomos"]
    end

    subgraph Transports["Adaptadores de Protocolo"]
        GW["BI Semantic Gateway\n(Arrow Flight SQL · Postgres Wire)"]
        ARR["Canal Masivo BatchExportQuery\n(Arrow Flight · Arrow IPC Stream)"]
        API["REST / GraphQL Declarativo"]
        MCP["Servidor MCP (JSON-RPC 2.0)"]
    end

    subgraph Core["Núcleo Único de Gobierno (Q_gov + O)"]
        GOV["Governed Query Path: RBAC · RLS/CLS · PII Masking · FinOps"]
        ONT["Ontología Neutral (E, R, B, S, G, V)"]
        CACHE["Caché / Materializaciones Selectivas (semanticViews)"]
    end

    subgraph Storage["Sustrato Físico Único"]
        ICE["Apache Iceberg (main / Ramas Sandbox / Tags)"]
    end

    BI --> GW --> GOV
    ML --> ARR --> GOV
    APP --> API --> GOV
    AGT --> MCP --> GOV
    GOV <--> ONT
    GOV <--> CACHE
    GOV --> ICE
    CACHE --> ICE
```

---

## 2. Tres Patrones de Integración para Herramientas de Visualización

### Patrón 1 · *Headless Semantic Gateway* (DirectQuery Gobernado)
- **Cómo funciona:** Se despliega un *gateway* compatible con **Arrow Flight SQL** o **Postgres Wire Protocol** (por ejemplo, sobre Trino, DuckDB o un proxy ligero) conectado al `Governed Query Path`.
- **Qué ve la herramienta BI:** Power BI, Tableau o Superset no ven las tablas físicas ni columnas crudas; ven únicamente el catálogo de **`semanticViews`** ($V$) y las proyecciones autorizadas de **`objectTypes`** ($E$) sin columnas PII sin enmascarar (ver [`sql/03-streaming-cdc-and-bi-views.sql`](../sql/03-streaming-cdc-and-bi-views.sql)).
- **Garantía:** Cualquier consulta SQL/DAX emitida por el *dashboard* hereda automáticamente el predicado RLS (`tenant_id`), la caché por `(query_hash, snapshot_id)` y el registro en `sdl.governance.agent_traces` (`actor_type = 'human'`).

### Patrón 2 · Materializaciones Selectivas para Latencia Sub-Segundo
- **El reto:** Un cuadro de mando ejecutivo con 20 visualizaciones simultáneas sobre decenas de millones de filas exige respuestas $<1\text{ s}$, algo difícil si cada gráfico agrega al vuelo.
- **Cómo se resuelve sin volver a Medallion:** Las `semanticViews` definidas en la ontología admiten `materialized: true` y `refreshSlaMinutes` (ver [`schemas/ontology.schema.json`](../schemas/ontology.schema.json)).
- **Diferencia crítica frente a *Gold*:**
  - Son **proyecciones efímeras y regenerables** declaradas dentro de la ontología, no tablas maestras de negocio independientes.
  - Si se elimina la materialización, la `semanticView` sigue funcionando exactamente igual sobre el sustrato único (solo cambia la latencia).

### Patrón 3 · Gobierno Estricto del Modo *Import / Extract*
Muchas herramientas BI requieren modo *Import* para cálculos complejos en memoria. En lugar de prohibirlo o dejarlo sin control, el archivo [`schemas/bi-gateway.json`](../schemas/bi-gateway.json) impone cuatro reglas (`extractPolicy`):
1. `allowRawTableExtract: false` — Prohibido extraer tablas crudas del catálogo Iceberg.
2. `requireSemanticViewOrObjectQuery: true` — Toda extracción debe originarse en una `semanticView` o `ObjectQuery` gobernada (con PII ya enmascarada y RLS aplicado).
3. `requireSnapshotPinning: true` — Cada extracción registra el `snapshotId` (o `Tag` mensual) del que procede, garantizando trazabilidad ante auditorías financieras.
4. `maxExtractRows` — Tope explícito de filas por extracción (ej. `500.000`) para evitar volcados masivos no autorizados.

---

## 3. Perfil de Explotación Masiva para Ciencia de Datos y Machine Learning (`BatchExportQuery`)

Los agentes interactivos operan bajo el límite de seguridad `MAX_POLICY_LIMIT = 10.000` filas en JSON (`ObjectQuery`), pensado para proteger la ventana de contexto del LLM y la memoria del servidor MCP. Sin embargo, entrenar un modelo de propensión, detección de fraude o previsión de demanda requiere **millones de filas** en formato columnar de alto rendimiento.

Dar a los científicos de datos acceso IAM directo a los ficheros Parquet de S3/ADLS rompería el aislamiento RLS, expondría PII en claro en *notebooks* y provocaría *train-serving skew*. En su lugar, SDL habilita el método **`DataConnector.exportBatch(BatchExportQuery, ctx)`** ([`contracts/connector.ts`](../contracts/connector.ts)):

1. **Transporte Columnar *Zero-Copy* sin el Tope de 10.000 Filas:**
   - Transfiere lotes `RecordBatch` paginados (`batchSizeRows`, ej. `65.536`) mediante **Apache Arrow Flight**, **Arrow IPC Stream** o **Parquet paginado**, consumibles directamente desde `pyarrow`, `polars`, `duckdb`, `ray.data` o `torch.utils.data.IterableDataset` sin serialización JSON intermedia.
2. ***Snapshot Pinning* Obligatorio para Reproducibilidad Científica:**
   - A diferencia de las consultas interactivas donde `snapshotId` es opcional, `BatchExportQuery` **exige `snapshotId` explícito** (o la referencia a un `TAG` inmutable de entrenamiento).
   - Esto garantiza reproducibilidad bit-a-bit de cualquier experimento registrado en MLflow/W&B y elimina el *data leakage* temporal entre particiones de entrenamiento y validación.
3. **RLS Determinista y Tokenización PII Server-Side (`piiMaskingMode`):**
   - El predicado `tenant_id = ctx.tenantId` se empuja al motor de lectura antes de emitir el primer `RecordBatch`.
   - En modo `deterministic-hash`, las columnas `pii` (ej. email o documento de identidad) se transforman en servidor mediante HMAC criptográfico determinista, permitiendo agrupar secuencias o construir *features* de comportamiento por individuo sin que ningún valor PII en claro abandone el sustrato.
4. **Presupuesto FinOps en Bytes (`maxBytesScanned`) y Aislamiento de Cómputo:**
   - Sustituye el límite de filas por un techo explícito de bytes escaneados (`maxBytesScanned`) y exige filtro de ventana/partición en entidades marcadas con `largeTable: true` (*Pruning Gate*).
   - Las lecturas `exportBatch` se enrutan a un *pool* de trabajadores analíticos separado del *serving pool* interactivo, preservando la latencia `p95 <= 2s` de BI y agentes.
5. **Exploración *Sandbox* y Escritura de Predicciones (*Inference Write-Back*):**
   - La experimentación *ad-hoc* de *feature engineering* y el volcado de *scores* de inferencia por lotes nunca escriben sobre `main`; operan sobre ramas Iceberg aisladas (`sandbox_<experimento>` con TTL de 7 días o `wap_scoring_<fecha>` con *Audit Gate* previo al `fast_forward`).

### Matriz de los Tres Perfiles de Consumo Gobernado en SDL

| Perfil de consumo | Contrato / Protocolo | Tope de volumen | Requisito de `snapshotId` | Caso de uso principal |
|---|---|---|---|---|
| **Agéntico / Operativo** | `ObjectQuery` · MCP JSON-RPC / REST | $\le 10.000$ filas (`MAX_POLICY_LIMIT`) | Automático (fija cabeza de `main` si se omite) | Razonamiento de agentes, UI transaccional, auditoría puntual. |
| **BI y Cuadros de Mando** | `semanticViews` · Arrow Flight SQL / PG Wire | DirectQuery agregado; Extract $\le 500.000$ filas | Automático por caché `(query_hash, snapshot_id)` / obligatorio en Extract | Power BI, Tableau, Looker, Superset con latencia $<1\text{–}2\text{ s}$. |
| **Ciencia de Datos y ML** | `BatchExportQuery` · Arrow Flight / IPC Stream | **Sin tope de 10k filas**; acotado por `maxBytesScanned` | **Obligatorio** (*Snapshot Pinning* estricto) | Entrenamiento ML, validación *point-in-time*, inferencia masiva. |

---

## 4. Comparativa: Explotación BI/ML en Medallion vs. *Single Data Layer*

| Aspecto | Medallion (*Gold* + Feature Silos) | *Single Data Layer* (SDL) |
|---|---|---|
| **Fuente de verdad** | Tablas *Gold* + lógica duplicada en DAX/LookML y scripts Python | **Única:** Ontología ($\mathcal{O}$), `semanticViews` ($V$) y `BatchExportQuery` |
| **Consistencia BI · ML · IA** | Baja (*train-serving skew* y discrepancias entre dashboard y agente) | **100 % consistente** (los tres consumen el mismo núcleo gobernado) |
| **Seguridad RLS / PII** | Reconfigurada en cada BI y vulnerada al exportar Parquet a *notebooks* | **Centralizada** en el *Governed Query Path* (enmascaramiento y *deterministic-hash*) |
| **Time-to-Market de KPI / Feature** | Modificar y re-ejecutar pipelines físicos *Bronze → Silver → Gold* | Declarar en Git (`ontology.json`) + validación automática CI/CD |

---

## 5. Checklist de Despliegue para Equipos de BI y Ciencia de Datos

1. **Configurar el *Gateway* BI:** Definir cada endpoint en [`schemas/bi-gateway.json`](../schemas/bi-gateway.json) con `enforceRls: true`, `maskPiiByDefault: true`, `cacheTtlSeconds` y `maxConcurrentQueries`.
2. **Publicar vistas semánticas:** Exponer únicamente vistas agregadas ($V$) o entidades con `status: "healthy"` en el esquema SQL del *gateway*.
3. **Habilitar el canal Arrow Flight para ML:** Exigir `exportBatch` con `snapshotId` obligatorio, `maxBytesScanned` por proyecto y ramas `sandbox_*` con expiración automática para experimentación.
4. **Activar observabilidad unificada:** Verificar que las consultas humanas de BI, las descargas Arrow de ML y las llamadas MCP agénticas se registran en `sdl.governance.agent_traces` para una atribución FinOps integral.
