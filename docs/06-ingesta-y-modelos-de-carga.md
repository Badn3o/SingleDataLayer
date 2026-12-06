# 06 · Manual de Ingesta y Modelos de Carga en SDL

**Autor:** David Sanz  
**Documento:** Manual de Ingesta · Serie *Single Data Layer (SDL)*

---

## 1. Principio de Ingesta en *Single Data Layer*

En el modelo Medallion tradicional, la ingesta obliga a aterrizar los datos en una tabla física *Bronze*, copiarlos tras limpieza en *Silver* y volver a copiarlos en *Gold*. En **Single Data Layer (SDL)** se rompe esa cascada física: **la ingesta escribe directamente sobre el sustrato único (Apache Iceberg)** o bien expone la fuente sin copia previa mediante un conector federado.

La calidad, el control de *schema drift* y el aislamiento de datos no verificados no se logran duplicando tablas, sino mediante **ramas WAP (*Write-Audit-Publish*)**, **ramas de cuarentena** y **contratos de esquema** definidos en [`contracts/ingestion-pipeline.ts`](../contracts/ingestion-pipeline.ts).

```mermaid
flowchart LR
    subgraph Sources["Fuentes Heterogéneas"]
        S1["ERP / Batch / Ficheros"]
        S2["CDC / Kafka / Eventos"]
        S3["SaaS / APIs / Legados"]
    end

    subgraph Gate["Puerta de Contrato y Enrutado (SchemaContractGate)"]
        G1["Validación de esquema y tipos"]
        G2{"¿Cumple contrato?"}
    end

    subgraph SDL["Sustrato Único SDL (Apache Iceberg + DataConnector)"]
        W["Rama WAP (Write-Audit-Publish)"]
        Q["Rama Cuarentena (quarantine_*)"]
        M["Rama main (Producción)"]
        FED["Conector Federado Virtual"]
    end

    S1 --> G1
    S2 --> G1
    G1 --> G2
    G2 -- "Sí" --> W -- "Audit OK (fast_forward)" --> M
    G2 -- "No (Schema Drift / Nulos)" --> Q
    S3 -. "Sin copia física" .-> FED
```

---

## 2. Los Seis Modelos de Ingesta en SDL

### Modelo 1 · Batch y Micro-Batch con WAP Nativo (`batch-wap`)
- **Cuándo usarlo:** Cargas programadas (cada 5 min – 24 h) desde ERPs, ficheros Parquet/CSV o volcados incrementales.
- **Mecánica:**
  1. El *job* crea una rama temporal (`RETAIN 2 DAYS`).
  2. Escribe los datos usando `copy-on-write` (lectura óptima para BI y consultas analíticas).
  3. Ejecuta el *Audit Gate* (unicidad de `primaryKey`, tasa de nulos, volumen mínimo).
  4. Promociona a `main` con `fast_forward` (o `cherrypick_snapshot` si hubo escrituras concurrentes).
- **Ventaja frente a Medallion:** Elimina la tabla física *staging/bronze* sin arriesgar la estabilidad de producción.

### Modelo 2 · Streaming y CDC de Alta Frecuencia (`streaming-cdc`)
- **Cuándo usarlo:** Replicación continua de bases transaccionales (Debezium, Kafka Connect, Flink → Iceberg) con latencia objetivo de segundos o pocos minutos.
- **Configuración clave en Iceberg** (ver [`sql/03-streaming-cdc-and-bi-views.sql`](../sql/03-streaming-cdc-and-bi-views.sql)):
  - Usar **`merge-on-read`** (`write.delete.mode = 'merge-on-read'`, `write.update.mode = 'merge-on-read'`) para evitar reescribir ficheros Parquet completos en cada evento de cambio.
  - Configurar `commit.retry.num-retries = 8` para absorber contención optimista.
  - **Compromiso (*trade-off*) obligatorio:** `merge-on-read` acelera la escritura pero genera *delete files* y *small files*; exige que el *Control Plane* ejecute `rewrite_data_files` con mayor frecuencia para mantener la latencia de lectura en `p95 <= 2s`.
