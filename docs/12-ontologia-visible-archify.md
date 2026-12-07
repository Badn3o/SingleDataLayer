# 12 · Ontología Visible con Archify: Proyección Derivada de Solo Lectura sin Romper *Agentic SPOT*

**Autor:** David Sanz  
**Documento:** Observabilidad Semántica y Visualización Arquitectónica · Serie *Single Data Layer (SDL)*

---

## 1. El Problema: Visibilidad Humana frente a *Ontology-as-Code*

En **Single Data Layer (SDL)**, la ontología neutral $\mathcal{O} = (E, R, B, S, G, V)$ vive en Git como un artefacto declarativo validado por máquina ([`schemas/ontology.schema.json`](../schemas/ontology.schema.json)), consumido en tiempo de ejecución por el *Governed Query Path* ($\mathcal{Q}_{\text{gov}}$) y expuesto a los agentes vía MCP (`ontology://catalog` y `ontology://standards`).

Este diseño maximiza la precisión computacional bajo el principio **Agentic SPOT (*Single Point of Truth*)**, pero introduce una fricción humana natural:
- Los *Agentic Data Stewards*, revisores en `CODEOWNERS`, arquitectos de dominio y auditores necesitan **inspeccionar visualmente** entidades, vínculos con `measuredCoverage`, estados operativos (`healthy` / `degraded` / `deprecated`), trazas agénticas y el impacto de un Pull Request sin tener que parsear mentalmente cientos de líneas de JSON.
- Si para resolver esa necesidad un equipo mantiene diagramas manuales en herramientas externas (wiki, draw.io, Miro o portales de metadatos paralelos), la documentación diverge del código en cuestión de días, reaparece la **«Ontología Ficticia»** ([`10-modelo-operativo-y-antipatrones.md`](10-modelo-operativo-y-antipatrones.md)) y se fractura **Agentic SPOT**.

La integración de **Archify** en SDL resuelve esta tensión convirtiendo los artefactos vivos de la plataforma en diagramas HTML interactivos, verificables y autocontenidos, **siempre y cuando Archify opere bajo un contrato estricto de proyección derivada de solo lectura**.

---

## 2. Principio Rector: Proyección Derivada de Solo Lectura (*Read-Only Derived Projection*)

Para dotar a SDL de visualización sin perturbar su naturaleza ni comprometer *Agentic SPOT*, toda integración con Archify se rige por el siguiente invariante formal:

$$\Pi_{\text{Archify}}: (\mathcal{O}_{\text{sanitizado}},\, \mathcal{M}_{\text{meta}},\, \mathcal{C}_{\text{estático}}) \longrightarrow \text{IR}_{\text{Archify}} \longrightarrow \text{HTML}_{\text{solo lectura}}$$

donde $\Pi_{\text{Archify}}$ es una **función de proyección pura, *stateless*, determinista, unidireccional y de solo lectura** sobre tres entradas autorizadas:
1. $\mathcal{O}_{\text{sanitizado}}$: la ontología declarativa (`ontology.json` validada contra `schemas/ontology.schema.json`), omitiendo credenciales o rutas físicas internas no destinadas al público objetivo.
2. $\mathcal{M}_{\text{meta}}$: metadatos estructurales y agregados de telemetría (`sdl.governance.agent_traces`, métricas de latencia, cobertura empírica y estado de frescura), **despojados de todo dato de negocio o literal PII**.
3. $\mathcal{C}_{\text{estático}}$: análisis estático del código fuente del plano de control y conectores (`contracts/connector.ts`, `contracts/ingestion-pipeline.ts`, servidor MCP y *Gateway* BI).

### Tres Reglas Inviolables del Principio

1. **Derivación automática y *stateless*, nunca edición manual:**  
   Los ficheros JSON de representación intermedia (IR) de Archify (`erd`, `architecture`, `lifecycle`, `sequence`, `waterfall`, `pr-pack`) se compilan automáticamente sin mantener estado propio ni base de datos auxiliar. Queda prohibido editar a mano el IR o el HTML resultante como fuente primaria de diseño.
