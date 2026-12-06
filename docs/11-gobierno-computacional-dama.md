# 11 · Gobierno Computacional, Agentic SPOT y Mapeo Frente a DAMA-DMBOK2

**Autor:** David Sanz  
**Documento:** Pilar 4 · Gobierno Computacional y Cumplimiento · Serie *Single Data Layer (SDL)*

---

## 1. Cambio de Paradigma: Del Gobierno Burocrático al Gobierno Computacional

El marco **DAMA-DMBOK2** (*Data Management Body of Knowledge*, DAMA International, 2017) nació para un mundo en el que los datos vivían fragmentados en silos, los metadatos se documentaban en catálogos pasivos desconectados del *runtime* y el cumplimiento dependía de comités humanos, manuales en PDF y auditorías *a posteriori*.

En **Single Data Layer (SDL)** bajo el principio **Agentic SPOT (*Single Point of Truth*)**, la frontera entre *«el documento de gobierno»* y *«la ejecución técnica»* desaparece:

- **En DAMA tradicional:** El gobierno **vigila desde fuera** mediante políticas declarativas, *Data Stewards* y revisiones periódicas.
- **En SDL / Agentic SPOT:** El gobierno **está embebido en el código y en el plano de ejecución** (*Governance-as-Code*): la ontología ($\mathcal{O}$), los esquemas JSON Schema, las puertas WAP (*Write-Audit-Publish*), el *Governed Query Path* ($\mathcal{Q}_{\text{gov}}$) y el *Control Plane* ($\mathcal{C}_{\text{agéntico}}$) impiden técnicamente que un dato sin propietario (`owner`), sin clasificación de sensibilidad o sin calidad validada llegue a ser consumido por un humano o un agente autónomo.

```mermaid
flowchart LR
    subgraph DAMA["Gobierno DAMA Tradicional"]
        D1["Comités y Políticas PDF"] --> D2["Catálogo Pasivo"]
        D3["ETL Bronze → Silver → Gold"] --> D4["Controles Posteriores / Auditoría Manual"]
    end

    subgraph SDLGOV["Gobierno Computacional en SDL / Agentic SPOT"]
        S1["Ontology-as-Code + JSON Schema\n(Owner · PII · SLA · Estándares)"] --> S2["CI/CD Gates (Fail-Closed)"]
        S2 --> S3["Sustrato Único + WAP\n(Audit antes de fast_forward)"]
        S3 --> S4["Governed Query Path + MCP\n(RLS · Masking · FinOps · OTel Traces)"]
    end
```

---

## 2. Mapeo Completo contra las 11 Áreas de Conocimiento de DAMA-DMBOK2

