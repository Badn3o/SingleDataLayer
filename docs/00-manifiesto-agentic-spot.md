# 00 · Manifiesto Agentic SPOT (*Single Point of Truth*) y su Relación con SDL

**Autor:** David Sanz  
**Documento:** Manifiesto Fundacional · Serie *Single Data Layer (SDL)*

---

## 1. De *Single Source of Truth* (SSOT) a *Agentic SPOT*

En la era del *Business Intelligence* tradicional, el concepto de **Single Source of Truth (SSOT)** se reducía a una aspiración de almacenamiento: *«tener una tabla limpia en Gold donde todos los informes consulten la misma cifra»*.

Con la llegada de la **IA agéntica**, esa definición resulta insuficiente. Un agente autónomo que opera 24/7 no solo lee números: interpreta conceptos, encadena decisiones, respeta permisos por usuario y debe ser auditable semanas después. Si el significado vive en *prompts*, los datos en tablas *Gold*, los permisos en scripts aislados y los documentos en un índice vectorial paralelo, **no existe un único punto de verdad**: el agente alucina, contradice a los cuadros de mando y expone datos sensibles.

**Agentic SPOT (*Single Point of Truth*)** redefine el concepto como la convergencia de **cuatro verdades inseparables en un único punto de resolución**:

1. **Verdad de Estado (Dato):** qué versión inmutable existía en ese instante (*Snapshot Pinning*).
2. **Verdad Semántica (Significado):** qué es cada entidad, qué cobertura real tienen sus vínculos y cómo se calcula cada métrica (*Ontología Neutral* + `semanticViews`).
3. **Verdad de Gobierno (Permiso):** qué puede ver o hacer cada actor humano o agéntico (*Governed Query Path*, RLS/CLS, PII masking, cuotas FinOps).
4. **Verdad Operativa (Fiabilidad):** si una entidad está `healthy` o `degraded` respecto a su SLA de frescura y qué rastro deja cada consulta (*OpenTelemetry GenAI*).

---

## 2. ¿Cómo Encaja e Interfiere *Agentic SPOT* con *Single Data Layer* (SDL)?

La relación entre ambos conceptos es de **paradigma frente a arquitectura**:
- **Agentic SPOT** es el **principio rector** (el *qué*: garantizar un único punto de verdad semántico, transaccional y de gobierno para humanos, BI y agentes).
- **Single Data Layer (SDL)** es la **arquitectura de ingeniería** (el *cómo*: sustrato único Iceberg + Ontología Neutral + `ObjectQuery` + MCP + WAP).

```mermaid
flowchart TB
    SPOT["PRINCIPIO: Agentic SPOT\n(Verdad Única: Estado · Semántica · Gobierno · Fiabilidad)"]
    SDL["ARQUITECTURA: Single Data Layer (SDL)\n(Iceberg Único · Ontología · ObjectQuery · MCP · WAP)"]
    CONS["Consumidores Unificados\n(BI Tradicional · Apps · Agentes IA)"]

    SPOT -- "Impone invariantes sobre" --> SDL
    SDL -- "Materializa en producción" --> SPOT
    SDL --> CONS
```

### Dónde *Agentic SPOT* SÍ interfiere (impone restricciones estrictas) sobre SDL

Lejos de ser un mero eslogan, adoptar **Agentic SPOT** introduce **tres exigencias concretas** sobre cómo se diseña y opera la SDL:

1. **Prohibición de lógica paralela en BI o en *prompts*:**  
   Aunque SDL unifique los datos en Iceberg, si un equipo define una fórmula de negocio en DAX/LookML o la inyecta en el *system prompt* de un agente, **se rompe el SPOT**. Toda definición de métrica o regla debe residir exclusivamente en `ontology.json` / `semanticViews`.
2. **Sometimiento de fuentes federadas y RAG externo al mismo contrato:**  
   SDL permite conectores federados virtuales ([06-ingesta-y-modelos-de-carga.md](06-ingesta-y-modelos-de-carga.md)) e índices vectoriales externos ([09-datos-no-estructurados-y-rag.md](09-datos-no-estructurados-y-rag.md)). **SPOT exige que ningún consumidor acceda a ellos fuera del *Governed Query Path***: aunque el dato físico resida fuera de Iceberg, el punto de resolución, RLS, PII y trazabilidad debe seguir siendo único.
3. **Exigencia de alta disponibilidad sin convertirse en SPOF:**  
   Al centralizar la resolución semántica y de seguridad en un único punto lógico, cualquier caída del plano de gobierno paralizaría tanto a BI como a los agentes. Esto obliga a que en SDL el plano de consulta sea *stateless*, replicable horizontalmente y opere bajo ***Scoped Fail-Closed*** (una entidad `degraded` no tumba el resto del sistema).

---

## 3. Blindaje frente a Tres Objeciones Clásicas

| Objeción | Respuesta arquitectónica |
|---|---|
| **1. *"¿SPOT = SPOF (Single Point of Failure)?"*** | **No.** SPOT es un **punto único lógico de contrato**, no un servidor monolítico. El sustrato Iceberg es distribuido, la ontología está en Git y los servidores MCP/*Gateways* BI son *stateless* y escalables. |
| **2. *"¿Contradice a Data Mesh?"*** | **No.** Funciona como el **DNS**: la propiedad y evolución de cada dominio es federada en Git (`CODEOWNERS`), pero la resolución en tiempo de ejecución es única y coherente. |
| **3. *"Con RAG vectorial y federación, el dato no está en un solo sitio"*** | **SPOT no exige un único disco duro**, sino un **único punto de resolución y gobierno** que orquesta datos tabulares, federados y documentales bajo una misma ontología. |
