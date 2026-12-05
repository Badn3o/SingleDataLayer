# 05 · Manual de Operación Continua (SRE de Datos y Agentes)

**Autor:** David Sanz  
**Documento:** Manual de Operación · Serie *Single Data Layer (SDL)*

---

## 1. Mantenimiento Autónomo del Sustrato (*Table Health*)

El tráfico continuo de agentes, las trazas y las ramas WAP generan fragmentación física (*small files*) y crecimiento de metadatos. El *Control Plane* programa de forma autónoma los procedimientos definidos en [`sql/02-wap-and-maintenance.sql`](../sql/02-wap-and-maintenance.sql):

| Procedimiento Iceberg | Frecuencia / Disparador | Parámetros clave | Propósito |
|---|---|---|---|
| `rewrite_data_files` | Cuando $>25\%$ de ficheros en partición activa $<64\text{ MB}$ | `target-file-size-bytes = 268435456`, `zorder(tenant_id, ...)` | Eliminar *small files* y optimizar *data skipping*. |
| `rewrite_manifests` | Diario en tablas de alta frecuencia de *commits* | — | Acelerar la planificación de consultas. |
| `expire_snapshots` | Diario | `older_than` (30d negocio / 7d trazas), `retain_last => 10` | Limitar metadatos respetando **Tags** regulatorios. |
| `remove_orphan_files` | Semanal | `older_than >= now() - 72h` | Liberar almacenamiento huérfano sin afectar lecturas activas. |

---

## 2. SLIs, SLOs y Ciclo de Vida Operativo de Entidades

- **Frescura por entidad:** $\Delta t = t_{\text{ahora}} - \max(\text{freshnessColumn}) \le \text{freshnessSlaMinutes}$.
- **Latencia de consulta gobernada:** $p_{95} \le 2\text{ s}$ (lectura operacional por entidad con caché caliente); $p_{95} \le 10\text{ s}$ (agregaciones sobre ventanas amplias).
- **Crecimiento de trazas (`agent_traces`):** compresión `zstd` y retención de 7 días de *snapshots* / 90 días en caliente.

```mermaid
stateDiagram-v2
    [*] --> healthy : Validación CI/CD y frescura dentro de SLA
    healthy --> degraded : Caída de frescura > SLA o Schema Drift en binding
    degraded --> healthy : Corrección validada en rama WAP y fast_forward
    healthy --> deprecated : Cambio MINOR con sunsetDate >= 30d
    deprecated --> [*] : Retirada controlada en versión MAJOR
```

---

## 3. Modelo FinOps y Control de Costes Agénticos

Cada span en `sdl.governance.agent_traces` atribuye el coste real por `actor_id` y `module_scope`:

$$C(q) = \left(1 - \mathbb{I}_{\text{cache}}\right) \cdot \left(\alpha \cdot \text{GB\_scanned}(q) + \beta \cdot \text{CPU\_sec}(q)\right)$$

### Guardrails en el *Governed Query Path*
1. ***Pre-execution Pruning Gate* (`-32005`):** Rechaza toda `ObjectQuery` sin `window` o filtro sobre columna particionada si la tabla supera $10\text{ GB}$.
2. ***Token Bucket* por `actor_id` (`-32003`):** Límite de peticiones/minuto y techo diario de `bytes_scanned`.
3. ***Circuit Breaker* Anti-Bucle:** Si un agente repite $\ge K$ veces el mismo `sdl.query_hash` en $T$ segundos o supera el $50\%$ de errores `-32602`/`-32004`, suspende su credencial temporalmente y emite alerta SRE.

---

## 4. Runbooks de Respuesta a Incidentes

### Incidente A · Caída de Frescura o *Schema Drift* en Origen
1. **Detección:** `sdl_check_freshness` supera `freshnessSlaMinutes` o falla el contrato de ingesta.
2. **Contención:** El *Control Plane* cambia la entidad afectada a `status: "degraded"` en `ontology://catalog` (aislando el fallo sin detener el resto de dominios).
3. **Resolución:** Actualizar el *binding* o transformación en rama WAP, validar y promocionar con `fast_forward` antes de restaurar `healthy`.

### Incidente B · Degradación de Latencia o Abuso Agéntico
1. **Diagnóstico:** Consultar `sdl.governance.agent_traces` agrupando por `actor_id`, `sdl_query_hash` y `sdl_latency_ms`.
2. **Mitigación:** Si hay bucle de agente, activar bloqueo/cuota; si hay fragmentación física, ejecutar `rewrite_data_files` con `zorder` sobre las columnas de filtro dominantes.

### Incidente C · Proliferación de Ramas Huérfanas (*Branch Sprawl*)
1. **Prevención:** Toda rama WAP se crea con `RETAIN 2 DAYS` obligatorio.
2. **Limpieza:** Auditoría diaria de referencias en el catálogo para purgar ramas expiradas no promocionadas y notificar a su propietario.

---

## 5. Continuidad de Negocio y Recuperación ante Desastres (BCP / DR)

- **RPO $\le 15\text{ min}$:** Replicación asíncrona de metadatos y ficheros Parquet de Iceberg hacia almacenamiento secundario multi-región.
- **RTO $\le 30\text{ min}$:** La ontología ($\mathcal{O}$), los contratos y los esquemas residen en Git, por lo que el *Plano de Control* y los servidores MCP son reconstruibles de forma determinista en minutos.