| # | Área de Conocimiento DAMA-DMBOK2 | Decisión en SDL | Cómo encaja y se transforma en SDL / Agentic SPOT |
|---|---|---|---|
| **1** | **Data Governance** *(Núcleo)* | **Se incorpora y automatiza** | Pasa de comités centrales lentos a **Gobierno Computacional Federado**: propiedad por dominio en Git (`CODEOWNERS`), reglas ejecutables en CI/CD y trazabilidad obligatoria. |
| **2** | **Data Architecture** | **Se simplifica radicalmente** | Se elimina la arquitectura multi-capa física (*Bronze/Silver/Gold* + *Data Marts*). Queda una arquitectura de 4 planos lógicos sobre **1 sustrato físico abierto** (Apache Iceberg). |
| **3** | **Data Modeling & Design** | **Se unifica y eleva** | Se **elimina** el modelado físico redundante por capa (modelo *staging*, *3NF* en Silver, *Star Schema* en Gold). Todo el modelado conceptual y lógico vive en $\mathcal{O}=(E,R,B,S,G,V)$, incluyendo temporalidad SCD Tipo 2 y vistas multi-entidad. |
| **4** | **Data Storage & Operations** | **Se automatiza (Control Plane)** | Las tareas manuales de DBA (particionado, índices, limpieza) pasan al *Control Plane* autónomo: *hidden partitioning*, `rewrite_data_files`, `expire_snapshots` y `remove_orphan_files`. |
| **5** | **Data Security** | **Se refuerza por diseño** | En lugar de replicar ACLs por tabla, esquema y herramienta BI, la seguridad se centraliza en $\mathcal{Q}_{\text{gov}}$: RLS/CLS determinista inyectado en el AST, bóveda PII / enmascaramiento obligatorio, *Token Bucket* y *Circuit Breaker*. |
| **6** | **Data Integration & Interoperability** | **Se simplifica y estandariza** | Desaparecen los ETL en cascada entre capas internas. Se estandarizan los modelos de ingesta directos, el contrato neutro `DataConnector`, estándares (`GS1`, `schema.org`, `ISO`, `FHIR`) y **MCP JSON-RPC 2.0**. |
| **7** | **Document & Content Management** | **Se integra en el SPOT** | Los documentos no estructurados (`documentRef`) y *embeddings* RAG (`vectorIndex`) dejan de ser un silo paralelo; se vinculan a entidades de $\mathcal{O}$ con filtrado RLS/PII *pre-retrieval* obligatorio. |
| **8** | **Reference & Master Data (MDM/RDM)** | **Se reduce / absorbe en parte** | Para uso analítico y agéntico, las entidades maestras y sus cruces con `measuredCoverage` viven en `objectTypes` y `links`. Solo se mantiene MDM externo si existe *survivorship* transaccional bidireccional complejo. |
| **9** | **Data Warehousing & BI** | **Se elimina como capa física aislada** | El *Data Warehouse* físico separado y los *Data Marts* departamentales desaparecen. El BI consume `semanticViews` ($V$) a través de un *Headless Semantic Gateway* (Arrow Flight SQL). |
| **10** | **Metadata Management** | **Se fusiona con el código** | Se elimina el catálogo pasivo desconectado. La ontología (`ontology.json`), el catálogo REST de Iceberg y las trazas OpenTelemetry GenAI son **metadatos activos** que gobiernan la ejecución real. |
| **11** | **Data Quality** | **Se desplaza a la frontera (*Shift-Left*)** | En lugar de detectar errores tarde en *Gold*, la calidad se valida antes de publicar en `main` mediante **ramas WAP** (*Audit Gate*) y **ramas de cuarentena** (`quarantine_*`), más SLA continuo de frescura. |

---

## 3. Síntesis: Qué se Incorpora, Qué se Reduce y Qué se Elimina

### 3.1. Qué se INCORPORA de DAMA (y se fortalece)
1. **Propiedad y responsabilidad (*Data Stewardship / Ownership*):** obligatorio en cada `objectType` y `semanticView` (`owner` con formato email verificado).
2. **Clasificación de datos y privacidad:** niveles de sensibilidad (`public`, `internal`, `confidential`, `pii`) y políticas de enmascaramiento (`none`, `redact`, `hash`, `partial`).
3. **Linaje y auditabilidad:** elevado al nivel de *Snapshot Pinning* + trazas W3C/OpenTelemetry por consulta (humana o agéntica).
4. **Gestión de calidad y contratos:** reglas de unicidad de clave primaria, integridad referencial empírica, nulos y frescura SLA (`freshnessSlaMinutes`).
5. **Vocabularios y estándares de dominio:** alineación formal verificada (`exact`, `approximate`, `related`) con `schema.org`, `GS1`, `ISO` y `FHIR`.

### 3.2. Qué se REDUCE o SIMPLIFICA
1. **Comités de Arquitectura y Modelado:** sustituidos por Pull Requests federados (`CODEOWNERS`) y validaciones automáticas en CI/CD (`schemas/ontology.schema.json`, matriz SemVer).
2. **Operación de almacenamiento y ETL:** sin cascadas *Bronze → Silver → Gold*, la orquestación de dependencias entre capas se reduce en un orden de magnitud.
3. **Catálogos de Metadatos empresariales:** desaparece la sincronización manual entre portales externos y tablas físicas; el recurso MCP `ontology://catalog` **es** la fuente viva.
4. **MDM analítico:** la resolución de identidad entre sistemas se declara empíricamente en `links` (`measuredCoverage`, `temporalWindow`, `unbound`) sin desplegar suites MDM pesadas para consumo de lectura.

