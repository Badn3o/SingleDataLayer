# 09 · Datos No Estructurados, Vectoriales y RAG Gobernado

**Autor:** David Sanz  
**Documento:** Manual Multimodal y RAG · Serie *Single Data Layer (SDL)*

---

## 1. El Límite Tabular y la Necesidad Multimodal

Las organizaciones no operan solo con filas y columnas. Un agente autónomo que analiza una incidencia sobre un `Order` o `Shipment` necesita consultar también **documentos PDF, contratos, albaranes, correos o notas de soporte**. Si el sistema RAG (*Retrieval-Augmented Generation*, Lewis et al., 2020) indexa esos documentos en una base vectorial paralela sin gobierno ontológico, aparecen dos fallos graves:
1. **Desconexión de identidad:** El índice vectorial no sabe a qué `orderId` o `tenantId` pertenece un fragmento (*chunk*).
2. **Fuga de seguridad en contexto:** El *retriever* recupera fragmentos confidenciales o de otro *tenant* e introduce PII directamente en el *prompt* del LLM.

---

## 2. Integración en la Ontología Neutral ($\mathcal{O}$)

La SDL extiende los tipos de propiedad y vínculos para incorporar referencias documentales y vectoriales sin romper el *Governed Query Path*:

```mermaid
flowchart LR
    Q["Agente IA (MCP)"] --> GOV["Governed Query Path\n(RLS tenantId + PII Filter)"]
    GOV --> TAB["Iceberg Tabular\n(Order · Shipment)"]
    GOV --> DOC["Almacén Documental / Índice Vectorial\n(Chunks + Metadata tenant_id, sensitivity)"]
    TAB -- "documentRef / entityId" --> DOC
    GOV -- "Solo chunks autorizados" --> CTX["Contexto Seguro del LLM"]
```

### Reglas de Diseño para RAG Gobernado en SDL
1. **Metadatos obligatorios por *chunk*:** Cada fragmento vectorizado debe almacenar `tenant_id`, `object_type`, `entity_id`, `sensitivity` y `snapshot_id` (o versión del documento).
2. **Filtrado *Pre-Retrieval* (Nunca *Post-Retrieval*):** El predicado RLS (`tenant_id = ctx.tenantId`) y el nivel de sensibilidad máximo permitido para `ctx.userPermissions` se aplican **dentro de la consulta vectorial**, antes de puntuar o devolver fragmentos.
3. **Búsqueda Híbrida Declarativa:** Exponer una herramienta MCP complementaria (`sdl_search_documents`) que combine filtros estructurados de la ontología (`objectType`, `entityId`, `window`) con similitud semántica/BM25.

---

## 3. Refutación y Compromisos Técnicos

1. **Objeción: *"Los almacenes vectoriales externos rompen la promesa de una única capa física y de Snapshot Pinning nativo"*.**  
   *Respuesta honesta:* Es una limitación real del ecosistema actual. Mientras los motores Iceberg consolidan soporte nativo de tipos vectoriales e índices ANN, el índice vectorial actúa como una **proyección derivada** (igual que las `semanticViews` materializadas), indexada por `document_version` / `snapshot_id` para mantener trazabilidad.
2. **Objeción: *"El derecho al olvido (GDPR) exige recalcular o purgar embeddings"*.**  
   *Mitigación:* Todo *chunk* vinculado a un `entity_id` hereda su política de retención; al ejecutarse una purga en la entidad padre, un evento asíncrono elimina los *chunks* asociados por `entity_id`.

---

## Referencias
- **Lewis, P., Perez, E., Piktus, A., et al. (2020).** *Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks*. Advances in Neural Information Processing Systems (NeurIPS 2020).
- **Apache Software Foundation.** *Apache Iceberg Specification v3 (Variant Type & Row-Level Lineage)*. https://iceberg.apache.org/spec/
