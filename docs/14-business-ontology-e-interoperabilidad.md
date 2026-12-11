# 14. Business Ontology e Interoperabilidad con Snowflake Horizon (`SDL v2.8.0`)

**Ámbito:** Capa de significado gobernado ($K$, $C$) dentro de la ontología neutral de SDL y puente determinista con el *Business Ontology* de Snowflake Horizon Catalog.
**Artefactos:** `schemas/ontology.schema.json`, `schemas/mcp-tools.json`, `contracts/connector.ts`, `examples/ontology.example.json`, `poc/sdl_engine.py`, `poc/mcp_server.py`, `poc/snowflake_ontology_bridge.py`, `poc/test_sdl_v280_business_ontology.py`.

> **Decisión:** SDL absorbe el modelo conceptual de *Business Ontology* como contrato computable versionado en Git (*Ontology-as-Code*) y lo proyecta hacia Snowflake Horizon como réplica descendente. Git es la única fuente primaria de verdad (*Agentic SPOT*); el catálogo del proveedor es un destino de publicación y una fuente de propuestas, nunca de autoridad.

---

## 1. Qué es Business Ontology y cómo encaja en SDL

### 1.1 En la industria

Una *Business Ontology* es el modelo explícito del vocabulario de negocio de una organización: términos, métricas, entidades, dimensiones y políticas, con un responsable (*owner*), un dominio, un ciclo de vida y relaciones tipadas entre ellos (derivación, composición, variante, clasificación, aplicación de políticas). Su finalidad es que personas, cuadros de mando y agentes de IA compartan **un mismo significado** para cada palabra con la que se pregunta por los datos.

### 1.2 En Snowflake Horizon Catalog

Snowflake Horizon materializa este concepto como un grafo de catálogo administrado mediante funciones de sistema escalares (`SYSTEM$CREATE_ONTOLOGY_DOMAIN`, `SYSTEM$DRAFT_ONTOLOGY_TERM`, `SYSTEM$APPROVE_ONTOLOGY_TERM`, `SYSTEM$CREATE_ONTOLOGY_RELATIONSHIP`, `SYSTEM$CREATE_ONTOLOGY_ASSOCIATION`, `SYSTEM$GET_ONTOLOGY_GRAPH`). Los términos se agrupan en dominios, se aprueban tras una fase de borrador y se asocian a activos físicos (tablas, columnas, vistas semánticas). El catálogo admite también sugerencias automáticas (`CORTEX_SENSE`) que los *Business Data Stewards* revisan.

> **Nota de verificación:** las claves del JSON de término y la forma del sobre de `SYSTEM$GET_ONTOLOGY_GRAPH()` están alineadas con el `API_CONTRACT` oficial de Snowflake Business Ontology auditado por Galactus (`GAL-001`..`GAL-010`): `domainName` / `domainId` e `itemKind` en `SYSTEM$DRAFT_ONTOLOGY_TERM`, y `counts` / `error` / `errorMessage`, `termId`, `sourceTermId` / `targetTermId` / `relationshipType` y asociaciones planas en la lectura. El puente sigue operando 100 % fuera de línea y no se ha ejecutado contra una cuenta real. Véase la sección 4.5.

### 1.3 Encaje en $\text{SDL} = \langle \mathcal{S}_{\text{físico}}, \mathcal{O}, \mathcal{Q}_{\text{gov}}, \mathcal{C}_{\text{agéntico}} \rangle$

| Componente SDL | Papel respecto a Business Ontology | Artefacto `v2.8.0` |
|---|---|---|
| $\mathcal{S}_{\text{físico}}$ (sustrato Iceberg) | Destino de las representaciones (`objectType`, `property`) vía `bindings`; nunca expuesto a agentes. | `examples/ontology.example.json` (`bindings`) |
| $\mathcal{O}$ (ontología neutral) | Se amplía con $K$ (`businessConcepts`) y $C$ (`conceptRelationships`). | `schemas/ontology.schema.json` |
| $\mathcal{Q}_{\text{gov}}$ (camino gobernado) | Evalúa métricas ancladas con RLS, PII, *Pruning Gate* y *Snapshot Pinning*. | `poc/sdl_engine.py` (`trace_concept_lineage`) |
| $\mathcal{C}_{\text{agéntico}}$ (plano MCP) | Sirve solo conceptos `active`, sin correos ni *bindings*. | `poc/mcp_server.py` (`ontology://concepts`, `sdl_trace_concept`) |

---

## 2. Matriz comparativa: Business Ontology frente a SDL

### 2.1 Diferencias estructurales