2. **Flujo estrictamente unidireccional (cero retorno al *runtime*):**  
   Ni el servidor MCP (`ontology://catalog`), ni $\mathcal{Q}_{\text{gov}}$, ni el *Headless Semantic Gateway*, ni las ramas WAP de Iceberg leen jamás artefactos de Archify. Si se eliminan todos los HTML e IR generados, la SDL sigue funcionando de forma idéntica.
3. **Separación absoluta entre plano de metadatos y plano de datos:**  
   Archify visualiza **estructura, contratos, relaciones, estados de salud y tiempos sanitizados**; nunca transporta ni embebe filas de negocio, valores de clientes, fragmentos documentales RAG (`documentRef`) ni atributos `pii` en claro.

```mermaid
flowchart LR
    subgraph SPOT["Plano SPOT (Única Fuente de Verdad)"]
        ONT["ontology.json\n(E, R, B, S, G, V)"]
        TR["sdl.governance.agent_traces\n(Metadatos OTel Sanitizados)"]
        CODE["Plano de Control SDL\n(contracts/ · MCP · Gateway)"]
    end

    subgraph COMP["Compilador Unidireccional (Solo Lectura)"]
        ADP["Adaptador Determinista\n+ Filtro Zero-PII"]
        SCH["Validación JSON Schema\n(Archify IR Schemas)"]
    end

    subgraph VIS["Proyección Derivada Archify (Sin Retorno)"]
        HTML["Artefactos HTML Estáticos\n(erd · architecture · lifecycle\nsequence · waterfall · pr-pack · explainer)"]
        CA["Atlas Code Analysis\n(Auditoría DataConnector)"]
    end

    ONT --> ADP
    TR --> ADP
    ADP --> SCH --> HTML
    CODE --> CA

    HTML -. "PROHIBIDO: nunca retroalimenta\na MCP ni Q_gov" .-> SPOT
```

---

## 3. Escenarios donde SÍ Encaja Archify en SDL

Archify aporta un valor diferencial en **cinco escenarios concretos** de ingeniería, gobierno computacional y observabilidad, aprovechando sus modos nativos y esquemas IR estrictos.

### 3.1. Humanizar la Ontología Neutral (`erd` y `architecture` navegables)

El grafo semántico de `ontology.json` se proyecta en dos vistas complementarias enlazadas mediante navegación cruzada (`drilldowns` / `href`):

- **Vista de Entidades y Vínculos (`diagram_type: "erd"`, `schema_version: 1`):**
  - Cada entrada de `objectTypes` ($E$) se compila como una entidad en `entities` con su `label`, `tag` de dominio/propietario (`owner`) y `sublabel` con el modo temporal (`current_state`, `scd_type_2`, `bitemporal`, `append_only`) y SLA de frescura (`freshnessSlaMinutes`).
  - La propiedad declarada en `primaryKey` recibe `key: "pk"`. Las propiedades de enlace derivadas de `links` ($R$) reciben `key: "fk"` y, por restricción obligatoria de `erd.schema.json`, declaran `references: "<EntidadDestino>.<Propiedad>"` (`^[^.]+\\.[^.]+$`).
  - Las propiedades marcadas con `sensitivity: "pii"` o `type: "documentRef"` se representan en `type` con su política declarativa (p. ej. `string [pii:redact]` o `documentRef [preRetrievalRls]`), haciendo visible el gobierno sin exponer dato alguno, y se resumen en tarjetas `cards` (*Semantic Passports*).
  - Cada relación en `links` ($R$) se compila en `relationships` traduciendo `cardinality` (`1:1`, `1:N`, `N:1`, `N:M`) a `fromCardinality` (`"one" | "many"`) y `toCardinality` (`"one" | "many"`), mostrando `measuredCoverage` y `temporalWindow` en `label`. Cuando un vínculo es opcional o tiene cobertura empírica incompleta (`measuredCoverage < 1.0`), se marca con `identifying: false` y `variant: "dashed"` (exigido por el esquema de Archify cuando `identifying` es `false`) para reflejar la honestidad empírica exigida por SDL.
