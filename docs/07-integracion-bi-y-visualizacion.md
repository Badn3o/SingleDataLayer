# 07 · Manual de Integración con BI Tradicional y Visualización

**Autor:** David Sanz  
**Documento:** Manual de BI y Visualización · Serie *Single Data Layer (SDL)*

---

## 1. El Problema: ¿Dónde Encajan Power BI, Tableau, Looker o Superset en SDL?

Una duda recurrente al abandonar el modelo Medallion es: *«Si eliminamos la capa Gold física, ¿a qué se conectan Power BI, Tableau, Looker, Apache Superset o nuestras aplicaciones web?»*

Si conectamos estas herramientas directamente a los ficheros Parquet o a las tablas base del sustrato único mediante SQL libre, **destruimos la arquitectura SDL**:
1. **Fuga de semántica:** cada analista reescribe en DAX, LookML o SQL su propia definición de "ingreso neto" o "entrega a tiempo", generando métricas contradictorias entre el *dashboard* ejecutivo y las respuestas de los agentes de IA.
2. **Evasión de seguridad y PII:** el BI tradicional podría leer columnas sensibles (`pii`) o saltarse el aislamiento multi-tenant (RLS).
3. **Extracciones descontroladas (*Import Mode*):** descargar millones de filas en ficheros locales (`.pbix`, `.hyper`) crea copias opacas sin frescura ni trazabilidad.

**Principio rector en SDL:** *Las herramientas de BI tradicional y visualización son consumidores de primer orden del **Camino de Consulta Gobernado ($\mathcal{Q}_{\text{gov}}$)**, exactamente igual que los agentes de IA. Comparten la misma Ontología ($\mathcal{O}$) y las mismas Vistas Semánticas ($V$), variando únicamente el protocolo de transporte.*

```mermaid
flowchart TB
    subgraph Clients["Consumidores de Explotación"]
        BI["BI Tradicional\n(Power BI · Tableau · Superset · Looker)"]
        APP["Aplicaciones Web / Lentes Operativas"]
        AGT["Agentes de IA Autónomos"]
    end

    subgraph Transports["Adaptadores de Protocolo"]
        GW["BI Semantic Gateway\n(Arrow Flight SQL · Postgres Wire)"]
        API["REST / GraphQL Declarativo"]
        MCP["Servidor MCP (JSON-RPC 2.0)"]
    end

    subgraph Core["Núcleo Único de Gobierno (Q_gov + O)"]
        GOV["Governed Query Path: RBAC · RLS/CLS · PII Masking · FinOps"]
        ONT["Ontología Neutral (E, R, B, S, G, V)"]
        CACHE["Caché / Materializaciones Selectivas (semanticViews)"]
    end

    subgraph Storage["Sustrato Físico Único"]
        ICE["Apache Iceberg (main / Tags)"]
    end

    BI --> GW --> GOV
    APP --> API --> GOV
    AGT --> MCP --> GOV
    GOV <--> ONT
    GOV <--> CACHE
    GOV --> ICE
    CACHE --> ICE
```

---

## 2. Tres Patrones de Integración para Herramientas de Visualización

### Patrón 1 · *Headless Semantic Gateway* (DirectQuery Gobernado)
- **Cómo funciona:** Se despliega un *gateway* compatible con **Arrow Flight SQL** o **Postgres Wire Protocol** (por ejemplo, sobre Trino, DuckDB o un proxy ligero) conectado al `Governed Query Path`.
- **Qué ve la herramienta BI:** Power BI, Tableau o Superset no ven las tablas físicas ni columnas crudas; ven únicamente el catálogo de **`semanticViews`** ($V$) y las proyecciones autorizadas de **`objectTypes`** ($E$) sin columnas PII sin enmascarar (ver [`sql/03-streaming-cdc-and-bi-views.sql`](../sql/03-streaming-cdc-and-bi-views.sql)).
- **Garantía:** Cualquier consulta SQL/DAX emitida por el *dashboard* hereda automáticamente el predicado RLS (`tenant_id`), la caché por `(query_hash, snapshot_id)` y el registro en `sdl.governance.agent_traces` (`actor_type = 'human'`).

### Patrón 2 · Materializaciones Selectivas para Latencia Sub-Segundo
- **El reto:** Un cuadro de mando ejecutivo con 20 visualizaciones simultáneas sobre decenas de millones de filas exige respuestas $<1\text{ s}$, algo difícil si cada gráfico agrega al vuelo.
- **Cómo se resuelve sin volver a Medallion:** Las `semanticViews` definidas en la ontología admiten `materialized: true` y `refreshSlaMinutes` (ver [`schemas/ontology.schema.json`](../schemas/ontology.schema.json)).
- **Diferencia crítica frente a *Gold*:**
  - Son **proyecciones efímeras y regenerables** declaradas dentro de la ontología, no tablas maestras de negocio independientes.
  - Si se elimina la materialización, la `semanticView` sigue funcionando exactamente igual sobre el sustrato único (solo cambia la latencia).

### Patrón 3 · Gobierno Estricto del Modo *Import / Extract*
Muchas herramientas BI requieren modo *Import* para cálculos complejos en memoria. En lugar de prohibirlo o dejarlo sin control, el archivo [`schemas/bi-gateway.json`](../schemas/bi-gateway.json) impone cuatro reglas (`extractPolicy`):
1. `allowRawTableExtract: false` — Prohibido extraer tablas crudas del catálogo Iceberg.
2. `requireSemanticViewOrObjectQuery: true` — Toda extracción debe originarse en una `semanticView` o `ObjectQuery` gobernada (con PII ya enmascarada y RLS aplicado).
3. `requireSnapshotPinning: true` — Cada extracción registra el `snapshotId` (o `Tag` mensual) del que procede, garantizando trazabilidad ante auditorías financieras.
4. `maxExtractRows` — Tope explícito de filas por extracción (ej. `500.000`) para evitar volcados masivos no autorizados.

---

## 3. Comparativa: BI en Medallion vs. BI en *Single Data Layer*

| Aspecto | BI sobre Medallion (*Gold*) | BI sobre *Single Data Layer* |
|---|---|---|
| **Fuente de verdad** | Tablas *Gold* + lógica duplicada en DAX/LookML/Tableau | **Única:** Ontología ($\mathcal{O}$) y `semanticViews` ($V$) |
| **Consistencia entre BI e IA** | Baja (el dashboard dice un número, el agente calcula otro) | **100 % consistente** (ambos ejecutan sobre el mismo núcleo) |
| **Seguridad RLS / PII** | Debe reconfigurarse en cada herramienta BI | **Centralizada** en el *Governed Query Path* |
| **Time-to-Market de un nuevo KPI** | Requiere modificar pipelines *Bronze → Silver → Gold* | Añadir/actualizar `semanticView` en Git + validación CI/CD |

---

## 4. Checklist de Despliegue para Equipos de Visualización

1. **Configurar el *Gateway*:** Definir cada endpoint en [`schemas/bi-gateway.json`](../schemas/bi-gateway.json) con `enforceRls: true`, `maskPiiByDefault: true`, `cacheTtlSeconds` y `maxConcurrentQueries`.
2. **Publicar vistas semánticas:** Exponer únicamente vistas agregadas ($V$) o entidades con `status: "healthy"` en el esquema SQL del *gateway*.
3. **Activar observabilidad unificada:** Verificar que las consultas humanas de BI aparecen en `sdl.governance.agent_traces` junto a las agénticas, permitiendo atribución FinOps completa por departamento o *dashboard*.