| Dimensión | Snowflake Business Ontology | SDL `v2.7.0` | SDL `v2.8.0` |
|---|---|---|---|
| Fuente de verdad | Estado interno del catálogo del proveedor | Git (`ontology.json`) | Git (`ontology.json`), catálogo como réplica |
| Vocabulario de negocio | Términos, métricas, dominios, sinónimos | Implícito en `objectTypes` y `semanticViews` | Explícito en $K$ con `owner`, `group`, `lifecycleStatus` |
| Relaciones conceptuales | Grafo tipado (`DERIVES`, `HAS_PART`, ...) | Solo `links` físico-relacionales | $C$ separado de `links` con 11 tipos + `custom` |
| Fórmulas de métricas | Texto asociado al término | Expresión ejecutable en `semanticViews` | Fórmula de $K$ verificada contra la expresión ejecutable |
| Ciclo de vida | Borrador y aprobación en catálogo | Inexistente para conceptos | `draft` / `active` / `deprecated` con revisión por PR |
| Neutralidad de plataforma | Ligado al proveedor | Neutral | Neutral; el proveedor es un destino más |

### 2.2 Dónde supera Business Ontology a SDL `v2.7.0`

| Capacidad | Aportación de Business Ontology | Absorción en `v2.8.0` |
|---|---|---|
| Glosario con sinónimos | Resolución de lenguaje natural a términos canónicos | `resolve_concept` por id, `group.id`, `label` o sinónimo |
| Relaciones causales | `DERIVES` / `HAS_PART` para análisis de causa raíz | `trace_concept_lineage` (`root_cause` / `impact`, `maxHops <= 3`) |
| Políticas como nodos | `APPLIES_TO` conecta políticas con métricas | `applies_to` exige `source.kind == "policy"` |
| Flujo de *stewardship* | Borrador, sugerencia y aprobación | `lifecycleStatus` + candidatos `draft` del reconciliador |

### 2.3 Dónde supera SDL a Business Ontology

| Capacidad | Limitación de un catálogo pasivo | Garantía SDL `v2.8.0` |
|---|---|---|
| Deriva fórmula vs. cálculo | La fórmula es documentación | `FORMULA_DRIFT` bloquea el arranque si difiere de `semanticViews` |
| KPI huérfanos | Puede existir un término sin cálculo | `ORPHAN_ACTIVE_METRIC` exige anclaje o derivación activa |
| Ciclos causales | Grafo sin garantía de aciclicidad | `CONCEPT_CYCLE` en `derives`, `has_part` e `is_a` |
| Reproducibilidad | Lecturas sobre el estado vigente | Evaluación bajo un único `snapshot_id` y `window` |
| Exposición a agentes | Riesgo de SQL arbitrario | Herramientas MCP de solo lectura, sin SQL libre |
| Revisión de cambios | Cambios directos en el catálogo | Pull Request + CI (`unittest`) antes de publicar |

### 2.4 Complementos y contraposiciones frente a Agentic SPOT

| Aspecto | Relación | Tratamiento |
|---|---|---|
| Descubrimiento por sinónimos en el catálogo | Complementa | El catálogo publica los sinónimos gobernados por Git |
| Sugerencias automáticas (`CORTEX_SENSE`) | Complementa | Entran como `untracked_in_git` y candidatos `draft` |
| Edición directa en el catálogo como autoridad | Se contrapone frontalmente | Se detecta como deriva y se canaliza a PR; nunca se acepta en silencio |
| Fórmulas solo documentales | Se contrapone frontalmente | Rechazadas: la fórmula debe coincidir con el motor |
| SQL arbitrario para agentes | Se contrapone frontalmente | El puente genera solo `SELECT SYSTEM$...`; MCP no expone SQL |

---

## 3. Diseño formal de $\mathcal{O} = (E, R, B, S, G, V, K, C)$

La ontología neutral pasa de $(E, R, B, S, G, V)$ a **(E, R, B, S, G, V, K, C)**, con ambos conjuntos nuevos opcionales: una ontología `v2.7.0` sin ellos sigue validando sin cambios.

### 3.1 $K$ — `businessConcepts`

Cada concepto declara `kind` (`term`, `metric`, `entity`, `dimension`, `policy`), `label`, `description`, `owner` (email), `group` (debe existir en `groups`) y `lifecycleStatus`. `formula` y `exclusions` solo se admiten si `kind == "metric"`. `representation` es una unión discriminada por `targetKind`:

| `targetKind` | Campos | Invariante |
|---|---|---|
| `objectType` | `objectType` | Debe existir en `objectTypes` |
| `property` | `objectType`, `property` | Debe existir en `objectTypes.<objectType>.properties` |
| `semanticMetric` | `semanticView`, `metric` | Debe existir; si hay `formula`, coincidencia canónica con `expression` |

### 3.2 $C$ — `conceptRelationships`