- **Vista Topológica de Planos (`diagram_type: "architecture"`, `schema_version: 1`):**
  - Proyecta los 4 planos lógicos de SDL usando los tipos semánticos de componente de Archify: conectores de ingesta (`external` / `messagebus`), sustrato único Apache Iceberg (`database`), núcleo de gobierno $\mathcal{Q}_{\text{gov}} + \mathcal{O}$ (`security` / `backend`), `semanticViews` ($V$) e índices `vectorIndex` RAG (`database`), y consumidores (`frontend` para BI/Apps, `cloud` para agentes MCP).
  - Utiliza `boundaries` de tipo `region` (dominios federados) y `security-group` (perímetro del *Governed Query Path* y Bóveda PII) y opcionalmente el perfil `engineering_profile: "deployment-ownership"` cuando se audita la asignación obligatoria de `owner` por componente.

### 3.2. Visualizar el Estado Operativo y Ciclo WAP (`lifecycle`)

En `docs/02-manual-de-diseno.md` y `docs/11-gobierno-computacional-dama.md`, las entidades operan bajo estados formales (`healthy`, `degraded`, `deprecated` con `sunsetDate`) y las escrituras atraviesan puertas WAP (*Write-Audit-Publish*) con ramas de cuarentena (`quarantine_*`).

Archify `lifecycle` (`schema_version: 3`, `diagram_type: "lifecycle"`) permite proyectar automáticamente dos máquinas de estados complementarias:
1. **Ciclo de Vida de Salud y Retirada de Entidades (`objectTypes`):**
   - `mainPath`: `registered` (`start`) $\to$ `healthy` (`success`) $\to$ `deprecated` (`waiting`, con `sunsetDate` $\ge 30\text{ días}$ en `sublabel`) $\to$ `retired` (`neutral`).
   - Ramas de desviación y recuperación: `healthy` $\to$ `degraded` (`failure` / `waiting` cuando $\Delta t > \text{freshnessSlaMinutes}$, bajo aislamiento *Scoped Fail-Closed*) con lazo de retorno a `healthy` al recuperar el SLA; y `quarantined` (`failure`) si falla un contrato de esquema.
2. **Ciclo de Vida de Ingesta y *Backfill* WAP:**
   - Proyecta las transiciones desde `ingest_wap` (`start`) $\to$ `audit_gate` (`decision`, validando PK única, nulos, invariantes SCD2 y volumen) $\to$ `published_main` (`success`, vía `fast_forward` / `cherrypick_snapshot`), con desvío `variant: "security"` hacia `quarantine_branch` (`failure`, TTL $\le 7\text{ días}$) cuando el *Audit Gate* bloquea un lote defectuoso.

### 3.3. Trazas Agénticas Sanitizadas (`sequence` y `waterfall`)

La tabla `sdl.governance.agent_traces` ([`sql/01-iceberg-ddl.sql`](../sql/01-iceberg-ddl.sql)) registra cada consulta humana o agéntica con `trace_id` (W3C Trace Context), `span_id`, `mcp_method_name`, `sdl_object_type`, `sdl_snapshot_id`, `sdl_latency_ms`, `sdl_cache_hit` y `sdl_status`.

Archify ofrece dos vistas complementarias sobre **trazas previamente sanitizadas**:
- **Flujo de Resolución Gobernada (`diagram_type: "sequence"`, `schema_version: 1`):**
  - Modela los participantes (`Agent / BI Client` $\to$ `MCP Server / Gateway` $\to$ `Governed Query Path` $\to$ `Iceberg Snapshot` / `VectorIndex`).
  - Marca con `variant: "security"` la inyección obligatoria de `tenant_id` (RLS), el *Pruning Gate*, la aplicación de `maskingPolicy` y el *Token Bucket* FinOps; y usa `variant: "return"` para la respuesta acotada con `snapshotId` fijado.
  - Si se incluye `payload`, solo puede contener **esquema resumido y metadatos inocuos** (p. ej. `summary: "ObjectQuery(Order, limit=100, snapshot=88219)"`), **nunca filas reales ni filtros con PII**.
- **Diagnóstico de Latencia y FinOps (`diagram_type: "waterfall"`, `schema_version: 1`):**
  - Requiere `meta.evidence: "measured"` (cuando proviene de trazas reales) o `"illustrative"` (en documentación de referencia) y `meta.unit: "ms"`.
  - Proyecta cada `span_id` con `parent`, `start`, `duration` (`sdl_latency_ms`), `service` (`mcp-server`, `q-gov`, `iceberg-scan`, `pii-masker`, `vector-rag`) y `status` (`ok`, `error`, `cancelled`), permitiendo identificar cuellos de botella en `p95`, impacto real de `sdl_cache_hit` o cortes por *Circuit Breaker* (`-32003`) / *Pruning Gate* (`-32005`).

