# Single Data Layer (SDL): Arquitectura, Diseño, Implementación, Verificación y Operación frente al Modelo Medallion

**Autor:** David Sanz  
**Versión:** 2.1 (Edición Revisada y Ampliada — Manual Técnico y Tesis Arquitectónica)  
**Fecha:** Diciembre de 2026

---

## Resumen Ejecutivo y Planteamiento de la Tesis

Durante la última década, la arquitectura **Medallion** en tres capas (*Bronze → Silver → Gold*) se ha consolidado como el estándar de facto para estructurar plataformas analíticas y *Data Lakehouses*. Sin embargo, su premisa central —duplicar y transformar físicamente los datos a través de tres estadios secuenciales antes de habilitar el consumo— está hoy seriamente cuestionada por dos fuerzas convergentes:

1. **La asimetría estructural de los sistemas empresariales**, donde fuentes heterogéneas rara vez maduran al mismo ritmo, generando cuellos de botella, costes redundantes y "capas paralelas" no gobernadas.
2. **La irrupción de la IA agéntica**, donde agentes autónomos operan 24/7 a velocidad de máquina, exigiendo semántica explícita, aislamiento de escrituras, trazabilidad por versión y control estricto de costes y privacidad (PII).

Este documento defiende la tesis de que **el almacenamiento físico en múltiples capas debe ser sustituido por una *Single Data Layer* (SDL)**: un **único sustrato físico abierto y versionable** (basado en tablas abiertas con *snapshots* inmutables, como Apache Iceberg) gobernado desde el exterior por una **Ontología Neutral de Plataforma (*Ontology-as-Code*)**, un **Camino de Consulta Gobernado (*Governed Query Path*)** sin SQL libre y un **Plano de Control Agéntico** expuesto mediante el *Model Context Protocol* (MCP).

Al mismo tiempo, este manual adopta una postura de ingeniería honesta: expone explícitamente los **límites de la SDL**, responde a los contraargumentos del modelo Medallion clásico y define una matriz de decisión clara sobre cuándo aplicar SDL pura, cuándo optar por un enfoque híbrido y cuándo Medallion sigue siendo superior.

---

## Índice