Aristas dirigidas `source -> target` con `type`, `lifecycleStatus` y `rationale` opcional. `label` es obligatorio en `custom` y prohibido en los 11 tipos canónicos. Invariantes: extremos existentes y distintos, sin duplicados `(source, target, type)` (ni inversos para `equivalent_to` / `related_to`), aristas `active` solo entre conceptos `active`, roles semánticos (`applies_to` desde `policy`, `measures` desde `metric`, `classifies` desde `dimension`) y DAG estricto en `derives`, `has_part` e `is_a`.

### 3.3 Por qué se separan `links` ($R$) de `conceptRelationships` ($C$)

| Criterio | `links` ($R$) | `conceptRelationships` ($C$) |
|---|---|---|
| Naturaleza | Contrato de *join* físico-relacional | Relación epistemológica o causal |
| Extremos | `objectTypes` | `businessConcepts` |
| Evidencia | `measuredCoverage` y `temporalWindow` medidos | `rationale` gobernado y revisado por PR |
| Uso en ejecución | `traverse` de 1 salto en `ObjectQuery` | Recorrido de linaje acotado a 3 saltos |
| Riesgo si se mezclan | Joins inventados a partir de semántica | Semántica degradada a claves foráneas |

### 3.4 Eliminación de la brecha entre fórmula documental y ejecución

La fórmula de una métrica en $K$ no es texto libre: si el concepto se ancla a `semanticMetric`, `validate_ontology_invariants()` compara ambas expresiones ignorando espacios y mayúsculas y emite `FORMULA_DRIFT` ante cualquier divergencia; `SDLEngine.__init__` falla en modo *fail-closed*. En el sentido contrario, una métrica `active` sin anclaje debe derivarse (`derives` `active`) de otra métrica gobernada. En ejecución, `trace_concept_lineage` calcula los valores de las métricas ancladas a vistas mono-entidad con la misma ruta gobernada que `fetch` (RLS por `tenant_id`, enmascarado PII, *Pruning Gate*) y registra la traza en `agent_traces`.

---

## 4. Operación híbrida *Git-Upstream, Catalog-Downstream*

### 4.1 Egress: `compile_sdl_to_snowflake_sql`

Genera un plan ordenado y determinista byte a byte (misma entrada, mismo SQL; véase la sección 4.5 sobre re-ejecución), compuesto exclusivamente por sentencias escalares `SELECT SYSTEM$...;` (nunca `CALL` ni `PARSE_JSON()`):

| Paso | Sentencia | Contenido |
|---|---|---|
| 1 | `SYSTEM$CREATE_ONTOLOGY_DOMAIN` | Un dominio por grupo referenciado (`label`, `description`) |
| 2 | `SYSTEM$DRAFT_ONTOLOGY_TERM` + `SYSTEM$APPROVE_ONTOLOGY_TERM` | Término JSON canónico; solo los `active` se aprueban; los `draft` solo con `include_drafts=True` y sin aprobación |
| 3 | `SYSTEM$CREATE_ONTOLOGY_RELATIONSHIP` | Solo relaciones `active` entre nodos aprobados; `NULL` posicional en tipos estándar; `is_a` se publica como `CUSTOM` con etiqueta `'is a'` |
| 4 | `SYSTEM$CREATE_ONTOLOGY_ASSOCIATION` | `TABLE` (`DESCRIBES`), `COLUMN` con FQN de 3 partes + `dimensionName` (`DESCRIBES`), `SEMANTIC_VIEW` con `subObjectType: METRIC` (`RELATED_SEMANTIC_VIEW`) |