### 3.4. *Explainers* Ejecutivos y *PR Diffs* Visuales (`pr-pack`) en Flujo `CODEOWNERS`

El modelo de gobierno federado de SDL (*CI/CD First, Council by Exception*, [`docs/11-gobierno-computacional-dama.md`](11-gobierno-computacional-dama.md)) delega $\ge 95\%$ de los cambios a Pull Requests aprobados por `CODEOWNERS` de dominio. Archify encaja directamente en ese flujo:

- **Paquete de Revisión de PR (`kind: "pr-pack"`, `schema_version: 1`):**
  - Compara `baseSha` frente a `headSha` de `ontology.json` compilando diagramas `erd`, `architecture` y `sequence` anotados con `changeStatus` (`"added"`, `"modified"`, `"removed"`, `"unchanged"`).
  - Un revisor de `CODEOWNERS` ve en segundos qué propiedad PII nueva se añadió, qué `link` cambió su `measuredCoverage`, qué `semanticView` se incorporó o qué entidad quedó marcada como `removed` (conservada como *ghost* en su posición original).
  - Incluye únicamente conteos objetivos en `stats` (p. ej. `entitiesAdded`, `propertiesModified`, `linksChanged`). Por diseño del esquema `pr-pack.schema.json`, **el manifiesto nunca emite un veredicto de riesgo automático**: la autoridad recae en los validadores *Fail-Closed* y en el revisor humano.
- ***Explainers* de Una Página (`diagram_type: "explainer"`, `schema_version: 1`):**
  - Para comunicación ejecutiva, auditorías DAMA o *post-mortems* de incidentes (p. ej., degradación prolongada de frescura en `Shipment` o estado de migración *Strangler Fig* desde Medallion), Archify genera una página única *conclusion-first* que combina resumen ejecutivo, paneles paso a paso, diagramas validados y fuentes fijadas a un commit SHA (`meta.repository`).

### 3.5. *Code Analysis* para Auditar Fronteras `DataConnector`

El módulo **Code Analysis** de Archify (`archify code-analysis prepare`) analiza de forma estática repositorios TypeScript, Python, Java, Go, Rust, C y C++ sin ejecutar código del repositorio ni hooks locales, generando un mapa de acoplamiento (*Atlas*) y soporte de comparación por PR (`--base` / `--head`).

En SDL, su uso legítimo es **auditar la arquitectura de implementación del propio plano de control y conectores**, concretamente:
- Verificar que ningún adaptador de consumo (servidor MCP, *Gateway* BI, *endpoints* REST o pipelines de ingesta) importa directamente SDKs de almacenamiento físico (S3, ADLS, librerías Iceberg/Parquet) saltándose la frontera declarativa [`contracts/connector.ts`](../contracts/connector.ts) (`DataConnector`) o [`contracts/ingestion-pipeline.ts`](../contracts/ingestion-pipeline.ts).
- Detectar ciclos de dependencias entre módulos del *Control Plane* y puntos calientes de complejidad ciclomática en el compilador de $\mathcal{Q}_{\text{gov}}$.
- Alinear el código real con el diagrama de arquitectura de SDL mediante `--ir` y `--map` (*drift check*) en cambios críticos de plataforma.

### Correspondencia Exacta de Primitivas SDL $\to$ Archify IR

