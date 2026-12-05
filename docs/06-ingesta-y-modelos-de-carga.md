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

## 2. Los Cinco Modelos de Ingesta en SDL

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
- **Diferencia entre CDC histórico y "última foto":** Si el origen pasa de enviar historial CDC completo a enviar solo la última foto por clave, el conector/ingesta debe detectar el cambio en el contrato (`cdc_op` ausente) antes de romper las vistas lógicas.

### Modelo 3 · Ingesta por Federación / Conector Virtual (`federated-virtual`)
- **Cuándo usarlo:** Sistemas legados difíciles de replicar, APIs SaaS externas o fuentes de volumen moderado donde copiar el dato no aporta valor.
- **Mecánica:** No se ingiere físicamente en Iceberg; se implementa un adaptador `DataConnector` que traduce `ObjectQuery` directamente contra la fuente origen, respetando la misma ontología ($\mathcal{O}$), listas blancas y enmascaramiento PII.
- **Límite:** No dispone de *Snapshot Pinning* nativo salvo que la fuente soporte consultas temporales (*as-of*).

### Modelo 4 · *Raw Archive* + Sustrato Único (`raw-archive`)
- **Cuándo usarlo:** Entornos regulados (finanzas, sanidad, logística auditable) que exigen conservar el *payload* crudo original durante años para *replay* forense, más allá de la ventana de expiración de *snapshots* de Iceberg (30 días).
- **Mecánica:** La ingesta bifurca en paralelo:
  1. Escribe el *payload* bruto comprimido en almacenamiento de objetos frío (*Cold Object Storage* con reglas de ciclo de vida a bajo coste).
  2. Ingiere el dato tipado en la tabla única Iceberg.
- **Por qué NO es Medallion:** El archivo frío no se consulta en analítica diaria ni requiere pipelines *Silver/Gold*; actúa exclusivamente como respaldo de *disaster recovery* y reprocesamiento excepcional.

### Modelo 5 · Enriquecimiento Agéntico Controlado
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

## 4. Matriz de Decisión del Modelo de Ingesta

| Requisito dominante | Modelo recomendado | Estrategia de escritura | Frecuencia de compactación |
|---|---|---|---|
| Analítica estándar, ERP, ficheros | **Batch / Micro-Batch WAP** | `copy-on-write` | Diaria |
| Baja latencia ($<1\text{ min}$), muchos `UPDATE/DELETE` | **Streaming / CDC** | `merge-on-read` | Cada 15–60 min |
| Fuente externa / legado sin replicación viable | **Federado Virtual (`DataConnector`)** | Solo lectura en origen | N/A |
| Auditoría legal $>90\text{ días}$ / *replay* forense | **Raw Archive + Batch/CDC** | `copy-on-write` o `merge-on-read` | Según flujo principal |

---

## Siguiente paso
Continúa con el [Manual de Integración con BI Tradicional y Visualización](07-integracion-bi-y-visualizacion.md) para ver cómo conectar Power BI, Tableau, Looker o Superset sobre esta capa única sin perder gobierno.