Defensas: todo literal se escapa (`'` -> `''`, `\` -> `\\`); cualquier carácter de control o byte nulo, en literales simples o dentro del JSON, aborta la compilación (`BridgeError`); los identificadores físicos se validan por lista blanca (`[A-Za-z_][A-Za-z0-9_$]*`) y se normalizan a mayúsculas; los nombres de dominio y término no pueden contener `.` para que el calificador `<dominio>.<término>` sea inequívoco. Las propiedades en `unbound` no generan asociación y quedan listadas en `skipped`.

### 4.2 Ingress: `reconcile_snowflake_graph_with_sdl`

Consume un JSON con la forma de `SYSTEM$GET_ONTOLOGY_GRAPH()` (`domains[]`, `terms[]`, `relationships[]`, `associations[]`), valida su forma estrictamente y clasifica:

| Clase | Severidad | Criterio |
|---|---|---|
| `in_sync` | — | Término, relación o asociación alineados con `ontology.json` |
| `definition_drift` | media | `description` o `synonyms` distintos |
| `formula_drift` | alta | Fórmula del catálogo distinta de la gobernada (o sin fórmula gobernada) |
| `orphan_representation` | alta | Asociación a tabla inexistente, columna no mapeada o en `unbound`, FQN de columna de 4 partes o métrica semántica inexistente |
| `untracked_in_git` | media | Nodos, relaciones o asociaciones creados solo en el catálogo; se exportan en `draftCandidates` como bloque `draft` |

### 4.3 Flujo para *Business Data Stewards*

1. Un *steward* o una sugerencia automática crea un término en el catálogo (`SUGGEST`).
2. El reconciliador lo clasifica como `untracked_in_git` y emite un candidato `draft` en `draftCandidates`.
3. El *steward* abre un Pull Request en Git incorporando el candidato a `examples/ontology.example.json` (u ontología del dominio), completando `owner` y `group`.
4. CI/CD ejecuta `python3 -m unittest discover -s poc -v`: esquema, invariantes anti-deriva, zero-PII y determinismo.
5. Tras la fusión y el paso a `active`, el Egress publica el término con `APPROVE` y sus relaciones y asociaciones.

### 4.4 Uso por línea de comandos

```bash
python3 -m poc.snowflake_ontology_bridge egress --semantic-view-prefix ANALYTICS.SEMANTIC --output plan.sql
python3 -m poc.snowflake_ontology_bridge reconcile --graph graph.json
```

Limitaciones conocidas: la evaluación de métricas solo cubre vistas mono-entidad con expresiones `FN(prop)` y `COUNT(*)`; las vistas multi-entidad devuelven `MULTI_ENTITY_VIEW`. El puente no se ha ejecutado contra una cuenta real; antes de hacerlo, contrástese la sección 4.5 con la documentación vigente del proveedor.

### 4.5 Alineación con el `API_CONTRACT` real de Snowflake

| Aspecto | Comportamiento del puente |
|---|---|
| Dominio del término | `SYSTEM$DRAFT_ONTOLOGY_TERM` emite `"domainName"` (etiqueta del grupo) o `"domainId"` cuando se pasa `domain_ids={grupo: id}` a `compile_sdl_to_snowflake_sql()`; nunca `"domain"` |
| Tipo del término | `"itemKind"` (`TERM`, `METRIC`, `ENTITY`, `DIMENSION`, `POLICY`); nunca `"type"`. `formula` y `exclusions` solo viajan con `itemKind = METRIC` |
| Vista semántica física | `semantic_view_map={semanticView: "VISTA"}` (o `"DB.ESQUEMA.VISTA"`) sustituye al nombre lógico en el FQN de `SEMANTIC_VIEW`; sin mapa se mantiene `prefijo.NOMBRE_LOGICO` |
| Sobre de lectura | `reconcile_snowflake_graph_with_sdl()` acepta el sobre oficial (`counts`, `error`, `errorMessage`) y el formato simplificado; `error = true` lanza `BridgeError` con el `errorMessage` |
| Términos leídos | `termId`, `name`, `itemKind`, `domainId` / `domain`, `subtitle` o `description`; si el export no trae `synonyms`, no se comparan |
| Relaciones leídas | `sourceTermId` / `targetTermId` se resuelven contra `terms[]` (un `termId` ausente es `BridgeError`); `relationshipType` y `label` |
| Asociaciones leídas | Filas planas (`termId`, `objectType`, `fqn`, `objectName`, `dimensionName`, `subObjectType`, `subObjectName`, `associationRole`, `validity`); `validity` `STALE` o `TARGET_MISSING` se clasifica como `orphan_representation`; `subObjectType` forma parte de la identidad de `SEMANTIC_VIEW` |
| Límite de 270 caracteres | Snowflake trunca `description` a 270 caracteres: el Egress lo avisa en `warnings` (`DESCRIPTION_TRUNCATED_BY_SNOWFLAKE`) y el Ingress no lo reporta como deriva si el texto leído coincide con el prefijo truncado |
| Ciclo de vida | Solo se esperan en Snowflake los conceptos y relaciones `active` de Git; un `draft` o `deprecated` publicado es `definition_drift` con `field = lifecycleStatus`, nunca `in_sync` |
| Candidatos `draft` | `draftCandidates` se sanea: sin sinónimos vacíos ni colisionantes; un candidato que viole el esquema o los invariantes (rol, ciclo, colisión de etiqueta) se descarta y queda en `draftCandidates.rejected` |
| Re-ejecución | El plan es de aprovisionamiento inicial y determinista byte a byte, pero **no es idempotente al re-ejecutarse directamente** sobre una cuenta ya aprovisionada: `SYSTEM$CREATE_ONTOLOGY_RELATIONSHIP` y `SYSTEM$DRAFT_ONTOLOGY_TERM` vuelven a crear; las actualizaciones usan la familia `DRAFT_*_UPDATE` |