| Primitiva en SDL (`ontology.json` / Runtime) | Primitiva en Archify IR | Restricciones de Esquema Verificadas |
|---|---|---|
| `objectTypes.<Nombre>` ($E$) | `erd.entities[]` (`id`, `label`, `tag`, `sublabel`) + `cards` | `schema_version: 1`; `id` alfanumérico (`^[a-zA-Z][a-zA-Z0-9_-]*$`). |
| `properties.<prop>` (`primaryKey`, `sensitivity`, `maskingPolicy`, `vectorIndex`) | `erd.entities[].attributes[]` (`name`, `type`, `key`, `references`) | Si `key` incluye `"fk"`, `references` es obligatorio (`<Entity>.<attr>`). |
| `links.<nombre>` ($R$: `cardinality`, `measuredCoverage`, `temporalWindow`) | `erd.relationships[]` (`from`, `to`, `fromCardinality`, `toCardinality`) | Si `identifying: false`, `variant` debe ser `"dashed"`. |
| `bindings` + `semanticViews` ($V$) + `vectorIndex` + 4 planos SDL | `architecture` (`components[]`, `boundaries[]`, `connections[]`, `drilldowns`) | `schema_version: 1`; `meta.output` POSIX relativo `.html` obligatorio; `boundaries.kind` $\in \{\text{region}, \text{security-group}\}$. |
| `objectTypes[].status` (`healthy`, `degraded`, `deprecated`, `sunsetDate`) y flujo WAP | `lifecycle` (`mainPath[]`, `states[]`, `transitions[]`, `cards[]`) | **`schema_version: 3` obligatorio**; `meta.output` obligatorio; `mainPath` $\ge 2$ estados con transiciones consecutivas. |
| Flujo MCP (`sdl_query_objects`) + `agent_traces` sanitizadas | `sequence` (`participants[]`, `messages[]`, `activations[]`) / `waterfall` (`spans[]`) | `sequence` usa `variant: "security"` para RLS/PII; `waterfall` exige `meta.evidence: "measured" \| "illustrative"`. |
| Diff Git `baseSha..headSha` de `ontology.json` | `changeStatus` (`added`, `modified`, `removed`, `unchanged`) + `pr-pack` | `pr-pack` (`schema_version: 1`) solo admite `stats` numéricos objetivos; nunca emite veredicto de riesgo. |

### Matriz de Mapeo Operativo SDL $\leftrightarrow$ Archify

| Escenario en SDL | Fuente Autorizada | Modo / Esquema Archify | Qué se proyecta | Qué queda estrictamente excluido |
|---|---|---|---|---|
| **Catálogo semántico navegable** | `ontology.json` ($E, R, G$) | `erd` (`v1`) | `objectTypes`, PK/FK, `links` + `measuredCoverage`, etiquetas `pii`/`temporalMode` | Filas de tablas, ejemplos de PII, credenciales de `bindings` |
| **Topología de planos y vistas** | `ontology.json` ($B, V$) + plano lógico | `architecture` (`v1`) | 4 planos SDL, `boundaries` (`region`, `security-group`), `semanticViews`, `vectorIndex` | Secrets/endpoints privados, tokens IAM |
| **Salud SLA, *sunset* y WAP** | `objectTypes[].status`, `sunsetDate`, WAP | `lifecycle` (`v3`) | Estados `healthy`/`degraded`/`deprecated` y puerta WAP $\leftrightarrow$ `quarantine_*` | Registros concretos rechazados en cuarentena |
| **Auditoría de ruta agéntica** | `mcp-tools.json` + trazas sanitizadas | `sequence` (`v1`) | Pasos MCP $\to$ $\mathcal{Q}_{\text{gov}}$ $\to$ Iceberg, controles RLS/PII/FinOps | Literales de filtros de usuario, valores de `ObjectSet.rows` |
| **Diagnóstico de latencia `p95`** | `sdl.governance.agent_traces` agregada | `waterfall` (`v1`) | `trace_id` anonimizado, `span_id`, `parent`, `sdl_latency_ms`, `sdl_status`, `cache_hit` | `actor_id` personal sin anonimizar, `tenant_id` sensible, texto de queries |
| **Revisión visual de PRs** | Diff `baseSha..headSha` en `ontology.json` | `pr-pack` (`v1`) | `changeStatus` (`added`/`modified`/`removed`), tabla de cambios y `stats` objetivos | Veredictos automáticos de riesgo o datos de prueba con PII |
| **Informes y *post-mortems*** | `ontology.json` + métricas agregadas | `explainer` (`v1`) | Conclusión primero, paneles guiados y citas fijadas a commit SHA | Volcados tabulares de negocio o *chunks* RAG reales |
| **Auditoría de frontera `DataConnector`** | Código fuente (`contracts/`, MCP, Gateway) | `code-analysis` | Ciclos de dependencias, acoplamiento entre capas y violaciones de frontera | Ejecución de código no confiable o envío de código propietario a terceros |