1. [Capítulo 1 · Crítica Estructural al Modelo Medallion y Límites de la SDL](#capítulo-1--crítica-estructural-al-modelo-medallion-y-límites-de-la-sdl)
2. [Capítulo 2 · Definición Formal y Arquitectura de la *Single Data Layer* (SDL)](#capítulo-2--definición-formal-y-arquitectura-de-la-single-data-layer-sdl)
3. [Capítulo 3 · Manual de Diseño: Especificación de Cada Elemento](#capítulo-3--manual-de-diseño-especificación-de-cada-elemento)
4. [Capítulo 4 · Manual de Implementación Paso a Paso](#capítulo-4--manual-de-implementación-paso-a-paso)
5. [Capítulo 5 · Manual de Verificación, Pruebas y Evaluación Cuantitativa](#capítulo-5--manual-de-verificación-pruebas-y-evaluación-cuantitativa)
6. [Capítulo 6 · Manual de Operación Continua (SRE de Datos, FinOps y DR)](#capítulo-6--manual-de-operación-continua-sre-de-datos-finops-y-dr)
7. [Capítulo 7 · Conclusiones y Hoja de Ruta de Adopción](#capítulo-7--conclusiones-y-hoja-de-ruta-de-adopción)
8. [Referencias Bibliográficas](#referencias-bibliográficas)

---

## Capítulo 1 · Crítica Estructural al Modelo Medallion y Límites de la SDL

### 1.1. Contexto histórico: de Inmon/Kimball al Lakehouse y Medallion
La ingeniería de datos moderna evolucionó desde los *Data Warehouses* monolíticos (Inmon, 1992; Kimball & Ross, 2013) hacia arquitecturas de dos niveles (*Data Lake + Data Warehouse*) que introducían complejidad accidental, desfase de datos y bloqueo de proveedor (*vendor lock-in*). El trabajo fundacional de Armbrust et al. (CIDR 2021) demostró que un **Lakehouse** —transacciones ACID y rendimiento SQL directamente sobre formatos abiertos como Parquet— podía unificar las cargas de BI y *Machine Learning*.

Sobre ese sustrato Lakehouse se popularizó el patrón **Medallion** (*Bronze*: dato crudo; *Silver*: dato limpio y conformado; *Gold*: dato agregado para negocio). Aunque útil como taxonomía pedagógica para evitar los *Data Swamps*, su aplicación literal como **tres copias físicas obligatorias** presenta hoy deficiencias críticas.

### 1.2. Cuatro fallos estructurales del modelo Medallion

1. **La falacia de la madurez uniforme y las "capas paralelas":**  
   Medallion presupone que todas las fuentes corporativas avanzan de *Bronze* a *Gold* en un flujo ordenado. En la realidad empresarial, un sistema de comercio electrónico puede alcanzar *Gold* en semanas, mientras un ERP heredado permanece en *Bronze* y un sistema de almacén o transporte opera en esquemas legados sin modelar. Cuando negocio exige una vista transversal, los equipos no esperan meses a completar *Silver/Gold*: construyen vistas artesanales directamente sobre *Bronze*, institucionalizando una capa paralela fuera de gobierno.

2. **Multiplicación física, latencia acumulada y coste de reprocesamiento:**  
   Cada salto físico (*Bronze → Silver → Gold*) implica lectura, serialización, escritura, orquestación y almacenamiento adicional. Un error de esquema o de regla de negocio detectado en *Bronze* o *Silver* obliga a reprocesar en cascada todas las capas dependientes, disparando el coste de cómputo y la latencia (*data lag*).

3. **Acoplamiento semántico y rigidez organizativa:**  
   Como señaló Zhamak Dehghani (2019, 2022) al proponer *Data Mesh*, los modelos centralizados en capas monolíticas generan cuellos de botella organizativos. Al enterrar la lógica de negocio ("qué es un cliente activo" o "qué es una entrega a tiempo") en procedimientos SQL de la capa *Gold* de un único proveedor, la organización queda atrapada en ese motor y en esa estructura física.

4. **Incompatibilidad nativa con la IA Agéntica:**  
   Jonathan Saring (*Agentic AI Lakehouse: A Guide*, ITNEXT, 2025) advierte que los agentes autónomos de IA rompen las suposiciones de las plataformas diseñadas para analistas humanos. Los agentes operan 24/7, emiten ráfagas de consultas exploratorias, razonan en múltiples pasos y pueden ejecutar mutaciones a velocidad de máquina. Medallion falla ante agentes por cuatro carencias:
   - **Ausencia de semántica explícita verificable:** Conectar un LLM a esquemas físicos (incluso en *Gold*) provoca alucinaciones de *joins*, interpretación errónea de códigos internos y consultas destructivas o costosas.
   - **Falta de *Snapshot Pinning*:** Medallion no garantiza de forma nativa que una respuesta generada por un agente hace semanas pueda reproducirse exactamente contra el mismo estado inmutable de los datos.
   - **Ausencia de aislamiento en escritura (*Branching*):** Permitir que un agente ejecute `INSERT`, `UPDATE` o `MERGE` sobre *Silver* o *Gold* expone a los consumidores de producción a corrupción inmediata.
   - **Gobierno reactivo en lugar de computacional:** Sin una frontera declarativa entre el agente y el motor, las políticas PII y los límites de coste llegan tarde.

### 1.3. Comparativa arquitectónica

| Criterio | Medallion (3 capas físicas) | Data Mesh puro (sin capa semántica común) | **Single Data Layer (SDL)** |
|---|---|---|---|
| **Copias físicas del dato** | 3 o más (*Bronze, Silver, Gold*) | Variable por dominio | **1 sustrato abierto único** (salvo cachés/materializaciones selectivas) |
| **Ubicación de la semántica** | Acoplada al SQL de *Gold* | Fragmentada por dominio | **Ontología Neutral** desacoplada (*Ontology-as-Code*) |
| **Integración de fuentes asimétricas** | Lenta (bloqueada hasta *Gold*) | Compleja entre dominios | **Inmediata** mediante *bindings* y cobertura explícita |
| **Aislamiento de escrituras / calidad** | Tablas *staging* físicas | Dependiente de cada dominio | **Nativo en metadatos** (*Branches* / patrón WAP) |
| **Interfaz para Agentes IA** | SQL libre / texto-a-SQL frágil | APIs heterogéneas | **MCP + Contrato Declarativo** (`ObjectQuery`) |
| **Reproducibilidad temporal** | Costosa (copias o logs externos) | No estandarizada | **Nativa** (*Snapshot Pinning* + *Tags* Iceberg) |

### 1.4. Límites de la SDL, Contraargumentos y Cuándo SÍ usar Medallion

Una tesis arquitectónica rigurosa debe someterse a crítica adversarial. La SDL **no es una bala de plata** y presenta compromisos reales que deben mitigarse explícitamente en diseño y operación.

#### 1.4.1. Escenarios donde Medallion (3 capas) sigue siendo objetivamente superior
1. **Forense y *replayability* de dato crudo a largo plazo:** Si la SDL expira *snapshots* cada 7–30 días, un error silencioso en la ingesta o en un *binding* descubierto a los 60 días destruye el *payload* original. *Bronze* inmutable conserva el dato bruto independiente de la retención analítica.
   - *Mitigación en SDL:* Mantener un archivo frío de *payloads* crudos (*raw archive* en almacenamiento de objetos con políticas de ciclo de vida a bajo coste) o *tags* de auditoría para fuentes regulatorias críticas, sin convertirlo en una capa analítica intermedia obligatoria.
2. **Aislamiento físico de PII y cumplimiento GDPR (*Derecho al Olvido*):** Si la PII coexiste en la tabla única (`cust_email`), cualquier lectura directa a los ficheros Parquet fuera del *Governed Query Path* compromete la privacidad, y el borrado de un individuo exige reescribir ficheros históricos (*row-level deletes* + compactación), rompiendo la inmutabilidad simple.
   - *Mitigación en SDL:* Bloquear mediante IAM/políticas de almacenamiento todo acceso directo a los ficheros físicos salvo a través del motor/conector gobernado; para cumplimiento estricto, emplear **bóveda PII separada** (clave subrogada en la tabla principal y tabla PII cifrada con *crypto-shredding* por sujeto) o Iceberg *row-level deletes* programados.
3. **Absorción de *schema drift* agresivo en fuentes semiestructuradas:** Fuentes externas volátiles o JSON sin esquema rompen un sustrato tipado con validación estricta.
   - *Mitigación en SDL:* Usar columnas tipadas flexibles (`VARIANT` / `STRING` JSON) para el *payload* semiestructurado o aislar la ingesta en una rama WAP de cuarentena hasta validar el contrato, evitando que un fallo de fuente aborte el consumo global.
4. **Aislamiento de carga BI masiva (*Workload Isolation*):** Miles de *dashboards* concurrentes sobre métricas agregadas pesadas compiten en I/O con las ingestas sobre la misma tabla física.
   - *Mitigación en SDL:* Asignar *pools* de cómputo separados leyendo los mismos metadatos Iceberg, combinados con cachés por `query_hash + snapshotId` y vistas semánticas materializadas selectivamente.

#### 1.4.2. La objeción del "Medallion encubierto"
Un crítico señalaría con razón que admitir *"cachés/materializaciones selectivas"* (Tabla 1.3), `bindings` hacia vistas lógicas y `semanticViews` materializadas equivale a reconstruir *Silver* y *Gold* bajo otro nombre. **La diferencia estructural en SDL no es la prohibición absoluta de cualquier caché o vista derivada, sino la eliminación del acoplamiento secuencial obligatorio:**
- En Medallion, ningún dato es consumible con gobierno hasta atravesar físicamente *Bronze → Silver → Gold*.
- En SDL, **la fuente de verdad es única** y la materialización es una **optimización de rendimiento opcional, declarativa y transparente** gobernada por la misma ontología, sin duplicar la lógica semántica ni bloquear la disponibilidad de fuentes asimétricas.

#### 1.4.3. Debilidades técnicas de Iceberg WAP, `ObjectQuery` y MCP (y sus mitigaciones)
- **Contención en `fast_forward` con múltiples escritores:** `CALL sdl.system.fast_forward` exige que `main` no haya avanzado desde que se creó la rama. Si dos agentes o un *pipeline* CDC escriben en paralelo, el segundo `fast_forward` fallará por divergencia.  
  *Mitigación:* Serializar las promociones mediante un **coordinador de *commits*** en el Plano de Control, o usar `cherry_pick_snapshot` / reintento con *rebase* sobre `main` en lugar de `fast_forward` paralelo sin control.
- **Cargas de *streaming* y baja latencia (`p95 <= 2 s`):** Los *commits* frecuentes en Iceberg generan explosión de manifiestos, *small files* y reintentos optimistas.  
  *Mitigación:* Micro-batching (ej. intervalos de 1–5 minutos), compactación continua y conectores de baja latencia (`memory` / caché caliente) para consultas operacionales. La SDL no sustituye a bases OLTP ni a motores *streaming* sub-100 ms.
- **Consultas multi-entidad en `ObjectQuery`:** Un contrato limitado a un único `objectType` obliga al agente a realizar N+1 llamadas MCP y cruzar datos en su ventana de contexto.  
  *Mitigación:* Incorporar la cláusula declarativa acotada `traverse` en `ObjectQuery` únicamente sobre `links` verificados en la ontología (con umbral mínimo de `measuredCoverage`), manteniendo prohibidos los `JOIN` SQL arbitrarios.
- **Fuentes no tabulares y transferencia masiva por MCP:** Documentos no estructurados, grafos o *embeddings* quedan fuera de Iceberg tabular, y JSON-RPC no escala para millones de filas.  
  *Mitigación:* Mantener topes estrictos (`limit <= 10.000`), devolver agregaciones vía `semanticViews`, y para datos no tabulares o descargas masivas entregar referencias/URLs firmadas o conectores dedicados.
- **Expiración de *snapshots* vs. reproducibilidad temporal:** Expirar *snapshots* a los 7–30 días invalida la reproducibilidad de auditorías antiguas.  
  *Mitigación:* Aplicar **Iceberg Tags** (`CREATE TAG audit_2026_q4`) sobre todo *snapshot* citado en decisiones críticas o regulatorias, excluyéndolos de `expire_snapshots`.
- **Fragilidad del arranque *Fail-Closed* global:** Si un error en un *binding* menor impide arrancar todo el servicio, un fallo local tumba toda la plataforma.  
  *Mitigación:* **Fail-Closed aislado por entidad**: en CI/CD el error bloquea el despliegue; en *runtime*, si falla una entidad o *binding*, el compilador la marca como `degraded` y rechaza sus consultas, manteniendo operativas las demás entidades.

#### 1.4.4. Matriz de Decisión: SDL Pura vs. Híbrido vs. Medallion

| Escenario organizativo / técnico | Arquitectura recomendada | Justificación |
|---|---|---|
| Plataforma analítica + agentes IA autónomos con fuentes heterogéneas | **SDL Pura** | Semántica desacoplada, WAP, *snapshot pinning* y MCP nativos reducen alucinaciones y costes de duplicación. |
| Alta exigencia regulatoria/forense + *streaming* sub-segundo + agentes IA | **SDL Híbrida** | *Raw archive* frío (o *Bronze* mínimo) para forense + sustrato único Iceberg con Ontología/MCP para consumo. |
| BI tradicional estable, sin agentes IA, con equipos fuertemente acoplados a SQL por capas | **Medallion (3 capas)** | Si no hay necesidad agéntica ni asimetría de fuentes, migrar a SDL añade complejidad sin retorno inmediato. |

---

## Capítulo 2 · Definición Formal y Arquitectura de la *Single Data Layer* (SDL)

### 2.1. Definición formal
Una **Single Data Layer (SDL)** es una arquitectura de datos definida por la tupla de cuatro planos desacoplados:

$$\text{SDL} = \langle \mathcal{S}_{\text{físico}}, \; \mathcal{O}, \; \mathcal{Q}_{\text{gov}}, \; \mathcal{C}_{\text{agéntico}} \rangle$$

1. **$\mathcal{S}_{\text{físico}}$ (Sustrato Físico Único):** Almacenamiento de objetos con formato de tabla abierta (Apache Iceberg v2 como línea base estable; v3 cuando se requieran *deletion vectors* y *row lineage*) y catálogo abierto (REST Catalog / Apache Polaris / Unity Catalog OSS) que provee transacciones ACID, *snapshots* inmutables, ramas (*branches*) y etiquetas (*tags*).
2. **$\mathcal{O}$ (Ontología Neutral):** Grafo formal $\mathcal{O} = (E, R, B, S, G, V)$ independiente de cualquier motor de ejecución, versionado como código (`ontology.json` validado contra [`schemas/ontology.schema.json`](../schemas/ontology.schema.json)), donde $E$ son entidades, $R$ relaciones empíricas, $B$ enlaces físicos, $S$ estándares externos, $G$ políticas de gobierno y $V$ vistas semánticas/cubos agregados derivados de $E$. En el artefacto JSON, $S$ y $G$ se expresan embebidos sobre entidades y propiedades para garantizar cohesión por dominio.
3. **$\mathcal{Q}_{\text{gov}}$ (Camino de Consulta Gobernado):** Plano compuesto por el motor de políticas (RBAC/ABAC, RLS/CLS, enmascaramiento PII, cuotas FinOps, caché) y la interfaz declarativa `DataConnector` / `ObjectQuery`, prohibiendo SQL arbitrario.
4. **$\mathcal{C}_{\text{agéntico}}$ (Plano de Control Agéntico):** Capa de orquestación que expone $\mathcal{O}$ y $\mathcal{Q}_{\text{gov}}$ vía MCP (JSON-RPC 2.0), fija *snapshots*, coordina mutaciones mediante ramas (patrón *Write-Audit-Publish*), registra trazas OpenTelemetry y ejecuta mantenimiento autónomo del sustrato.

### 2.2. Diagrama de arquitectura de referencia

```mermaid
flowchart TB
    subgraph Consumers["Consumidores (Lectura y Operación)"]
        H["Aplicaciones / BI / Analistas"]
        A["Agentes de IA Autónomos"]
    end

    subgraph Control["Plano de Control Agéntico (C_agéntico) y Ontología (O)"]
        MCP["Servidor MCP JSON-RPC 2.0 (Solo lectura / Ramas WAP)"]
        ONT["Ontología Neutral (Ontology-as-Code): E, R, B, S, G, V"]
        OBS["Observabilidad: Trazas OTel GenAI · FinOps · Frescura"]
        MAINT["Mantenimiento Autónomo: Compaction · Expiration · Tags"]
    end

    subgraph GovernedPath["Camino de Consulta Gobernado (Q_gov)"]
        GOV["Motor de Políticas: RBAC/ABAC · RLS/CLS · PII Masking · Pruning Gate · Cache"]
        CONN["DataConnector (Contrato Declarativo ObjectQuery sin SQL libre)"]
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

### 2.3. Comparativa de Sustratos: Apache Iceberg vs. Delta Lake vs. Apache Hudi

La elección de **Apache Iceberg** como sustrato de referencia de la SDL responde a requisitos específicos de $\mathcal{C}_{\text{agéntico}}$ y no a preferencia de proveedor:

| Capacidad requerida por SDL | Apache Iceberg (v2/v3) | Delta Lake (3.x/4.x + UniForm) | Apache Hudi |
|---|---|---|---|
| **Branching / Tagging + WAP nativo** | **Nativo en especificación** (`write.wap.enabled`, `CREATE BRANCH`, `fast_forward`, `Tags`) | Parcial (clones *shallow* / vistas; WAP vía patrones externos) | Basado en *Timeline* y *savepoints*, sin ramas ligeras estilo Git |
| **Hidden Partitioning y evolución** | **Nativo** (sin reescritura de datos ni exposición al consumidor) | *Liquid Clustering* (potente, modelo distinto de gestión física) | Particionado explícito tradicional |
| **Evolución de esquema por ID** | **Nativa** (`field-id` inmutable permite renombrar sin romper) | *Column mapping* soportado (requiere activación explícita) | Evolución basada en Avro |
| **Ecosistema de Catálogo Abierto** | **Muy alto** (REST Catalog, Polaris, Nessie, Unity OSS) | Centrado en Unity Catalog / Spark (UniForm mejora interoperabilidad) | HMS / Glue / catálogo propio |
| **Caso de uso óptimo** | **Sustrato SDL multipropósito y agéntico** | Ecosistemas fuertemente ligados a Spark/Databricks | Ingestas CDC de altísima frecuencia con índice por registro |

---

## Capítulo 3 · Manual de Diseño: Especificación de Cada Elemento

Para que la SDL sea implementable y verificable, cada componente debe definirse mediante contratos estrictos.

### 3.1. Diseño de la Ontología Neutral ($\mathcal{O}$)

La ontología reside fuera de la base de datos (en un repositorio Git como artefacto JSON/YAML validado por el esquema formal [`schemas/ontology.schema.json`](../schemas/ontology.schema.json)). Se compone de seis conjuntos:

- **$E$ (Entidades / `objectTypes`):** Conceptos estables del dominio (ej. `Order`, `Shipment`, `Customer`). Cada entidad declara `label`, `owner`, `status` (`healthy` | `degraded` | `deprecated`), `freshnessSlaMinutes`, `primaryKey`, opcionalmente `largeTable` y `rlsPolicy`, y propiedades tipadas (`string`, `integer`, `number`, `boolean`, `date`, `timestamp`).
- **$R$ (Relaciones / `links`):** Vínculos tipados entre entidades existentes (`source`, `target`, `cardinality`: `1:1`, `1:N`, `N:1`, `N:M`), acompañados obligatoriamente de **evidencia empírica** (`measuredCoverage`, `temporalWindow`, `joinKeys`). Si dos sistemas no comparten clave real, el vínculo **no se inventa**.
- **$B$ (Enlaces / `bindings`):** Mapeo por conector entre cada entidad y su origen físico, separando explícitamente `catalog`, `namespace` y `table`, además de `freshnessColumn`, `partitionColumns` y `columns`. Las propiedades sin dato alcanzable se declaran como `unbound`.
- **$S$ (Estándares / `standard`):** Asociación semántica verificada (`exact`, `approximate`, `related`) hacia vocabularios externos (`schema.org`, `GS1`, `ISO`, `FHIR`). Si una propiedad carece de estándar aplicable, la clave `standard` se omite.
- **$G$ (Gobierno):** Etiquetas por entidad y propiedad: `owner`, `sensitivity` (`public`, `internal`, `confidential`, `pii`), `maskingPolicy` (`none`, `hash`, `redact`, `partial`), `rlsPolicy` y `freshnessSlaMinutes`.
- **$V$ (Vistas Semánticas / `semanticViews`):** Cubos y métricas agregadas referenciadas a una `baseObjectType`, con `grain`, `owner` y fórmulas explícitas.

#### Ejemplo de especificación válida (`ontology.json`, conforme a `schemas/ontology.schema.json`)

```json
{
  "version": "1.0.0",
  "objectTypes": {
    "Order": {
      "label": "Pedido",
      "owner": "domain-commerce@enterprise.org",
      "status": "healthy",
      "freshnessSlaMinutes": 15,
      "largeTable": true,
      "primaryKey": "orderId",
      "rlsPolicy": { "tenantProperty": "tenantId", "required": true },
      "properties": {
        "orderId": {
          "type": "string",
          "sensitivity": "internal",
          "standard": { "system": "schema.org", "term": "orderNumber", "match": "exact" }
        },
        "tenantId": {
          "type": "string",
          "sensitivity": "internal"
        },
        "customerEmail": {
          "type": "string",
          "sensitivity": "pii",
          "maskingPolicy": "redact",
          "standard": { "system": "schema.org", "term": "email", "match": "exact" }
        },
        "totalAmount": {
          "type": "number",
          "sensitivity": "internal"
        },
        "updatedAt": {
          "type": "timestamp",
          "sensitivity": "internal"
        }
      }
    },
    "Shipment": {
      "label": "Envío",
      "owner": "domain-logistics@enterprise.org",
      "status": "healthy",
      "freshnessSlaMinutes": 30,
      "primaryKey": "shipmentId",
      "properties": {
        "shipmentId": { "type": "string", "sensitivity": "internal" },
        "orderId": { "type": "string", "sensitivity": "internal" },
        "carrierStatus": { "type": "string", "sensitivity": "internal" },
        "updatedAt": { "type": "timestamp", "sensitivity": "internal" }
      }
    }
  },
  "links": {
    "shipmentOfOrder": {
      "source": "Shipment",
      "target": "Order",
      "cardinality": "N:1",
      "joinKeys": { "source": "orderId", "target": "orderId" },
      "measuredCoverage": 0.994,
      "temporalWindow": "P30D",
      "note": "Medido sobre ventana móvil de 30 días."
    }
  },
  "bindings": {
    "iceberg-prod": {
      "Order": {
        "catalog": "sdl",
        "namespace": "sdl.commerce",
        "table": "orders",
        "freshnessColumn": "updated_at",
        "partitionColumns": ["updated_at"],
        "columns": {
          "orderId": "order_id",
          "tenantId": "tenant_id",
          "customerEmail": "cust_email",
          "totalAmount": "gross_total",
          "updatedAt": "updated_at"
        },
        "unbound": ["taxBreakdown"]
      },
      "Shipment": {
        "catalog": "sdl",
        "namespace": "sdl.logistics",
        "table": "shipments",
        "freshnessColumn": "updated_at",
        "partitionColumns": ["updated_at"],
        "columns": {
          "shipmentId": "shipment_id",
          "orderId": "order_id",
          "carrierStatus": "carrier_status",
          "updatedAt": "updated_at"
        }
      }
    }
  },
  "semanticViews": {
    "dailyOrderVolume": {
      "baseObjectType": "Order",
      "owner": "domain-commerce@enterprise.org",
      "grain": ["tenantId", "updatedAt"],
      "materialized": false,
      "metrics": {
        "orderCount": { "fn": "count", "expression": "orderId" },
        "grossRevenue": { "fn": "sum", "expression": "totalAmount" }
      }
    }
  }
}
```

### 3.2. Regla de oro de modelado: Entidades vs. Cubos Agregados (`semanticViews`)
No todo conjunto de datos debe ser un `objectType`. Los **cubos agregados** (ej. métricas horarias por región o resúmenes diarios) tienen un grano distinto al de las entidades operacionales. Modelar cada vista agregada como un objeto ontológico conduce al antipatrón *"un término por cada tabla"*, inflando la ontología y confundiendo a los agentes.
- **Entidades ($E$):** viven en `objectTypes` con clave primaria única verificada.
- **Métricas y Cubos ($V$):** se definen en `semanticViews` referenciadas a una `baseObjectType`, con su propietario, grano y fórmula explícita.

### 3.3. Diseño del Contrato Declarativo (`DataConnector` y `ObjectQuery`)
El contrato prohíbe el paso de cadenas SQL. Toda consulta adopta una estructura AST tipada con tipos auxiliares completos y filtros discriminados:

```typescript
export interface ExecutionContext {
  actorType: 'human' | 'agent';
  actorId: string;
  tenantId: string;
  moduleScope: string;
  userPermissions: string[];
  traceId: string;
}

export interface ConnectorHealth {
  status: 'healthy' | 'degraded' | 'unavailable';
  latencyMs: number;
  checkedAtUtc: string;
}

export interface ObjectSet {
  objectType: string;
  snapshotId: string;
  branch: string;
  rows: Array<Record<string, unknown>>;
  rowCount: number;
  truncated: boolean;
  maskedColumns: string[];
  costMetrics: {
    bytesScanned: number;
    computeMs: number;
    cacheHit: boolean;
  };
}

export interface ConnectorResult<T> {
  ok: boolean;
  data?: T;
  error?: { code: string; message: string };
}

export type QueryFilter =
  | { property: string; op: 'eq' | 'neq' | 'gt' | 'gte' | 'lt' | 'lte'; value: string | number | boolean }
  | { property: string; op: 'in'; value: Array<string | number> }
  | { property: string; op: 'between'; value: [string | number, string | number] }
  | { property: string; op: 'is_null' | 'is_not_null' };

export interface ObjectQuery {
  objectType: string;
  properties?: string[]; // Obligatorio salvo si se especifica `aggregation`
  filters?: QueryFilter[];
  window?: { property: string; from: string; to: string };
  traverse?: Array<{
    link: string;        // Debe existir en `ontology.links` con cobertura >= umbral
    properties: string[];
    limit?: number;
  }>;
  aggregation?: {
    groupBy: string[];
    metrics: Array<{
      fn: 'count' | 'count_distinct' | 'sum' | 'avg' | 'min' | 'max';
      property?: string;
      alias: string;
    }>;
  };
  orderBy?: Array<{ property: string; direction: 'asc' | 'desc' }>;
  limit: number;       // El servidor impone min(query.limit, MAX_POLICY_LIMIT) y marca truncated=true
  snapshotId?: string; // Opcional: fijación de snapshot (Snapshot Pinning)
  branch?: string;     // Opcional: lectura de rama aislada (ej. en fase Audit de WAP)
}

export interface DataConnector {
  readonly id: string;
  readonly kind: 'iceberg' | 'warehouse' | 'api' | 'memory';
  health(): Promise<ConnectorHealth>;
  freshness(objectType: string): Promise<ConnectorResult<string | null>>;
  fetch(query: ObjectQuery, ctx: ExecutionContext): Promise<ConnectorResult<ObjectSet>>;
}
```

### 3.4. Diseño de la Tabla de Trazas Agénticas (OpenTelemetry GenAI)
Para garantizar auditabilidad, cumplimiento y control FinOps, cada invocación genera un evento estructurado conforme a **W3C Trace Context** y **OpenTelemetry Semantic Conventions for Generative AI (`gen_ai.*` v1.37+)**:

- **Contexto W3C:** `trace_id` (hexadecimal de 16 bytes / 32 caracteres, no UUID con guiones), `span_id` (hexadecimal de 8 bytes / 16 caracteres), `timestamp_utc`.
- **Identidad y operación:** `actor_type` (`human` | `agent`), `actor_id`, `module_scope`, `tenant_id`.
- **Atributos OTel GenAI / MCP:** `gen_ai.provider.name`, `gen_ai.operation.name`, `gen_ai.tool.name`, `mcp.method.name` (ej. `tools/call`, `resources/read`).
- **Atributos SDL y FinOps:** `sdl.object_type`, `sdl.query_hash`, `sdl.snapshot_id`, `sdl.branch`, `sdl.rows_returned`, `sdl.pii_columns_masked`, `sdl.bytes_scanned`, `sdl.compute_ms`, `sdl.cache_hit`, `sdl.latency_ms`, `sdl.status` (`ok` | `denied` | `truncated` | `error`).

### 3.5. Matriz de Evolución de Esquema y Compatibilidad

| Cambio en $\mathcal{S}_{\text{físico}}$ / $\mathcal{O}$ | Compatibilidad | Regla en Iceberg / Ontología | Acción en CI/CD |
|---|---|---|---|
| Añadir columna física opcional | **FULL** | Iceberg asigna nuevo `field-id`; propiedad opcional en `ontology.json` (**MINOR**). | Permitido automático. |
| Ensanchar tipo (`INT` → `BIGINT`, `DECIMAL(10,2)` → `DECIMAL(12,2)`) | **BACKWARD** | Soportado nativamente por evolución de tipos Iceberg. | Permitido con test de contrato. |
| Renombrar columna física | **FULL** | Iceberg rastrea por `field-id`, no por nombre; actualizar `bindings` sin romper `objectTypes`. | Permitido; transparente para agentes. |
| Deprecar propiedad lógica | **FORWARD** | Marcar `deprecated: true` + `sunsetDate` ≥ 30 días en `ontology.json` (**MINOR**). | Alerta en trazas a consumidores activos. |
| Eliminar propiedad / cambiar `primaryKey` / estrechar tipo | **BREAKING** | Prohibido en la misma versión mayor (**MAJOR**); requiere nueva entidad o migración controlada. | Bloqueado (*Fail-Closed*) en CI/CD. |

---

## Capítulo 4 · Manual de Implementación Paso a Paso

### Paso 1 · Desplegar el Sustrato Único en Apache Iceberg
1. **Organización de catálogo y *namespaces*:** Usar un catálogo único (`sdl`) con un *namespace* por dominio funcional (`sdl.commerce`, `sdl.logistics`, `sdl.governance`), eliminando los prefijos `bronze_`, `silver_` y `gold_`.
2. **Particionamiento oculto (*Hidden Partitioning*):** Configurar particiones basadas en transformaciones de columna (ej. `days(updated_at)`, `bucket(16, order_id)`) para evitar que consumidores o agentes dependan de columnas físicas de partición.
3. **Propiedades base de tabla Iceberg (v2 como línea base; v3 si se requieren *deletion vectors*):**
   ```sql
   CREATE TABLE sdl.commerce.orders (
     order_id STRING,
     tenant_id STRING,
     cust_email STRING,
     gross_total DECIMAL(12,2),
     status STRING,
     updated_at TIMESTAMP
   )
   USING iceberg
   PARTITIONED BY (days(updated_at))
   TBLPROPERTIES (
     'format-version' = '2',
     'write.format.default' = 'parquet',
     'write.parquet.compression-codec' = 'zstd',
     'write.wap.enabled' = 'true',
     'history.expire.max-snapshot-age-ms' = '604800000'
   );
   ```
   > `write.wap.enabled = true` habilita nativamente el patrón *Write-Audit-Publish* sobre ramas sin duplicar datos.

### Paso 2 · Compilar y Validar la Ontología (CI/CD y Arranque)
1. Implementar un compilador (`compileConnectorMapping`) que lea `ontology.json`, lo valide contra [`schemas/ontology.schema.json`](../schemas/ontology.schema.json) y verifique integridad referencial (`links` apuntan a `objectTypes` existentes, `primaryKey` existe en `properties`, `semanticViews` referencian entidades válidas).
2. **Regla de fallo cerrado por ámbito (*Scoped Fail-Closed*):**
   - En **CI/CD**, cualquier error de validación **bloquea el despliegue**.
   - En **runtime**, si un *binding* o fuente falla tras un cambio externo, **el compilador marca esa entidad como `degraded` y rechaza sus consultas**, evitando que un error local derribe el plano de consulta de toda la organización.

### Paso 3 · Implementar el *Governed Query Path* en el Conector
1. **Traducción segura:** El traductor del conector solo acepta tablas y columnas presentes en el mapa compilado (lista blanca). Todo valor de filtro se envía como parámetro enlazado (*bound parameter*), nunca interpolado.
2. **RLS/CLS determinista y enmascaramiento PII:** Si la entidad declara `rlsPolicy.required = true`, el traductor inyecta obligatoriamente el predicado `tenantId = ctx.tenantId` en el AST antes de compilar la consulta física. Antes de devolver el `ObjectSet`, el plano de gobierno evalúa `ctx.userPermissions` y aplica `maskingPolicy` (`redact`, `hash`, `partial`) sobre columnas `pii`/`confidential`.
3. **Redacción de errores y límites:** Todo error hacia cliente o agente redacta tokens, cadenas de conexión y rutas internas. Se aplica *timeout* total, `min(query.limit, MAX_POLICY_LIMIT)` (ej. `10.000`) y caché acotada por `query_hash + snapshotId`.

### Paso 4 · Exponer el Plano de Control vía MCP (JSON-RPC 2.0)
Siguiendo la especificación **Model Context Protocol (MCP)** sobre JSON-RPC 2.0:

- **Resources (`resources/list`, `resources/read`, `mimeType: "application/json"`):**
  - `ontology://catalog` → devuelve `objectTypes` (incluyendo `status`: `healthy|degraded|deprecated`), `links`, `semanticViews` y coberturas.
  - `ontology://standards` → devuelve el índice invertido de mapeos `standard` (`schema.org`, `GS1`, `ISO`, `FHIR`).
  - `ontology://health/{objectType}` → último `snapshotId`, lag en minutos y cumplimiento de `freshnessSlaMinutes`.
- **Tools (`tools/list`, `tools/call`):**
  - `sdl_query_objects` (`annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true }`):
    - `inputSchema`: Objeto `ObjectQuery` (`required: ["objectType", "limit"]`, `limit <= 10000`, `additionalProperties: false`).
    - `outputSchema`: Objeto `ObjectSet` (`snapshotId`, `branch`, `rowCount`, `truncated`, `maskedColumns`, `rows`, `costMetrics`). Si el agente omite `snapshotId`, fija automáticamente el `snapshotId` actual de `main`.
  - `sdl_check_freshness` (`annotations: { readOnlyHint: true, destructiveHint: false }`):
    - `inputSchema`: `{ objectType: string }`.
    - `outputSchema`: `{ objectType: string, status: "healthy"|"degraded"|"deprecated", lagMinutes: number, slaMinutes: integer, lastSnapshotId: string }`.
  - `sdl_wap_propose_write` *(solo Fase 3, deshabilitado por defecto; `annotations: { readOnlyHint: false, destructiveHint: false }`):*
    - `inputSchema`: `{ objectType: string, branch: string, ttlHours: integer, mutations: object[] }` (obliga a escribir en rama aislada con TTL ≤ 48 h; nunca en `main`).
  - **Prohibición expresa:** No exponer herramientas tipo `run_sql` o `describe_raw_table` a agentes autónomos.
- **Códigos de Error Estandarizados (JSON-RPC 2.0 + SDL):**
  - `-32602` (`INVALID_QUERY`): `objectType` o propiedad inexistente, propiedad `unbound`, o intento de inyección/SQL.
  - `-32003` (`ACCESS_DENIED`): Violación RBAC/ABAC o falta de contexto `tenantId` para RLS.
  - `-32004` (`FINOPS_QUOTA_EXCEEDED`): Superado presupuesto de `bytes_scanned` o *rate-limit* del agente.
  - `-32005` (`UNBOUNDED_SCAN_REJECTED`): Consulta sin `window` ni filtro sobre columna particionada en una entidad marcada como `largeTable: true`.

### Paso 5 · Implementar Escrituras Aisladas mediante WAP (*Write-Audit-Publish*)
1. **Write:** Crear explícitamente la rama en Iceberg con retención acotada y activar la sesión WAP antes de escribir:
   ```sql
   ALTER TABLE sdl.commerce.orders CREATE BRANCH agent_enrichment_20261205 RETAIN 2 DAYS;
   SET spark.wap.branch = agent_enrichment_20261205;
   ```
   Los consumidores en `main` no ven ningún cambio.
2. **Audit:** Ejecutar validaciones de calidad sobre esa rama (`branch: 'agent_enrichment_20261205'` en `ObjectQuery`): unicidad de `primaryKey`, tasa de nulos, reglas de negocio y detección de anomalías.
3. **Publish:** Solo si todas las puertas de calidad pasan, promocionar de forma atómica sin copiar datos mediante el coordinador de *commits*:
   ```sql
   CALL sdl.system.fast_forward('sdl.commerce.orders', 'main', 'agent_enrichment_20261205');
   ```
   > Si `main` avanzó concurrentemente por otro escritor, el coordinador reintenta mediante *cherry-pick* (`CALL sdl.system.cherrypick_snapshot(...)`) o *rebase* controlado antes de promocionar. Si la auditoría falla, la rama queda en cuarentena o se descarta.

---

## Capítulo 5 · Manual de Verificación, Pruebas y Evaluación Cuantitativa

### 5.1. Cinco baterías obligatorias de validación continua (CI/CD y preproducción)

| Nivel de Verificación | Qué se comprueba | Criterio de Aceptación (Pass/Fail) |
|---|---|---|
| **1. Integridad Ontológica** | Validación contra `ontology.schema.json`, unicidad de `primaryKey` en muestra real, cobertura de `links` y validez de códigos estándar. | 0 claves duplicadas; 100 % de referencias válidas; cobertura real $\ge$ umbral declarado. |
| **2. Seguridad del *Governed Query Path*** | Pruebas adversarias: inyección en filtros, columnas fuera de ontología, omisión de `tenantId` (RLS), fuga de columnas `pii`. | 100 % de rechazos (`-32602` / `-32003` / HTTP `400`/`403`); columnas PII enmascaradas; 0 secretos en logs. |
| **3. Determinismo y *Snapshot Pinning*** | Ejecutar la misma `ObjectQuery` con un `snapshotId` fijo antes y después de una nueva ingesta en `main`. | El hash SHA-256 del `ObjectSet` devuelto debe ser **idéntico**. |
| **4. Puertas de Calidad WAP** | Simular una ingesta corrupta (claves duplicadas o caída >50 % de filas) en una rama WAP. | La puerta de auditoría bloquea el `fast_forward`; `main` permanece intacto. |
| **5. Carga, FinOps y Ráfagas Agénticas** | Simular $N$ agentes concurrentes ejecutando consultas exploratorias y bucles anómalos. | Respeto de cuotas (`-32004`) y *Pruning Gate* (`-32005`); latencia p95 dentro de SLO; sin agotamiento de conexiones. |

### 5.2. Marco de Evaluación Cuantitativa: KPIs y TCO (Medallion vs. SDL)
Para demostrar empíricamente el retorno de migrar desde Medallion hacia SDL en cualquier organización, se define una línea base previa y se miden cinco indicadores tras la adopción:

1. **Factor de Amplificación de Almacenamiento (SAF):**
   $$\text{SAF} = \frac{\text{Bytes}_{\text{Bronze}} + \text{Bytes}_{\text{Silver}} + \text{Bytes}_{\text{Gold}}}{\text{Bytes}_{\text{SDL}}}$$
   *Objetivo de diseño:* reducción $\ge 2.5\times$ en almacenamiento activo.
2. **Latencia Extremo a Extremo ($L_{e2e}$):** $t_{\text{disponible\_MCP}} - t_{\text{evento\_origen}}$ (p50 y p95), eliminando esperas secuenciales entre capas.
3. **Radio de Impacto y MTTR ante errores de esquema:** Horas de cómputo de reprocesamiento y tiempo medio de recuperación frente al reprocesamiento en cascada *Bronze → Silver → Gold*.
4. **Fiabilidad Agéntica (A/B *Text-to-SQL* en Medallion vs. `ObjectQuery` + MCP en SDL):**
   - Tasa de consultas inválidas / alucinaciones de esquema (%).
   - Tasa de fuga de PII en respuestas (objetivo estricto: `0 %`).
   - Tasa de reproducibilidad determinista por `snapshotId` (objetivo: `100 %`).
5. **TCO Mensual:**
   $$\text{TCO} = C_{\text{storage}} + C_{\text{ingest}} + C_{\text{reprocess}} + C_{\text{serving}} + C_{\text{ops\_hours}}$$

---

## Capítulo 6 · Manual de Operación Continua (SRE de Datos, FinOps y DR)

Operar una *Single Data Layer* traslada el esfuerzo operativo desde la reparación de *pipelines* entre 3 capas hacia la **salud del sustrato**, la **observabilidad de frescura**, el **control FinOps** y el **gobierno de trazas y ramas**.

### 6.1. Mantenimiento autónomo del sustrato (*Table Health*)
El tráfico agéntico y las ingestas frecuentes generan ficheros pequeños (*small files*) y proliferación de metadatos. El *Control Plane* programa tareas periódicas no bloqueantes mediante procedimientos Iceberg estándar:

- **Compactación de datos:** Cuando el porcentaje de ficheros menores a 64 MB supere el 25 % de una partición activa, compactar a tamaño objetivo (128–512 MB):
  ```sql
  CALL sdl.system.rewrite_data_files(
    table => 'sdl.commerce.orders',
    strategy => 'binpack',
    options => map('target-file-size-bytes', '268435456')
  );
  ```
- **Compactación de manifiestos:** Diariamente en tablas de alta frecuencia de *commits*:
  ```sql
  CALL sdl.system.rewrite_manifests('sdl.commerce.orders');
  ```
- **Expiración de *snapshots*:** Conservar *snapshots* de negocio según ventana de auditoría (ej. 7–30 días), manteniendo intactos los *snapshots* marcados con **Tags** de cumplimiento regulatorio:
  ```sql
  CALL sdl.system.expire_snapshots(
    table => 'sdl.commerce.orders',
    older_than => TIMESTAMP '2026-11-05 00:00:00',
    retain_last => 50
  );
  ```
- **Limpieza de ficheros huérfanos:** Semanalmente, con margen de seguridad $\ge 72\text{ h}$ para no interferir con lecturas largas en curso:
  ```sql
  CALL sdl.system.remove_orphan_files(
    table => 'sdl.commerce.orders',
    older_than => TIMESTAMP '2026-12-02 00:00:00'
  );
  ```

### 6.2. Indicadores Clave (SLIs / SLOs)
1. **Frescura por entidad:** $\Delta t = t_{\text{ahora}} - \max(\text{freshnessColumn}) \le \text{freshnessSlaMinutes}$.
2. **Tasa de deriva de esquema (*Schema Drift*):** Alertar inmediatamente si una fuente cambia tipos, elimina columnas enlazadas o altera el patrón CDC.
3. **Latencia de consulta gobernada:** p95 $\le 2\text{ s}$ para consultas operacionales por entidad (con caché caliente / partición acotada); p95 $\le 10\text{ s}$ para agregaciones sobre ventanas amplias.
4. **Crecimiento de tablas de trazas:** Aplicar compresión ZSTD y retención automática (ej. 90 días en caliente, archivo frío posterior) para evitar que las trazas OpenTelemetry superen en volumen a los datos de negocio.

### 6.3. Runbooks de Respuesta a Incidentes

- **Incidente A · Caída de frescura o *Schema Drift* en origen:**
  1. La alerta de `freshness()` detecta retraso superior al SLA o fallo de contrato en ingesta.
  2. El *Control Plane* actualiza el campo `status` de la entidad a `degraded` en el recurso MCP `ontology://catalog` (informando a los agentes para que no tomen decisiones sobre datos obsoletos), sin afectar al resto de entidades.
  3. Se corrige el *binding* o la transformación declarativa y se valida en rama antes de restaurar `status: "healthy"`.

- **Incidente B · Degradación de latencia por *Small Files* o abuso agéntico:**
  1. Inspeccionar la tabla de trazas (`sdl.query_hash`, `actor_id`, `sdl.bytes_scanned`, `sdl.latency_ms`).
  2. Si un agente ha entrado en bucle, el *Circuit Breaker* revoca/limita su credencial en el *Governed Query Path*.
  3. Si la causa es fragmentación física, lanzar `rewrite_data_files` (estrategia `sort` / Z-order por las columnas de filtro más frecuentes).

- **Incidente C · Proliferación de ramas huérfanas (*Branch Sprawl*):**
  1. Todas las ramas creadas por agentes o procesos WAP deben incluir metadato de creador y **TTL obligatorio** (`RETAIN 2 DAYS` / 48 horas).
  2. Un proceso diario elimina automáticamente ramas expiradas no promocionadas y notifica al propietario.

### 6.4. Modelo FinOps y Control de Costes Agénticos
- **Atribución por agente:** Cada *span* OpenTelemetry registra `actor_id`, `module_scope`, `sdl.bytes_scanned`, `sdl.compute_ms` y `sdl.cache_hit`. El coste estimado por consulta es:
  $$C(q) = \left(1 - \mathbb{I}_{\text{cache}}\right) \cdot \left(\alpha \cdot \text{GB\_scanned}(q) + \beta \cdot \text{CPU\_sec}(q)\right)$$
- **Guardrails pre-ejecución en el *Governed Query Path*:**
  1. **Pre-execution Pruning Gate:** Rechazar con `-32005` (`UNBOUNDED_SCAN_REJECTED`) cualquier `ObjectQuery` sin `window` ni filtro sobre `partitionColumns` cuando la entidad tenga `largeTable: true`.
  2. **Token Bucket por `actor_id`:** Límite de consultas/minuto y techo diario de `bytes_scanned` y `compute_ms` (error `-32004`).
  3. **Circuit Breaker Anti-Bucle:** Si un agente emite $\ge K$ consultas con el mismo `sdl.query_hash` en $T$ segundos (o $>50\%$ de errores `-32602`/`-32004`), suspender temporalmente su credencial y emitir alerta SRE.

### 6.5. Continuidad de Negocio y Recuperación ante Desastres (BCP/DR)
- **RPO / RTO:** Objetivo de **RPO $\le 15\text{ min}$** mediante replicación asíncrona de metadatos y *snapshots* Iceberg entre regiones de almacenamiento de objetos, y **RTO $\le 30\text{ min}$** para el plano de control.
- **Recuperabilidad de la Ontología:** Al residir en Git como código (`ontology.json` + `schemas/ontology.schema.json`), la capa semántica es reconstruible en segundos ante caída regional, independientemente del motor de cómputo.

---

## Capítulo 7 · Conclusiones y Hoja de Ruta de Adopción

El modelo Medallion de tres capas respondió a las necesidades de una generación anterior de plataformas analíticas centradas en lotes humanos. Frente a ecosistemas empresariales heterogéneos y ante la llegada de agentes autónomos de IA, la duplicación física en *Bronze*, *Silver* y *Gold* introduce fricción, coste y riesgos de gobierno innecesarios.

La **Single Data Layer (SDL)** demuestra que es posible unificar el almacenamiento en **un único sustrato abierto y versionable** sin sacrificar orden ni calidad —aceptando con rigor sus límites en forense crudo o *streaming* sub-segundo—, trasladando la semántica a una **Ontología Neutral**, la seguridad y FinOps a un **Camino de Consulta Gobernado** y la operatividad agéntica a un **Plano de Control vía MCP con patrón WAP**.

### Hoja de ruta recomendada de adopción en 3 fases
1. **Fase 1 (Fundación Semántica y Lectura Gobernada):** Definir `ontology.json` validado por [`schemas/ontology.schema.json`](../schemas/ontology.schema.json), prohibir el SQL libre mediante `ObjectQuery`, activar RLS/PII y trazas OpenTelemetry, y medir la línea base de KPIs (Cap. 5.2).
2. **Fase 2 (Sustrato Único y Exposición MCP):** Consolidar las fuentes en Apache Iceberg eliminando copias intermedias redundantes, desplegar el servidor MCP de solo lectura con *Pruning Gate* FinOps y validar el *snapshot pinning* + *Tags*.
3. **Fase 3 (Operación Agéntica Completa):** Automatizar el mantenimiento de salud de tablas (`rewrite_data_files`, `expire_snapshots`), activar *Circuit Breakers* y habilitar flujos acotados de escritura agéntica sobre ramas aisladas bajo protocolo WAP coordinado.

---

## Referencias Bibliográficas

1. **Armbrust, M., Ghodsi, A., Xin, R., & Zaharia, M. (2021).** *Lakehouse: A New Generation of Open Platforms that Unify Data Warehousing and Advanced Analytics*. Conference on Innovative Data Systems Research (CIDR 2021).
2. **Dehghani, Z. (2019).** *How to Move Beyond a Monolithic Data Lake to a Distributed Data Mesh*. Martin Fowler's Blog / ThoughtWorks.
3. **Dehghani, Z. (2022).** *Data Mesh: Delivering Data-Driven Value at Scale*. O'Reilly Media.
4. **Saring, J. (2025).** *Agentic AI Lakehouse: A Guide*. ITNEXT / LakeOps.
5. **Apache Software Foundation.** *Apache Iceberg Table Specification (v2/v3): Snapshots, Branching, Tagging, and Write-Audit-Publish (WAP) Pattern*. https://iceberg.apache.org/spec/
6. **Anthropic / Agentic AI Foundation (Linux Foundation).** *Model Context Protocol (MCP) Specification*. https://modelcontextprotocol.io/
7. **Cloud Native Computing Foundation (CNCF).** *OpenTelemetry Semantic Conventions for Generative AI (`gen_ai.*`)*. https://opentelemetry.io/docs/specs/semconv/gen-ai/
8. **Kimball, R., & Ross, M. (2013).** *The Data Warehouse Toolkit: The Definitive Guide to Dimensional Modeling* (3rd ed.). Wiley.
9. **Inmon, W. H. (1992).** *Building the Data Warehouse*. QED Information Sciences (2nd ed., John Wiley & Sons, 1996).