### 3.3. Qué se ELIMINA
1. **El Data Warehouse físico redundante y los Data Marts por departamento:** sustituidos por `semanticViews` y materializaciones efímeras regenerables.
2. **El gobierno «en papel» (políticas no ejecutables):** si una regla no puede verificarse en CI/CD o en el *Governed Query Path*, no constituye un control operativo válido.
3. **La seguridad perimetral por SQL libre:** se elimina la concesión de `SELECT *` sobre tablas crudas a analistas o agentes; todo acceso pasa por contratos declarativos gobernados.
4. **Los silos de metadatos desconectados para RAG/IA:** no existe un gobierno paralelo para IA y otro para BI; **Agentic SPOT** impone un único plano de control.

---

## 4. Ventajas e Inconvenientes frente al Gobierno DAMA Tradicional

### Ventajas
- **Cero brecha entre política y realidad (*Compliance by Construction*):** es técnicamente imposible consultar un dato sin pasar por RLS, control PII y registro de auditoría.
- **Velocidad de cambio (*Time-to-Governance*):** incorporar un nuevo atributo o fuente pasa de meses de comité + ETL en tres capas a un Pull Request validado en minutos.
- **Preparación nativa para IA Agéntica:** DAMA-DMBOK2 no contempla agentes 24/7, mitigación de *prompt injection*, *Snapshot Pinning* ni límites FinOps por consulta; la SDL los integra de serie.
- **Honestidad empírica:** exige declarar `measuredCoverage` en los vínculos y propiedades `unbound`, evitando la ilusión de datos perfectos.

### Inconvenientes y Riesgos a Gestionar
- **Curva de adopción cultural (*Engineering-First*):** exige que los *Data Stewards* y equipos de dominio operen con Git, JSON Schema y SemVer.
- **Riesgo de punto único lógico:** un fallo en el plano de consulta afecta simultáneamente a BI, aplicaciones y agentes (mitigado con diseño *stateless* replicado y *Scoped Fail-Closed*).
- **Fricción en exploración *ad-hoc* y entrenamiento ML:** los científicos de datos acostumbrados a lanzar SQL libre sobre *Bronze* perciben bloqueo si no se habilita un perfil masivo y un entorno *sandbox* aislado.
- **Complejidad multimodal para borrados GDPR:** el cumplimiento del derecho al olvido en almacenamiento inmutable Iceberg + índices vectoriales RAG exige mecanismos criptográficos y de purga coordinada.

---

## 5. Los Cinco Artefactos del Gobierno Computacional en SDL

Para alcanzar un grado de auditabilidad equivalente o superior a DAMA-DMBOK2 en entornos regulados (banca, logística, sanidad, *retail*), una SDL en producción debe mantener **cinco artefactos vivos**:

### Artefacto 1 · Carta de Principios de Gobierno Computacional
1. **Ningún dato sin contrato:** toda entidad expuesta debe existir en `ontology.json`, validar contra `schemas/ontology.schema.json` y declarar `owner` y `freshnessSlaMinutes`.
2. **Cero acceso directo al sustrato:** ningún usuario, herramienta BI, cuaderno de ciencia de datos ni agente de IA posee credenciales IAM directas sobre los ficheros Parquet/Iceberg de producción.
3. **Privacidad por defecto (*PII-Safe by Default*):** toda columna sin clasificar se bloquea; las columnas `pii` se enmascaran o tokenizan salvo permiso explícito auditado.
4. **Inmutabilidad antes de publicar:** toda escritura (humana, ETL, *backfill* o agéntica) entra por rama WAP y supera puertas de calidad antes del `fast_forward`.
5. **Trazabilidad universal:** toda lectura o mutación genera un evento OpenTelemetry con `actor_id`, `snapshot_id`, `trace_id` y coste atribuido.

### Artefacto 2 · Catálogo de Políticas Ejecutables (*Policy-as-Code*)