---

## 4. Escenarios donde NO Encaja Archify (Líneas Rojas de *Agentic SPOT*)

Aceptar Archify en SDL exige trazar **cuatro líneas rojas innegociables**. Cruzar cualquiera de ellas reintroduce los antipatrones que SDL nació para erradicar:

1. **NUNCA para Dashboards de BI Operacional ni Analítica de Negocio:**  
   Archify genera instantáneas HTML estáticas de estructura y narrativa técnica, no motores analíticos sobre datos vivos. Los cuadros de mando de ventas, finanzas, operaciones o KPIs de negocio deben conectarse exclusivamente a `semanticViews` ($V$) mediante el *Headless Semantic Gateway* (Arrow Flight SQL / Postgres Wire) en Power BI, Tableau, Looker o Superset ([`07-integracion-bi-y-visualizacion.md`](07-integracion-bi-y-visualizacion.md)). Usar páginas estáticas de Archify para reportar cifras de negocio rompe la frescura SLA y duplica la capa de consumo.
2. **NUNCA para Exportar Filas de Negocio, *Chunks* RAG ni PII en HTML Estático:**  
   Un archivo HTML generado por Archify suele adjuntarse a Pull Requests, artefactos de CI o portales internos de documentación. Si dicho HTML contuviera filas de `ObjectSet`, correos electrónicos, identificadores de clientes, fragmentos de `documentRef` o literales de filtros de `agent_traces`, **eludiría el aislamiento RLS, la `maskingPolicy`, la trazabilidad por `snapshotId` y el protocolo GDPR Art. 17 (*crypto-shredding* + purga vectorial)** definido en [`11-gobierno-computacional-dama.md`](11-gobierno-computacional-dama.md). Toda proyección Archify debe superar un filtro *Zero-PII / Zero-Row* antes de renderizarse.
3. **NUNCA como Segunda Fuente de Verdad (*Ruptura de Agentic SPOT*):**  
   Está terminantemente prohibido declarar entidades, relaciones, métricas o propietarios únicamente en JSON IR de Archify sin que existan en `ontology.json`, o utilizar los HTML de Archify como fuente de contexto para agentes de IA. Para los agentes, la única fuente semántica autorizada es el recurso MCP `ontology://catalog`. Archify es un artefacto derivado descartable y regenerable en cualquier instante desde Git.
4. **NUNCA como Sustituto de las Puertas Ejecutables de Calidad y Seguridad:**  
   Que un diagrama `erd` o un `pr-pack` se vea coherente no valida la integridad de los datos ni sustituye a `schemas/ontology.schema.json`, las pruebas de compatibilidad SemVer, el *Audit Gate* sobre ramas WAP ni la batería adversaria del *Governed Query Path* ([`04-manual-de-verificacion.md`](04-manual-de-verificacion.md)).

### Matriz Comparativa Frente a BI Gateway (`docs/07`) y Gobierno DAMA (`docs/11`)

