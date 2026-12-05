# 08 · Manual de Migración desde Medallion (*Strangler Fig Pattern*)

**Autor:** David Sanz  
**Documento:** Manual de Migración · Serie *Single Data Layer (SDL)*

---

## 1. El Problema de la Migración en Empresas en Producción

Ninguna organización madura puede detener sus *pipelines* *Bronze → Silver → Gold* ni sus cuadros de mando para reescribir su plataforma desde cero. Siguiendo el patrón ***Strangler Fig*** descrito por Martin Fowler (2004/2024), la transición desde Medallion hacia **Single Data Layer (SDL)** debe ejecutarse de forma incremental, envolviendo el sistema legado hasta poder retirar las capas redundantes sin riesgo de negocio.

```mermaid
flowchart LR
    subgraph F0["Fase 0: Envolver (Coexistencia)"]
        G0["Tablas Gold / Silver actuales"] --> C0["DataConnector + Ontología (O)"] --> B0["BI + Agentes (MCP)"]
    end

    subgraph F1["Fase 1: Desviar Nuevas Fuentes"]
        N1["Nuevas fuentes / CDC"] --> I1["Sustrato Único Iceberg (WAP)"] --> C1["Misma Ontología (O)"]
    end

    subgraph F2["Fase 2: Estrangular Capas Redundantes"]
        R2["Reemplazo de Silver/Gold por bindings Iceberg"] --> D2["Retirada de pipelines duplicados"]
    end

    F0 --> F1 --> F2
```

---

## 2. Fases de Transición Controlada

### Fase 0 · Envoltorio Semántico (*Zero-Disruption Wrapper*)
- **Acción:** Definir la Ontología Neutral ($\mathcal{O}$) y el *Governed Query Path* ($\mathcal{Q}_{\text{gov}}$) apuntando inicialmente mediante `bindings` a las tablas *Gold* y *Silver* ya existentes en el *warehouse*.
- **Valor inmediato:** Desde la semana 1, BI y agentes de IA comparten una única semántica y control PII/RLS sin mover un solo byte de almacenamiento.

### Fase 1 · Desvío de Nuevas Fuentes al Sustrato Único
- **Acción:** Toda fuente nueva (o fuente bloqueada históricamente en *Bronze/Staging*) se ingiere directamente en Apache Iceberg usando los modelos de [06-ingesta-y-modelos-de-carga.md](06-ingesta-y-modelos-de-carga.md), actualizando únicamente el `binding` en `ontology.json`.
- **Invariante:** Los consumidores (`ObjectQuery`, `semanticViews`, MCP) no cambian ni una línea de código.

### Fase 2 · Validación de Paridad y Apagado de *Silver/Gold*
- **Acción:** Para cada dominio migrado, ejecutar pruebas de paridad en sombra (*shadow reads*) comparando los totales de las tablas *Gold* legadas frente a las `semanticViews` sobre Iceberg.
- **Criterio de corte:** Solo cuando la desviación es `0 %` durante 14 días consecutivos y se verifica la mejora en $\text{SAF}$ y $L_{e2e}$ ([04-manual-de-verificacion.md](04-manual-de-verificacion.md)), se apagan los *pipelines* *Bronze/Silver/Gold* heredados.

---

## 3. Refutación y Riesgos Reales de la Migración

1. **Objeción: *"Durante las Fases 0 y 1 se mantiene la complejidad de ambos mundos (doble mantenimiento)"*.**  
   *Respuesta honesta:* Es cierto. Si la transición se estanca indefinidamente en Fase 1, la organización suma el coste de Medallion más el del plano SDL. Por ello, cada dominio debe tener un presupuesto de migración acotado y fechas de apagado (*sunset*) de *pipelines* legados.
2. **Objeción: *"Las herramientas BI legadas dependen de columnas físicas no normalizadas o bugs históricos de Gold que el negocio asume como verdad"*.**  
   *Respuesta honesta:* En la práctica, la paridad matemática exacta suele destapar inconsistencias ocultas en *Gold*. La migración exige reconciliar con el *owner* de negocio si se preserva el cálculo histórico o se corrige explícitamente en la nueva versión de `semanticViews`.

---

## Referencias
- **Fowler, M. (2004 / 2024).** *Strangler Fig Application*. martinfowler.com.
- **Kleppmann, M. (2017).** *Designing Data-Intensive Applications*. O'Reilly Media (Cap. 10–12: *Batch, Stream Processing & Data Integration*).
- **Dehghani, Z. (2022).** *Data Mesh: Delivering Data-Driven Value at Scale*. O'Reilly Media.