| Dominio de Política | Cuándo se evalúa | Mecanismo de cumplimiento | Acción ante incumplimiento |
|---|---|---|---|
| **Integridad Semántica** | CI/CD (PR en Git) | `ontology.schema.json` + SemVer + `preRetrievalRls` | Bloqueo del merge (*Fail-Closed*). |
| **Calidad de Ingesta** | Runtime (Rama WAP) | *Audit Gate* (PK única, nulos, invariante SCD2, volumen) | Desvío a `quarantine_*` + alerta al `owner`. |
| **Privacidad y RLS** | Runtime (*Governed Query Path*) | Inyección `tenant_id` + Bóveda PII / `maskingPolicy` | Enmascaramiento automático / error `-32002`. |
| **FinOps y Anti-Abuso** | Runtime (*Governed Query Path*) | *Pruning Gate* + *Token Bucket* + *Circuit Breaker* | Rechazo `-32005` / `-32003` + suspensión temporal. |
| **Retención y GDPR** | Programado y por evento (*Control Plane*) | *Crypto-shredding* + purga RAG + `expire_snapshots` | Destrucción DEK en bóveda + borrado `entity_id`. |

### Artefacto 3 · Gobierno del Ciclo de Vida Completo (Dato + Agente)
1. **Alta de fuente:** validación de contrato en ingesta $\to$ asignación de `owner`, `temporalMode`, `sensitivity` y estándares $\to$ primer *commit* en rama WAP.
2. **Operación y frescura:** monitoreo continuo $\Delta t \le \text{freshnessSlaMinutes}$; degradación aislada (`status: "degraded"`) sin afectar al resto de dominios.
3. **Uso agéntico y reproducibilidad:** *Snapshot Pinning* obligatorio en `sdl_query_objects`; *Iceberg Tags* (`RETAIN 365 DAYS`) para cierres contables o auditorías regulatorias.
4. **Cumplimiento GDPR (Derecho al olvido):** tokenización/bóveda PII con *crypto-shredding* + purga coordinada de *chunks* vectoriales por `entity_id` (detallado en la Sección 6.3).
5. **Retirada (*Sunset*):** marcado `deprecated: true` con `sunsetDate` $\ge 30\text{ días}$, monitoreo de consumidores activos en trazas y eliminación exclusiva en versión `MAJOR`.

### Artefacto 4 · Estructura Organizativa Ligera (Federación sin Burocracia)
- **Domain Owners y *Agentic Data Stewards*:** evolución del *Data Steward* clásico; además de responder por las definiciones de negocio, la clasificación PII y los `bindings`, el *Agentic Data Steward* supervisa las tasas de alucinación, el consumo FinOps de los agentes sobre su dominio y la claridad de las descripciones semánticas expuestas vía MCP.
- **Consejo de Gobierno Federado:** órgano ligero de resolución de excepciones y conflictos inter-dominio, cuyo alcance queda estrictamente acotado en la Sección 6.1.

### Artefacto 5 · Cuadro de Mando de Gobierno (KPIs Auditables)
1. **Cobertura de Ontología Gobernada (%):** porcentaje de datos corporativos consumidos vía $\mathcal{O}$ frente a accesos heredados directos (objetivo $\ge 98\%$).
2. **Tasa de Cumplimiento de Frescura (SLA %):** porcentaje del tiempo con entidades críticas en estado `healthy`.
3. **Incidentes de Fuga PII:** objetivo estricto `0`.
4. **Tasa de Bloqueos WAP / Cuarentena:** proporción de lotes defectuosos interceptados antes de alcanzar `main`.
5. **Reproducibilidad de Auditoría (%):** porcentaje de decisiones históricas de agentes o informes BI reproducibles bit a bit por `snapshotId` / `Tag` (objetivo `100%` dentro de la ventana de retención).
6. **Tiempo Medio de Cumplimiento GDPR (*Erasure SLA*):** latencia desde la solicitud Art. 17 hasta la revocación criptográfica en bóveda + purga en `vectorIndex` (objetivo `< 15 minutos`).

---

## 6. Resolución Explícita de las Tres Decisiones Arquitectónicas Abiertas

Las tres tensiones operativas detectadas al contrastar DAMA-DMBOK2 con SDL se resuelven mediante reglas arquitectónicas cerradas y no ambiguas.

### 6.1. Decisión 1: Consejo de Gobierno Federado vs. Flujo Autónomo CI/CD (`CODEOWNERS`)