| Capacidad / Necesidad en SDL | Mecanismo Oficial en SDL | Referencia | ¿Encaja Archify? | Justificación |
|---|---|---|---|---|
| Consultar KPIs diarios por `tenantId` en Power BI / Tableau / Looker | *Headless Semantic Gateway* (`semanticViews` vía Arrow Flight SQL / PG Wire) | [`07-integracion-bi-y-visualizacion.md`](07-integracion-bi-y-visualizacion.md) | **No** | Exige datos vivos, *pushdown* Iceberg, RLS dinámico y latencia $<1\text{–}2\text{ s}$. |
| Entrenar modelos ML con millones de filas sin tope 10k | `BatchExportQuery` (Arrow IPC / Flight + *deterministic-hash*) | [`07-integracion-bi-y-visualizacion.md`](07-integracion-bi-y-visualizacion.md) | **No** | Exige transferencia columnar masiva y *Snapshot Pinning* científico. |
| Razonamiento de agente IA sobre pedidos, clientes y contratos RAG | MCP `sdl_query_objects` + `ontology://catalog` + `preRetrievalRls` | [`00-manifiesto-agentic-spot.md`](00-manifiesto-agentic-spot.md) | **No** | El agente necesita `ObjectSet` gobernado en tiempo real, no HTML visual. |
| Cumplimiento GDPR Art. 17 (*crypto-shredding* + purga RAG) | Bóveda PII + destrucción `DEK_subject` + purga `vectorIndex` | [`11-gobierno-computacional-dama.md`](11-gobierno-computacional-dama.md) | **No** (riesgo si filtra PII) | Exportar PII en HTML estático rompería el derecho al olvido $O(1)$. |
| Revisión de cambios en PRs del carril autónomo `CODEOWNERS` / Consejo | `pr-pack` (`changeStatus`) + `erd` + `architecture` + `explainer` | [`11-gobierno-computacional-dama.md`](11-gobierno-computacional-dama.md) | **Sí** | Acelera el gobierno federado DAMA sin duplicar la fuente de verdad. |
| Diagnosticar latencia `p95` y estado `healthy`/`degraded` | `waterfall` / `sequence` (traza sanitizada) + `lifecycle` (`v3`) | [`sql/01-iceberg-ddl.sql`](../sql/01-iceberg-ddl.sql) | **Sí** | Visibiliza spans OTel y ciclo de vida con `evidence: "measured"`. |
| Auditar si un módulo puentea la interfaz `DataConnector` | `code-analysis` (`prepare` / `--base` / `--head` / *Atlas*) | [`contracts/connector.ts`](../contracts/connector.ts) | **Sí** | Verifica fronteras estáticas y acoplamiento en el plano de control. |

---

## 5. Flujo de Integración CI/CD y Puertas de Verificación

La generación de proyecciones Archify se integra de forma desacoplada en el **Carril Autónomo CI/CD + `CODEOWNERS`** descrito en [`docs/11-gobierno-computacional-dama.md`](11-gobierno-computacional-dama.md), garantizando que ningún artefacto visual obsoleto ni dato sensible pueda publicarse:

```mermaid
sequenceDiagram
    participant DEV as Autor / Domain Steward
    participant GIT as Pull Request (Git)
    participant CI1 as Gate 1 · SPOT Core<br/>(Schema · SemVer · RLS)
    participant ADP as Compilador Archify<br/>(Solo Lectura + Zero-PII)
    participant CI2 as Gate 2 · Archify Validate<br/>+ Code Analysis
    participant OWN as CODEOWNERS / Consejo

    DEV->>GIT: Abre PR (ontology.json / contracts/)
    GIT->>CI1: Valida ontology.schema.json + SemVer + preRetrievalRls
    alt Falla Gate 1 (SPOT Core)
        CI1-->>GIT: Bloqueo Fail-Closed (no se compila visualización)
    else Pasa Gate 1
        CI1->>ADP: Compila IR derivado (baseSha vs headSha)
        ADP->>CI2: Emite IR (erd, architecture, lifecycle, pr-pack)
        Note over CI2: Verifica esquema JSON IR de Archify,<br/>regla Zero-PII y fronteras DataConnector
        alt Detecta PII, esquema inválido o bypass DataConnector
            CI2-->>GIT: Bloqueo de seguridad / arquitectura
        else Pasa Gate 2
            CI2->>GIT: Renderiza PR Pack HTML (efímero, pinned a headSha)
            GIT->>OWN: Revisión visual por CODEOWNERS del dominio
            OWN-->>GIT: Aprobación y Merge a main
            GIT->>ADP: Post-Merge: publica portal estático de solo lectura (main)
        end
    end
```

### Fases del Pipeline Automatizado

1. **Puerta 1 · Validación SPOT (`Fail-Closed`):**  
   Antes de invocar cualquier visualización, CI valida `ontology.json` contra [`schemas/ontology.schema.json`](../schemas/ontology.schema.json), comprueba las reglas SemVer (bloqueando cambios `BREAKING` en versiones `MINOR`/`PATCH`) y verifica `preRetrievalRls: true` en todos los `vectorIndex`.
2. **Compilación Unidireccional del IR (`archify_adapter`):**  
   El adaptador lee `ontology.json` (en `baseSha` y `headSha`) y genera determinísticamente los ficheros JSON IR de `erd`, `lifecycle`, `architecture` y el manifiesto `pr-pack` con `changeStatus`. En ejecuciones de observabilidad programadas, lee únicamente spans anonimizados de `sdl.governance.agent_traces` para producir `waterfall` o `sequence`.
