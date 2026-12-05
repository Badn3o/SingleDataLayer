# 10 · Modelo Operativo Federado, RACI y Catálogo de Antipatrones

**Autor:** David Sanz  
**Documento:** Modelo Operativo y Gobierno · Serie *Single Data Layer (SDL)*

---

## 1. Cómo Evitar el Cuello de Botella Centralizado

Una crítica habitual a cualquier capa semántica u ontológica centralizada es que reproduce los cuellos de botella de los antiguos equipos centrales de *Data Warehouse* (Dehghani, 2022). La SDL resuelve esta tensión mediante **Gobierno Computacional Federado sobre Git**:

- **Propiedad por dominio (`CODEOWNERS`):** Cada dominio de negocio (`commerce`, `logistics`, `finance`) es dueño de sus `objectTypes`, `bindings` y `semanticViews` mediante Pull Requests revisados por sus pares.
- **Validación automática en CI/CD:** Un equipo central de Plataforma mantiene las reglas automáticas ([`schemas/ontology.schema.json`](../schemas/ontology.schema.json), compatibilidad SemVer, pruebas de unicidad de `primaryKey` y reglas FinOps), eliminando aprobaciones manuales burocráticas.

---

## 2. Matriz RACI

| Actividad | Plataforma / SRE Datos | Dominios (Data Owners) | Seguridad / SecOps | Consumidores (BI / Agentes IA) |
|---|---|---|---|---|
| Operar catálogo Iceberg y *Control Plane* (MCP / Gateway) | **R / A** | C | C | I |
| Definir `objectTypes`, `links` y `semanticViews` | C | **R / A** | I | C |
| Clasificar PII y aprobar políticas de acceso (`sensitivity`) | C | **R** | **A** | I |
| Mantener *Table Health* (`rewrite_data_files`, *tags*) | **R / A** | I | I | I |
| Auditar trazas FinOps y responder a *Circuit Breakers* | **R** | C | **A** | I |
| Consumir vía `ObjectQuery` / MCP / `semanticViews` | I | I | I | **R** |

*(R: Responsable, A: Aprobador, C: Consultado, I: Informado)*

---

## 3. Catálogo de Antipatrones en SDL

| Antipatrón | Síntoma | Por qué ocurre | Remediación |
|---|---|---|---|
| **1. El "Gold Encubierto"** | Decenas de `semanticViews` materializadas encadenadas unas sobre otras. | Replicar mentalidad Medallion dentro de `semanticViews`. | Prohibir vistas materializadas dependientes de otras materializaciones; derivar siempre del sustrato único. |
| **2. "Un Objeto por Cada Tabla"** | `objectTypes` con 200 entidades que son cubos o tablas técnicas. | Confundir entidades operacionales con agregaciones. | Mover agregaciones a `semanticViews` ($V$). |
| **3. Bypass SQL en BI** | Analistas conectando Power BI directo a Parquet/Iceberg sin pasar por el *Gateway*. | Buscar atajos ante falta de una métrica en `semanticViews`. | Bloquear acceso IAM directo al almacenamiento de objetos; agilizar PRs de `semanticViews`. |
| **4. Ontología Ficticia** | Declarar `links` sin `measuredCoverage` o ocultar huecos de datos. | Presión por mostrar un modelo "completo" en diagramas. | Exigir evidencia empírica y lista `unbound` obligatoria. |
| **5. Rama Eterna** | Ramas WAP o de cuarentena abiertas semanas sin limpieza. | Omitir `RETAIN` TTL o alertas de *Branch Sprawl*. | Forzar TTL $\le 7\text{ días}$ y purga automática en SRE. |

---

## 4. Refutación Organizativa (Crítica de Adopción)

**Objeción:** *"Pedir a los equipos de dominio que mantengan archivos JSON/TypeScript versionados en Git, pruebas de contrato y SemVer impone una carga cognitiva excesiva en organizaciones tradicionales."*  
*Respuesta honesta:* Esta es la misma fricción documentada en implantaciones fallidas de *Data Mesh* sin madurez DevOps. Si los dominios carecen de cultura de ingeniería, la SDL debe arrancar con **plantillas automatizadas y CLI de scaffolding** operadas conjuntamente entre Plataforma y Dominio, delegando la autonomía de PRs de forma progresiva.

---

## Referencias
- **Dehghani, Z. (2022).** *Data Mesh: Delivering Data-Driven Value at Scale*. O'Reilly Media (Cap. 9–11: *Federated Computational Governance*).
- **Kleppmann, M. (2017).** *Designing Data-Intensive Applications*. O'Reilly Media.