**Problema:** Si el Consejo aprueba cada cambio de esquema, la SDL reproduce el cuello de botella burocrático de los antiguos equipos centrales de *Data Warehouse*. Si todo queda en CI/CD sin árbitro humano, los dominios divergen en entidades compartidas o relajan controles de privacidad.

**Resolución Oficial en SDL — Modelo Bifurcado por Exclusión (*CI/CD First, Council by Exception*):**

1. **Carril Autónomo CI/CD + `CODEOWNERS` ($\ge 95\%$ de los cambios):**  
   Todo cambio `PATCH`/`MINOR` intra-dominio se aprueba **sin intervención del Consejo**, únicamente mediante revisión entre pares del dominio (`CODEOWNERS`) y validadores automáticos *Fail-Closed* en Git:
   - Altas de propiedades opcionales, nuevos `bindings`, ajustes de `freshnessSlaMinutes`, nuevas `semanticViews` sobre entidades del propio dominio y deprecaciones con `sunsetDate` $\ge 30\text{ días}$.
   - Requisitos de puerta automática: validación contra `schemas/ontology.schema.json`, cumplimiento de matriz SemVer (cero cambios `BREAKING`/`MAJOR` en `MINOR`/`PATCH`), existencia de `owner` válido, clasificación `sensitivity` no vacía y `preRetrievalRls: true` en todo `vectorIndex`.
2. **Carril de Escalamiento al Consejo de Gobierno Federado (quincenal, máx. 30 min):**  
   Integrado por 1 representante de Plataforma/SecOps y los *Agentic Data Stewards* de dominio. Su mandato queda **limitado estrictamente a tres supuestos**:
   - **Disputas inter-dominio y cambios `BREAKING`/`MAJOR` transversales:** colisiones semánticas en entidades compartidas (ej. `Customer` compartido entre *Commerce* y *Finance*), cambios `MAJOR` que rompan contratos con consumidores de otros dominios o definición de nuevos `links` con distinto `owner`.
   - **Excepciones de seguridad o contrato con caducidad:** solicitud de acceso excepcional a campos `pii` sin enmascarar o retirada urgente (`sunsetDate < 30 días`). Toda excepción requiere registro firmado en Git con fecha de expiración automática.
   - **Revisión del Cuadro de Mando:** análisis quincenal de incidentes FinOps (*Circuit Breakers*), derivas de `measuredCoverage` y cumplimiento de SLAs.

> **Regla de Oro:** El Consejo tiene **prohibido por diseño** revisar o retrasar Pull Requests intra-dominio que superen los validadores automáticos de CI/CD.

```mermaid
flowchart TD
    PR["Pull Request en ontology.json"] --> CI["Validación Automática CI/CD\n(Schema · SemVer · PII · Pre-Retrieval RLS)"]
    CI -- "Falla validación" --> BLOCK["Bloqueo Fail-Closed"]
    CI -- "Pasa validación" --> SCOPE{"¿Afecta a >1 dominio\no pide excepción PII/Sunset?"}
    SCOPE -- "No (Intra-dominio, >=95%)" --> OWN["Aprobación por CODEOWNERS del Dominio"] --> MERGE["Merge a main"]
    SCOPE -- "Sí (Disputa / Excepción)" --> COUNCIL["Consejo Federado\n(Sesión 30 min / Expiración explícita)"] --> MERGE
```

---

### 6.2. Decisión 2: Sandbox ML / Data Science sobre Ramas Aisladas vs. `ObjectQuery` Estricto

**Problema:** `ObjectQuery` impone un límite estricto de `MAX_POLICY_LIMIT = 10_000` filas, `maxDepth: 1` y prohibición de SQL libre para proteger a los agentes y microservicios contra explosiones de coste y alucinaciones. Sin embargo, los equipos de *Machine Learning* y *Data Science* necesitan leer millones de registros para entrenar modelos y explorar características (*feature engineering*) de forma ágil.

**Resolución Oficial en SDL — Doble Perfil de Lectura Gobernada + Sandbox en Ramas Iceberg Efímeras:**

