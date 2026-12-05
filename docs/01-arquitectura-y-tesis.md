# 01 · Arquitectura y Tesis: Superando el Modelo Medallion

**Autor:** David Sanz  
**Documento:** Manual de Arquitectura y Tesis · Serie *Single Data Layer (SDL)*

---

## 1. Planteamiento de la Tesis

La arquitectura **Medallion** en tres capas (*Bronze → Silver → Gold*) se consolidó como patrón estándar para evitar que los *Data Lakes* degeneraran en *Data Swamps*. Sin embargo, su implementación literal como **tres copias físicas secuenciales** está hoy seriamente cuestionada por dos fuerzas convergentes:

1. **Asimetría de madurez entre fuentes empresariales:** Los sistemas operacionales (ERP, comercio electrónico, almacén, logística, CRM) rara vez evolucionan al mismo ritmo.
2. **Irrupción de la IA Agéntica:** Los agentes autónomos operan 24/7, emiten ráfagas de consultas exploratorias, razonan en múltiples pasos y exigen semántica explícita, trazabilidad por versión y aislamiento de escrituras.

**Tesis:** *El almacenamiento físico en múltiples capas debe ser sustituido por una **Single Data Layer (SDL)**: un único sustrato físico abierto y versionable, gobernado desde el exterior por una Ontología Neutral de Plataforma, un Camino de Consulta Gobernado sin SQL libre y un Plano de Control Agéntico vía MCP.*

---

## 2. Crítica Estructural al Modelo Medallion Tradicional

### 2.1. Evolución histórica y origen del problema
La ingeniería analítica transitó desde los *Data Warehouses* monolíticos (Inmon, 1992; Kimball & Ross, 2013) hacia arquitecturas de dos niveles (*Data Lake + Warehouse*) y finalmente al **Lakehouse** (Armbrust et al., CIDR 2021), que unificó transacciones ACID y formatos abiertos (Parquet). Medallion emergió sobre el Lakehouse como convención de refinamiento físico.

### 2.2. Cuatro fallos estructurales en producción
1. **La falacia de la madurez uniforme y las "capas paralelas":** Cuando una fuente alcanza *Gold* en semanas pero otra queda bloqueada en *Bronze/Staging*, negocio no espera meses. Los equipos crean vistas artesanales leyendo directo de *Bronze*, rompiendo el gobierno que Medallion prometía.
2. **Multiplicación física, latencia y coste de reprocesamiento:** Copiar el mismo dato tres veces multiplica I/O, almacenamiento y *data lag*. Un error en *Bronze/Silver* obliga a reprocesar en cascada todas las capas dependientes.
3. **Acoplamiento semántico y rigidez organizativa:** Como advirtió Zhamak Dehghani (*Data Mesh*, 2019/2022), enterrar reglas de negocio en SQL propietario de *Gold* crea cuellos de botella y *vendor lock-in*.
4. **Incompatibilidad nativa con la IA Agéntica:** Como señala Jonathan Saring (*Agentic AI Lakehouse: A Guide*, ITNEXT), conectar agentes autónomos a esquemas Medallion provoca:
   - Alucinación de *joins* y métricas al consultar esquemas físicos.
   - Ausencia de *Snapshot Pinning* para auditar decisiones pasadas.
   - Riesgo catastrófico si un agente escribe (`UPDATE`/`MERGE`) sobre *Silver* o *Gold*.
   - Exposición PII y explosión de costes ante ráfagas 24/7.

---

## 3. Definición Formal y Arquitectura de Referencia de la SDL

Una **Single Data Layer** se define formalmente como la tupla de cuatro planos desacoplados:

$$\text{SDL} = \langle \mathcal{S}_{\text{físico}}, \; \mathcal{O}, \; \mathcal{Q}_{\text{gov}}, \; \mathcal{C}_{\text{agéntico}} \rangle$$

- **$\mathcal{S}_{\text{físico}}$:** Sustrato físico único sobre tablas abiertas (**Apache Iceberg v2/v3**) y catálogo abierto (REST / Polaris).
- **$\mathcal{O}$:** Ontología Neutral $\mathcal{O} = (E, R, B, S, G, V)$ versionada como código fuera del motor.
- **$\mathcal{Q}_{\text{gov}}$:** Camino de Consulta Gobernado (`DataConnector` / `ObjectQuery`) con listas blancas, RLS/CLS, enmascaramiento PII y cuotas.
- **$\mathcal{C}_{\text{agéntico}}$:** Plano de Control vía **MCP**, *Snapshot Pinning*, patrón **WAP** sobre ramas, trazas OpenTelemetry GenAI y mantenimiento autónomo.