- **Watermarking y eventos tardíos:** Exige declarar una `WatermarkPolicy` en [`contracts/ingestion-pipeline.ts`](../contracts/ingestion-pipeline.ts) separando estrictamente el tiempo de negocio (`eventTimeColumn`) del tiempo de procesamiento (ver Sección 4).
- **Diferencia entre CDC histórico y "última foto":** Si el origen pasa de enviar historial CDC completo a enviar solo la última foto por clave, el conector/ingesta debe detectar el cambio en el contrato (`cdc_op` ausente) antes de romper las vistas lógicas.

### Modelo 3 · *Backfill* Histórico Gobernado (`backfill-wap`)
- **Cuándo usarlo:** Reprocesamiento de ventanas históricas (semanas, meses o años), corrección retroactiva de lógica de origen o carga inicial masiva de una nueva entidad sobre un sustrato ya en producción.
- **Mecánica:** Opera bajo una `BackfillPolicy` en rama dedicada (`backfill_<jobId>`), troceando por particiones (`partitionChunkSize`), compactando dentro de la rama antes de publicar y limitando la concurrencia para no degradar el SLO de lectura de `main` (ver protocolo completo en Sección 5).

### Modelo 4 · Ingesta por Federación / Conector Virtual (`federated-virtual`)
- **Cuándo usarlo:** Sistemas legados difíciles de replicar, APIs SaaS externas o fuentes de volumen moderado donde copiar el dato no aporta valor.
- **Mecánica:** No se ingiere físicamente en Iceberg; se implementa un adaptador `DataConnector` que traduce `ObjectQuery` directamente contra la fuente origen, respetando la misma ontología ($\mathcal{O}$), listas blancas y enmascaramiento PII.
- **Límite:** No dispone de *Snapshot Pinning* nativo salvo que la fuente soporte consultas temporales (*as-of*).

### Modelo 5 · *Raw Archive* + Sustrato Único (`raw-archive`)
- **Cuándo usarlo:** Entornos regulados (finanzas, sanidad, logística auditable) que exigen conservar el *payload* crudo original durante años para *replay* forense, más allá de la ventana de expiración de *snapshots* de Iceberg (30 días).
- **Mecánica:** La ingesta bifurca en paralelo:
  1. Escribe el *payload* bruto comprimido en almacenamiento de objetos frío (*Cold Object Storage* con reglas de ciclo de vida a bajo coste).
  2. Ingiere el dato tipado en la tabla única Iceberg.
- **Por qué NO es Medallion:** El archivo frío no se consulta en analítica diaria ni requiere pipelines *Silver/Gold*; actúa exclusivamente como respaldo de *disaster recovery* y reprocesamiento excepcional.

### Modelo 6 · Enriquecimiento Agéntico Controlado
- **Cuándo usarlo:** Procesos donde un agente de IA clasifica, etiqueta o propone correcciones sobre entidades existentes.
- **Mecánica:** El agente nunca escribe en `main`; opera estrictamente sobre una rama WAP efímera (`RETAIN 2 DAYS`), sometida a validación determinista y revisión antes del `fast_forward`.

---

## 3. Puertas de Contrato y Manejo de *Schema Drift*

Toda ingesta pasa por un `SchemaContractGate` ([`contracts/ingestion-pipeline.ts`](../contracts/ingestion-pipeline.ts)):

| Situación detectada | Acción (`DriftAction`) | Efecto operativo |
|---|---|---|
| Columna nueva opcional o ensanchamiento compatible | `allow-full-compat` | Iceberg asigna nuevo `field-id`; `main` sigue operando sin caída. |
| Columna obligatoria ausente, tipo incompatible o nulos $>$ umbral | `quarantine-branch` | Se desvía el lote a `quarantine_<timestamp>` (`RETAIN 7 DAYS`) y se alerta al propietario sin parar otras particiones. |
| Corrupción crítica de clave primaria o caída masiva de volumen | `fail-closed` | Se aborta la promoción WAP y la entidad pasa a `status: "degraded"` si supera el SLA de frescura. |

