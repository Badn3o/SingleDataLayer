# 03 · Manual de Implementación Paso a Paso

**Autor:** David Sanz  
**Documento:** Manual de Implementación · Serie *Single Data Layer (SDL)*

---

## Paso 1 · Desplegar el Sustrato Único en Apache Iceberg

1. **Namespaces por dominio funcional:** Eliminar prefijos `bronze_`, `silver_` y `gold_`, organizando por dominio (`sdl.commerce`, `sdl.logistics`, `sdl.governance`).
2. **Particionamiento oculto (*Hidden Partitioning*):** Usar transformaciones como `days(updated_at)` junto con `tenant_id` para evitar que los consumidores conozcan particiones físicas.
3. **Propiedades obligatorias:** Activar `'format-version' = '2'` (base compatible con v3), compresión `zstd`, `'write.wap.enabled' = 'true'` y tamaño objetivo de fichero de 256 MB.

Ver el script completo en [`sql/01-iceberg-ddl.sql`](../sql/01-iceberg-ddl.sql).

---

## Paso 2 · Compilar y Validar la Ontología (*Scoped Fail-Closed*)

Implementar un compilador de arranque (`compileConnectorMapping`) que:
1. Valide `ontology.json` contra [`schemas/ontology.schema.json`](../schemas/ontology.schema.json).
2. Verifique integridad referencial: todo `source`/`target` de `links` debe existir en `objectTypes`, y toda columna de `bindings` debe corresponder a una propiedad declarada.
3. **Política *Scoped Fail-Closed*:** Si falla la validación global del esquema al arrancar, el servicio aborta. Si en tiempo de ejecución falla el *binding* o frescura de una entidad concreta, **solo esa entidad** pasa a `status: "degraded"` sin derribar el plano de consulta de otros dominios.

---

## Paso 3 · Implementar el *Governed Query Path*

Al recibir `fetch(query, ctx)` en [`contracts/connector.ts`](../contracts/connector.ts):
1. **Lista blanca estricta:** Rechazar (`BAD_REQUEST`) cualquier `objectType`, propiedad o enlace ausente del mapa compilado.
2. **RLS/CLS Determinista:** Si la entidad define `rlsPolicy.required = true`, el traductor inyecta automáticamente `tenant_id = ctx.tenantId` en el predicado antes de generar la consulta física, independientemente de los filtros enviados por el cliente o agente.
3. **Parámetros enlazados y PII Masking:** Todo valor de filtro se envía parametrizado. Antes de serializar `ObjectSet`, se aplica `maskingPolicy` (`redact`, `hash`, `partial`) sobre columnas `pii` según `ctx.userPermissions` y se registra en `piiColumnsMasked`.
4. **Sanitización y caché:** Redactar credenciales/rutas en cualquier error y cachear respuestas por `(query_hash, snapshot_id, tenant_id, permission_scope)`.

---

## Paso 4 · Exponer el Servidor MCP (Solo Lectura por Defecto)

Montar el servidor MCP siguiendo [`schemas/mcp-tools.json`](../schemas/mcp-tools.json):
- Registrar `resources/list` y `resources/read` para `ontology://catalog` y `ontology://standards`.
- Registrar `tools/call` para `sdl_query_objects` y `sdl_check_freshness`.
- Si `sdl_query_objects` se invoca sin `snapshotId`, resolver el `snapshotId` actual de `main`, ejecutar la lectura sobre él y devolverlo en la respuesta para permitir trazabilidad posterior.
- **Prohibición expresa:** No exponer herramientas de SQL arbitrario ni introspección de tablas crudas.

---

## Paso 5 · Implementar Escrituras Aisladas mediante Patrón WAP

El patrón *Write-Audit-Publish* (WAP) permite tanto ingestas complejas como enriquecimientos agénticos sin duplicar tablas ni afectar a producción (`main`):

```mermaid
sequenceDiagram
    autonumber
    participant W as Pipeline / Agente Escritor
    participant ICE as Apache Iceberg (sdl.commerce.orders)
    participant AUD as Puerta de Calidad (Audit)
    participant PROD as Consumidores (main)

    W->>ICE: ALTER TABLE ... CREATE BRANCH wap_branch RETAIN 2 DAYS
    W->>ICE: SET spark.wap.branch = wap_branch + Write Data
    Note over PROD: main permanece intacta e invisible a cambios
    AUD->>ICE: ObjectQuery(branch='wap_branch'): PK única, nulos, volumen
    alt Calidad Aprobada
        AUD->>ICE: CALL sdl.system.fast_forward('sdl.commerce.orders', 'main', 'wap_branch')
        Note over PROD: Promoción atómica (solo metadatos, zero-copy)
    else Calidad Rechazada o Conflicto
        AUD->>W: Descarta rama o reintenta con cherrypick_snapshot
    end
```

Ver los comandos SQL ejecutables de creación de rama, validación, `fast_forward`, `cherrypick_snapshot` y `CREATE TAG` en [`sql/02-wap-and-maintenance.sql`](../sql/02-wap-and-maintenance.sql).

---

## Siguiente paso
Continúa con el [Manual de Verificación y Evaluación](04-manual-de-verificacion.md) para validar la implementación.