3. **Puerta 2 · Sanitización *Zero-PII* y Validación de Esquemas Archify:**  
   - Todo IR generado pasa un verificador automático que rechaza la presencia de datos de negocio, valores de ejemplo en campos marcados como `pii`, credenciales o rutas de almacenamiento crudas cuando el destino es documentación general.
   - Se validan los IR contra los JSON Schemas oficiales de Archify (`erd.schema.json`, `lifecycle.schema.json`, `architecture.schema.json`, `sequence.schema.json`, `waterfall.schema.json`, `pr-pack.schema.json`) y mediante `archify validate`.
4. **Auditoría Estática de Fronteras (`code-analysis`):**  
   Cuando el PR modifica `contracts/` o implementaciones de servidores/conectores, el pipeline ejecuta `archify code-analysis prepare` comparando `baseSha` contra `headSha` para alertar sobre ciclos de dependencia o importaciones directas de almacenamiento fuera de `DataConnector`.
5. **Revisión por `CODEOWNERS` y Publicación Efímera:**  
   - Durante el PR, el *PR Pack* se adjunta como artefacto de revisión de solo lectura con `meta.repository` fijado al `headSha` y `meta.feedback_links: false` en despliegues corporativos privados.
   - Tras el `merge` a `main`, un trabajo *post-merge* regenera el portal de ontología visible de solo lectura. **Los ficheros HTML e IR compilados no se editan ni se mantienen manualmente en `main`**: se reconstruyen íntegramente en cada release de `ontology.json`.

---

## 6. Implementación de Referencia en el PoC

El repositorio incluye una implementación ejecutable de este patrón de **Proyección Derivada de Solo Lectura** en [`poc/archify_adapter.py`](../poc/archify_adapter.py), acompañada de pruebas automáticas en [`poc/test_sdl_poc.py`](../poc/test_sdl_poc.py):
- Compila [`examples/ontology.example.json`](../examples/ontology.example.json) hacia JSON IR válido de Archify (`generate_erd_ir()` y `generate_lifecycle_ir()`).
- Preserva de forma explícita los metadatos de gobierno (`owner`, `temporalMode`, `freshnessSlaMinutes`, `measuredCoverage`, `sensitivity` y `status`), excluyendo cualquier dato de negocio, fila operativa o valor PII.
- Garantiza mediante batería de tests que el IR generado cumple el contrato estructural de Archify y supera las aserciones *Zero-PII*.

---

## 7. Referencias

- **Sanz, D.** *00 · Manifiesto Agentic SPOT y su Relación con SDL* ([`00-manifiesto-agentic-spot.md`](00-manifiesto-agentic-spot.md)).
- **Sanz, D.** *02 · Manual de Diseño: Especificación de Cada Elemento* ([`02-manual-de-diseno.md`](02-manual-de-diseno.md)).
- **Sanz, D.** *07 · Manual de Integración con BI Tradicional, Visualización y Ciencia de Datos (ML)* ([`07-integracion-bi-y-visualizacion.md`](07-integracion-bi-y-visualizacion.md)).
- **Sanz, D.** *10 · Modelo Operativo Federado, RACI y Catálogo de Antipatrones* ([`10-modelo-operativo-y-antipatrones.md`](10-modelo-operativo-y-antipatrones.md)).
- **Sanz, D.** *11 · Gobierno Computacional, Agentic SPOT y Mapeo Frente a DAMA-DMBOK2* ([`11-gobierno-computacional-dama.md`](11-gobierno-computacional-dama.md)).
- **Archify.** *JSON IR Schemas (`erd`, `architecture`, `lifecycle`, `sequence`, `waterfall`, `explainer`, `pr-pack`) & Code Analysis*. https://github.com/tt-a1i/archify
- **CNCF.** *OpenTelemetry Semantic Conventions for Generative AI (`gen_ai.*`)*. https://opentelemetry.io/docs/specs/semconv/gen-ai/
- **Unión Europea (2016).** *Reglamento (UE) 2016/679 (GDPR)*, Artículo 17 (*Derecho de supresión*).