---

## 4. Gestión de *Late-Arriving Data* y *Watermarking* en Streaming CDC

En arquitecturas de eventos reales (dispositivos IoT sin cobertura temporal, colas Kafka particionadas o réplicas CDC con retraso), los eventos no llegan ordenados por tiempo de ocurrencia. En SDL esto se gobierna mediante `WatermarkPolicy` ([`contracts/ingestion-pipeline.ts`](../contracts/ingestion-pipeline.ts)):

1. **Separación entre `eventTimeColumn` y `sequenceColumn`:**
   - El particionamiento oculto de Iceberg (ej. `days(dispatched_at)`) se basa en `eventTimeColumn` (tiempo de negocio), nunca en la hora de llegada del *broker*.
   - Para evitar que una actualización tardía sobrescriba un estado más reciente de la misma clave primaria, el *upsert* evalúa siempre el desempate monotónico `sequenceColumn` (ej. `cdc_seq` o LSN del log transaccional).
2. **Ventana de *Watermark* (`watermarkDelayMinutes`):**
   - El motor de streaming mantiene un *watermark* $W(t) = \max(\text{event\_time}) - \Delta_{\text{delay}}$.
   - El cálculo del SLA de frescura distingue el avance del *watermark* frente a eventos antiguos aislados, evitando falsos positivos de degradación cuando entra un registro histórico rezagado.
3. **Política ante Eventos Fuera de Horizonte (`onLateArrival`):**
   - **`merge-on-read-upsert`** *(dentro de `closedPartitionHorizonHours`)*: aplica *equality/positional delete* puntual sobre la partición histórica afectada y marca únicamente esa partición como candidata a compactación selectiva (`rewrite_data_files WHERE partition IN (...)`), evitando el efecto *partition fan-out* sobre toda la tabla.
   - **`quarantine-branch`** *(fuera de `closedPartitionHorizonHours`, ej. periodo contable ya cerrado)*: desvía la mutación a `quarantine_late_<timestamp>` para no alterar resultados agregados ya reportados sin aprobación explícita del *Domain Owner*. Los cierres auditados mediante `CREATE TAG` permanecen **100 % inmutables** aunque `main` reciba correcciones posteriores.
   - **`route-to-dlq`**: persiste el evento tardío en `dlqUri` y contabiliza `lateRowsHandled` en la auditoría sin mutar el sustrato.
4. **Impacto sobre Vistas Semánticas Materializadas (`semanticViews`):**
   - Cuando un evento tardío aceptado cae en la partición $p_{d}$ (ej. hace 3 días), el *Control Plane* invalida y recalcula de forma incremental **únicamente el grano temporal afectado** ($p_{d}$) de las `semanticViews` con `materialized: true`, en lugar de refrescar la vista completa.

---

## 5. Protocolo de *Backfill* Controlado (`backfill-wap`) sin Saturar el Sustrato

Al compartir un único sustrato físico entre ingesta y consumo interactivo, lanzar un reprocesamiento histórico masivo sin control saturaría el I/O de almacenamiento, multiplicaría los *small files* y provocaría fallos de concurrencia optimista contra el streaming en vivo. El modo `backfill-wap` (`BackfillPolicy`) impone seis salvaguardas operativas:

```mermaid
sequenceDiagram
    autonumber
    participant CP as Control Plane (Backfill Runner)
    participant ICE as Apache Iceberg (Catálogo SDL)
    participant CDC as Streaming CDC (main en vivo)
    participant QGOV as Consumidores (Governed Query Path)

    CP->>ICE: CREATE TAG pre_backfill_<jobId> (punto de rollback O(1))
    CP->>ICE: CREATE BRANCH backfill_<jobId> RETAIN 2 DAYS
    loop Por cada lote de particiones (partitionChunkSize, maxConcurrentChunks)
        CP->>ICE: Escritura troceada y limitada (maxBytesPerSecond) en backfill_<jobId>
        Note over CDC,QGOV: CDC sigue comiteando en particiones calientes; lecturas mantienen p95 <= 2s
    end
    CP->>ICE: CALL rewrite_data_files(..., branch => 'backfill_<jobId>')
    CP->>ICE: Audit Gate (PK única, nulos, conteo esperado en rango histórico)
    CP->>ICE: Promoción atómica (cherrypick_snapshot / fast_forward sobre particiones disjuntas)
```

1. **Etiquetado previo de seguridad (`preBackfillTag`):** Antes de iniciar, se fija un `TAG` sobre `main` para garantizar reversión instantánea en metadatos ante cualquier anomalía posterior.
2. **Aislamiento de cómputo e I/O (*Workload Isolation*):** El *job* `backfill-wap` se ejecuta en un *pool* de cómputo de baja prioridad separado del *serving pool* y aplica *throttling* (`maxBytesPerSecond`) y tope de concurrencia (`maxConcurrentChunks`, típicamente `1` o `2`).
3. **Troceo alineado con particiones (`partitionChunkSize`):** El rango `[rangeStartUtc, rangeEndUtc)` se divide en ventanas alineadas con el particionamiento oculto de Iceberg (ej. bloques de 7 o 30 días), evitando transacciones monolíticas en memoria.
4. **Compactación previa a la publicación (`compactBeforePublish: true`):** `CALL sdl.system.rewrite_data_files` (con ordenación Z-Order) y `rewrite_manifests` se ejecutan **dentro de la rama `backfill_<jobId>` antes de promocionar**. Así, los consumidores de `main` nunca sufren degradación por ficheros pequeños recién volcados.
5. **Resolución de concurrencia frente a `main` en vivo (`promotionStrategy`):**
   - Si no hubo escrituras concurrentes en `main`: promoción directa por `fast_forward`.
   - Si el pipeline `streaming-cdc` avanzó `main` en las particiones recientes mientras el *backfill* reescribía particiones históricas disjuntas: promoción mediante `cherrypick_snapshot` o reemplazo atómico acotado por predicado de partición, sin detener la ingesta en tiempo real.

---

## 6. Matriz de Decisión del Modelo de Ingesta

| Requisito dominante | Modelo recomendado | Estrategia de escritura | Frecuencia de compactación |
|---|---|---|---|
| Analítica estándar, ERP, ficheros | **Batch / Micro-Batch WAP (`batch-wap`)** | `copy-on-write` | Diaria |
| Baja latencia ($<1\text{ min}$), muchos `UPDATE/DELETE` y eventos tardíos | **Streaming / CDC (`streaming-cdc`)** | `merge-on-read` + `WatermarkPolicy` | Cada 15–60 min (+ particiones tardías tocadas) |
| Reprocesamiento histórico masivo sin afectar SLO de lectura | **Backfill Gobernado (`backfill-wap`)** | `copy-on-write` troceado por partición | Obligatoria **antes** de publicar en `main` |
| Fuente externa / legado sin replicación viable | **Federado Virtual (`federated-virtual`)** | Solo lectura en origen | N/A |
| Auditoría legal $>90\text{ días}$ / *replay* forense | **Raw Archive (`raw-archive`) + Batch/CDC** | `copy-on-write` o `merge-on-read` | Según flujo principal |

---

## Siguiente paso
Continúa con el [Manual de Integración con BI Tradicional y Visualización](07-integracion-bi-y-visualizacion.md) para ver cómo conectar Power BI, Tableau, Looker o Superset sobre esta capa única sin perder gobierno.
