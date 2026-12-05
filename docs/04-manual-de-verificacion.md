# 04 · Manual de Verificación, Pruebas y Evaluación Cuantitativa

**Autor:** David Sanz  
**Documento:** Manual de Verificación · Serie *Single Data Layer (SDL)*

---

## 1. Matriz de Verificación en Cinco Niveles

Una arquitectura SDL requiere validación automatizada continua en CI/CD y preproducción antes de exponer datos a aplicaciones o agentes autónomos:

| Nivel | Qué se verifica | Método de prueba | Criterio de aceptación (Pass/Fail) |
|---|---|---|---|
| **1. Integridad Ontológica** | Esquema JSON, unicidad de `primaryKey` en datos reales, cobertura empírica de `links`, validez de estándares. | `jsonschema` (Draft 2020-12) contra [`schemas/ontology.schema.json`](../schemas/ontology.schema.json) + aserciones SQL sobre `main`. | 0 claves duplicadas; 100 % de referencias válidas; cobertura real $\ge$ `measuredCoverage`. |
| **2. Seguridad del *Governed Query Path*** | Inyección en filtros, columnas fuera de ontología, omisión de `tenantId`, fuga de columnas `pii`, credenciales en errores. | Batería adversaria sobre `DataConnector.fetch()` y `sdl_query_objects`. | 100 % de rechazos con `-32602` / `-32001` / `-32002`; PII enmascarada; 0 secretos en logs. |
| **3. Determinismo (*Snapshot Pinning*)** | Repetibilidad exacta tras nuevas ingestas en `main`. | Ejecutar misma `ObjectQuery` con `snapshotId` fijo antes y después de un `fast_forward`. | Hash SHA-256 del `ObjectSet` devuelto **100 % idéntico**. |
| **4. Puertas de Calidad WAP** | Bloqueo de ingestas corruptas (PKs duplicadas, caída $>50\%$ de volumen, *schema drift*). | Ingesta sintética corrupta sobre rama WAP + ejecución de *Audit Gate*. | `fast_forward` bloqueado; `main` intacto; rama marcada en cuarentena. |
| **5. Carga y Ráfagas Agénticas** | Concurrencia de $N$ agentes, *Pruning Gate*, *Token Bucket* y *Circuit Breaker*. | Simulación de ráfagas concurrentes y bucles de error repetido. | Rechazo `-32005` sin partición; `-32003` al superar cuota; latencia p95 dentro de SLO. |

---

## 2. Marco de Evaluación Cuantitativa (Medallion vs. SDL)

Para demostrar empíricamente el retorno de migrar desde un modelo Medallion de tres capas hacia SDL, se define un protocolo de medición comparativa con línea base previa:

### 2.1. Métricas de Eficiencia y Almacenamiento
- **Factor de Amplificación de Almacenamiento ($\text{SAF}$):**
  $$\text{SAF} = \frac{\text{Bytes}_{\text{Bronze}} + \text{Bytes}_{\text{Silver}} + \text{Bytes}_{\text{Gold}}}{\text{Bytes}_{\text{SDL}}}$$
  *Objetivo:* reducción de volumen físico $\ge 2.5\times$.
- **Latencia Extremo a Extremo ($L_{e2e}$):**
  $$L_{e2e} = t_{\text{disponible\_MCP}} - t_{\text{evento\_origen}}$$
  Medido en percentiles $p_{50}$ y $p_{95}$.

### 2.2. Métricas de Resiliencia y Fiabilidad Agéntica (Test A/B)
Comparación controlada entre **Text-to-SQL directo sobre Medallion** frente a **`ObjectQuery` + MCP sobre SDL**:
1. **Tasa de consultas inválidas / alucinaciones de esquema (%):** errores sintácticos, *joins* inexistentes o métricas mal agregadas.
2. **Tasa de fuga de PII (%):** exposición de atributos sensibles (objetivo estricto: `0 %`).
3. **Tasa de reproducibilidad por `snapshot_id` (%):** consultas repetibles con resultado bit-a-bit idéntico (objetivo: `100 %`).
4. **MTTR y coste de reprocesamiento:** horas de cómputo necesarias ante un error de transformación o *schema drift*.

### 2.3. Modelo de Coste Total de Propiedad (TCO)
$$\text{TCO}_{\text{mensual}} = C_{\text{storage}} + C_{\text{ingest}} + C_{\text{reprocess}} + C_{\text{serving}} + C_{\text{ops\_hours}}$$

---

## Siguiente paso
Continúa con el [Manual de Operación](05-manual-de-operacion.md) para los procedimientos SRE, FinOps, *runbooks* y continuidad de negocio.