```mermaid
flowchart TB
    subgraph Consumers["Consumidores"]
        H["Aplicaciones / BI / Analistas"]
        A["Agentes de IA Autónomos"]
    end

    subgraph Control["Plano de Control y Camino de Consulta Gobernado (Q_gov + C_agéntico)"]
        MCP["Servidor MCP (JSON-RPC 2.0)"]
        GOV["Governed Query Path: RBAC · RLS/CLS · PII Masking · FinOps"]
        ONT["Ontología Neutral (O): E, R, B, S, G, V"]
        OBS["Trazas OpenTelemetry GenAI · Frescura"]
        MAINT["Mantenimiento Autónomo: Compaction · Expiration"]
    end

    subgraph Access["Plano de Conectores"]
        CONN["DataConnector (ObjectQuery declarativa, sin SQL libre)"]
    end

    subgraph Substrate["Sustrato Físico Único (S_físico)"]
        CAT["Catálogo Abierto (REST / Polaris)"]
        ICE["Apache Iceberg: Datos Únicos · Snapshots · Branches WAP · Tags"]
    end

    H --> GOV
    A --> MCP --> GOV
    GOV <--> ONT
    GOV --> OBS
    GOV --> CONN
    CONN --> CAT --> ICE
    MAINT --> ICE
```

---

## 4. Comparativa Arquitectónica y Elección del Sustrato

### 4.1. Medallion vs. Data Mesh puro vs. Single Data Layer

| Criterio | Medallion (3 capas físicas) | Data Mesh puro (sin semántica común) | **Single Data Layer (SDL)** |
|---|---|---|---|
| **Copias físicas del dato** | 3 o más (*Bronze, Silver, Gold*) | Variable por dominio | **1 sustrato abierto único** |
| **Ubicación de la semántica** | SQL propietario en *Gold* | Fragmentada por dominio | **Ontología Neutral** (*Ontology-as-Code*) |
| **Fuentes asimétricas** | Bloqueadas hasta *Gold* | Complejas entre dominios | **Explotación inmediata** vía *bindings* |
| **Aislamiento de escrituras** | Tablas *staging* físicas | Dependiente de dominio | **Nativo en metadatos** (*Branches* / WAP) |
| **Interfaz para Agentes IA** | SQL libre / texto-a-SQL frágil | APIs heterogéneas | **MCP + Contrato Declarativo** |
| **Reproducibilidad temporal** | Costosa | No estandarizada | **Nativa** (*Snapshot Pinning* + *Tags*) |

### 4.2. Comparativa de Sustratos Abiertos: Iceberg vs. Delta Lake vs. Hudi

| Capacidad requerida por SDL | Apache Iceberg (v2/v3) | Delta Lake (3.x/4.x + UniForm) | Apache Hudi |
|---|---|---|---|
| **Branching / Tagging + WAP nativo** | **Nativo en especificación** (`write.wap.enabled`, `fast_forward`) | Parcial (clones *shallow* / vistas) | Basado en *Timeline* y *savepoints* |
| **Hidden Partitioning y evolución** | **Nativo** (evolución por `field-id` sin reescritura) | *Liquid Clustering* (modelo distinto) | Particionado explícito tradicional |
| **Ecosistema de Catálogo Abierto** | **Muy alto** (REST Catalog, Polaris, Nessie, Unity OSS) | Centrado en Unity Catalog / Spark | HMS / Glue / catálogo propio |
| **Idoneidad para SDL** | **Óptima como sustrato multipropósito y agéntico** | Ecosistemas fuertemente ligados a Spark/Databricks | Ingestas CDC de altísima frecuencia |

---

## 5. Límites de la SDL, Contraargumentos y Matriz de Decisión

Una tesis rigurosa debe explicitar dónde la SDL tiene desventajas reales frente a Medallion y cómo se mitigan:

1. **Forense crudo a largo plazo (*Bronze* inmutable):** Si la SDL expira *snapshots* a los 30 días, un error silencioso descubierto al día 45 no puede reprocesarse desde la tabla.  
   *Mitigación:* Archivo frío de *payloads* crudos (*raw archive* en almacenamiento de objetos con ciclo de vida de bajo coste) o `CREATE TAG` regulatorio.
2. **Aislamiento físico de PII (GDPR):** Coexistir PII y datos analíticos en una tabla exige confiar en el plano de acceso.  
   *Mitigación:* IAM estricto en almacenamiento de objetos (solo el motor accede), bóveda de PII tokenizada o *crypto-shredding* para el derecho al olvido.
3. **"Medallion encubierto" (cubos y cachés):** Materializar cubos pesados o cachear resultados reintroduce copias derivadas.  
   *Distinción clave:* Las proyecciones derivadas son **efímeras y regenerables** desde el sustrato único bajo contrato `ObjectQuery`, nunca capas de negocio obligatorias.
4. **Contención en escrituras concurrentes (`fast_forward`):** Múltiples ramas paralelas provocan fallos de *fast-forward* cuando `main` avanza.  
   *Mitigación:* Serialización mediante coordinador o `cherrypick_snapshot` controlado.

### Matriz de decisión

| Escenario de la organización | Arquitectura recomendada |
|---|---|
| Fuentes heterogéneas, necesidad de portabilidad, consumo por BI + Agentes IA | **SDL Pura** |
| Altísima ingesta *streaming* semiestructurada o cumplimiento GDPR con segregación física estricta | **Híbrida** (*Landing/Raw Archive* inmutable + SDL) |
| Ecosistema homogéneo batch, sin agentes autónomos y con pipelines Medallion ya amortizados | **Medallion Tradicional** |

---

## Siguiente paso
Continúa con el [Manual de Diseño](02-manual-de-diseno.md) para ver la especificación formal de la Ontología Neutral, los contratos TypeScript, MCP JSON-RPC 2.0 y las trazas OpenTelemetry GenAI.