1. **`ObjectQuery` (MCP / Apps) permanece inalterado para consumo operacional y agéntico:**  
   Mantiene el tope de `10_000` filas, paginación acotada, `Pruning Gate` y *Token Bucket* FinOps. Nunca se relaja este límite para agentes autónomos.
2. **Perfil de Explotación ML / Data Science Masiva (*Governed Batch Export / Arrow Flight Stream*):**  
   Para entrenamiento de modelos y evaluación masiva, el conector expone un flujo columnar en *streaming* (Apache Arrow / Arrow Flight SQL) **sin el tope de 10.000 filas**, sujeto a cuatro invariantes obligatorios:
   - **Compilación por $\mathcal{Q}_{\text{gov}}$:** prohíbe `SELECT *` físico directo al *object storage*; solo proyecta propiedades declaradas en `objectTypes` o `semanticViews`.
   - **RLS y PII en origen:** inyecta automáticamente `tenant_id` (si `rlsPolicy.required: true`) y aplica `maskingPolicy` / tokenización PII antes de emitir el *stream* Arrow.
   - **Reproducibilidad estricta:** requiere `snapshotId` explícito o `Iceberg Tag` inmutable (`training_cutoff_*`) y permiso nominal `ml:batch_export` con cuota FinOps dedicada (*pool* de cómputo separado del tráfico MCP interactivo).
3. **Exploración *Ad-Hoc* sobre Ramas Sandbox Aisladas (`sandbox_*`):**  
   Cuando un científico de datos necesita experimentar nuevas transformaciones o *features* antes de formalizarlas en `ontology.json`:
   - El *Control Plane* crea una rama Iceberg aislada de metadatos *zero-copy* (`CREATE BRANCH sandbox_<actor>_<id> RETAIN 7 DAYS;`) alimentada únicamente con datos ya filtrados por RLS y sin PII en claro (o seudonimizados).
   - El investigador puede iterar libremente en su rama efímera sin afectar ni el rendimiento ni los metadatos de `main` (*Workload Isolation*).
   - **Promoción gobernada:** una rama `sandbox_*` **nunca** puede hacer `fast_forward` a `main`. Para productivizar una *feature* descubierta en sandbox, debe declararse formalmente en `ontology.json` mediante PR y ejecutarse a través del *pipeline* WAP estándar con su *Audit Gate*.

---

### 6.3. Decisión 3: Estrategia GDPR (Derecho al Olvido) — Bóveda PII + *Crypto-Shredding* + Purga Vectorial RAG

**Problema:** El Art. 17 del GDPR (Derecho de Supresión / Olvido) exige eliminar de forma efectiva los datos personales de un individuo. En Apache Iceberg, los ficheros Parquet son inmutables y los *snapshots* históricos o *Tags* de auditoría (`RETAIN 365 DAYS`) conservan copias pasadas; ejecutar `DELETE` físicos retroactivos sobre cientos de *snapshots* destruiría la reproducibilidad de auditoría (*Snapshot Pinning*) y tendría un coste prohibitivo. Al mismo tiempo, los fragmentos de documentos indexados en RAG (`vectorIndex`) contienen texto no estructurado que también puede incluir datos personales.

**Resolución Oficial en SDL — Arquitectura Híbrida de Bóveda PII con *Crypto-Shredding* + Purga Vectorial Coordinada:**

1. **Separación criptográfica en el sustrato Iceberg (cero PII en claro en históricos):**  
   Toda propiedad marcada con `sensitivity: "pii"` destinada a retención histórica o sujeta a regulación GDPR se almacena en Parquet bajo uno de estos dos patrones equivalentes:
   - **Tokenización referenciada:** la columna física almacena un token opaco (`pii_tok_<uuid>`) y el valor real reside exclusivamente en una **Bóveda PII** externa indexada por `(tenant_id, subject_id, token)`.
   - **Cifrado por sujeto (*Per-Subject DEK*):** el campo se cifra con una clave de cifrado de datos única por sujeto (`DEK_subject`) custodiada en KMS / Bóveda PII.
2. **Resolución determinista en el *Governed Query Path* ($\mathcal{Q}_{\text{gov}}$):**  
   - Si el contexto carece del permiso `pii:read` (caso habitual en agentes IA y BI general), $\mathcal{Q}_{\text{gov}}$ aplica `maskingPolicy` (`redact`, `hash` o `partial`) sin ni siquiera invocar a la Bóveda PII.
   - Si el actor dispone de `pii:read` autorizado, $\mathcal{Q}_{\text{gov}}$ descifra o destokeniza en memoria al vuelo, registrando el acceso en `agent_traces`.
3. **Protocolo de Ejecución del Derecho al Olvido (GDPR Art. 17) en 3 Fases:**
   - **Fase 1 · *Crypto-Shredding* Inmediato ($O(1)$, $< 1$ minuto):** Ante un evento `SubjectErasureRequested(tenant_id, subject_id)`, el *Control Plane* destruye de forma irreversible la `DEK_subject` (o el registro en la Bóveda PII). Al instante, **todos los *snapshots* pasados, ramas WAP y *Tags* de auditoría de 365 días** pierden la capacidad de reconstruir la identidad del sujeto sin reescribir un solo fichero Parquet ni romper la cadena criptográfica de `snapshotId`.
   - **Fase 2 · Purga Coordinada de RAG (`documentRef` + `vectorIndex`):** Dado que los *embeddings* y *chunks* de texto libre no siempre admiten tokenización por campo, el mismo evento `SubjectErasureRequested` dispara la eliminación obligatoria por metadato `entity_id` / `subject_id` en el índice vectorial y la revocación/eliminación del objeto en el almacén documental (`purgeOnErasure: true`), registrando el acuse de recibo en el log de auditoría GDPR.
   - **Fase 3 · Higiene Física Diferida en `main`:** En la ventana programada de mantenimiento de Iceberg, un proceso batch limpia los tokens huérfanos en la rama activa `main` mediante `MERGE`/`DELETE` + `rewrite_data_files` y deja que `expire_snapshots` purgue los ficheros obsoletos conforme venzan sus retenciones.

```mermaid
sequenceDiagram
    participant DPO as Control Plane / GDPR API
    participant VAULT as Bóveda PII / KMS
    participant RAG as Índice Vectorial & DocumentStore
    participant ICE as Iceberg (Snapshots / Tags)

    DPO->>VAULT: 1. Crypto-Shredding (Destruir DEK_subject / Token)
    VAULT-->>DPO: Clave destruida (Snapshots históricos ilegibles en O(1))
    DPO->>RAG: 2. SubjectErasureRequested (entity_id / subject_id)
    RAG-->>DPO: Chunks vectoriales y documentRef purgados
    Note over ICE: Snapshots y Tags conservan integridad estructural<br/>sin exponer PII recuperable
    DPO->>ICE: 3. Limpieza diferida en main + expire_snapshots al vencer TTL
```

---

## 7. Referencias

- **DAMA International (2017).** *DAMA-DMBOK: Data Management Body of Knowledge* (2nd ed.). Technics Publications.
- **Unión Europea (2016).** *Reglamento (UE) 2016/679 (GDPR)*, Artículo 17: *Derecho de supresión («el derecho al olvido»)*.
- **NIST (2014).** *SP 800-88 Rev. 1: Guidelines for Media Sanitization* (fundamentos de *Cryptographic Erase* / *Crypto-Shredding*).
- **Dehghani, Z. (2022).** *Data Mesh: Delivering Data-Driven Value at Scale*. O'Reilly Media (Cap. 9–11: *Federated Computational Governance*).
- **Apache Software Foundation.** *Apache Iceberg Specification (Branching, Tagging & Row-Level Deletes)*. https://iceberg.apache.org/spec/
- **OpenTelemetry.** *Semantic Conventions for Generative AI & MCP*. https://opentelemetry.io/docs/specs/semconv/gen-ai/

---

## Siguiente paso
Revisa la modelización detallada de temporalidad SCD Tipo 2, vistas multi-entidad y propiedades RAG en el [Manual de Diseño](02-manual-de-diseno.md) y su operativa diaria en el [Modelo Operativo y Antipatrones](10-modelo-operativo-y-antipatrones.md).
