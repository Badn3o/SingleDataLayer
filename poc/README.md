# Single Data Layer (SDL) — PoC Ejecutable Local y Servidor MCP

**Autor:** David Sanz

Implementación de referencia autocontenida en Python (requiere únicamente `jsonschema` Draft 2020-12 y librería estándar) para verificar extremo a extremo la arquitectura **Single Data Layer (SDL)**:

1. **Validación de Ontología (`Ontology-as-Code`)** frente a [`../schemas/ontology.schema.json`](../schemas/ontology.schema.json) (incluyendo SCD Tipo 2, vistas semánticas multi-entidad y referencias documentales RAG).
2. **Camino de Consulta Gobernado (`poc/sdl_engine.py`):** lista blanca estricta, inyección determinista de RLS (`tenantId`), travesía acotada 1-hop (`traverse`), *Pruning Gate* en tablas masivas y enmascaramiento PII en servidor (`redact`, `partial`, `hash`).
3. ***Snapshot Pinning* y SLA de Frescura:** reproducibilidad determinista (SHA-256 idéntico) tras nuevos *commits* y degradación aislada (*Scoped Fail-Closed*) cuando expira `freshnessSlaMinutes`.
4. **Patrón WAP (*Write-Audit-Publish*):** aislamiento de escrituras en rama y bloqueo en puerta de auditoría ante claves primarias nulas o duplicadas.
5. **Explotación Masiva ML / Data Science (`BatchExportQuery`):** flujo columnar paginado sin el límite interactivo de 10.000 filas, con `snapshotId` obligatorio, seudonimización HMAC determinista y presupuesto FinOps (`maxBytesScanned`).
6. **Servidor MCP JSON-RPC 2.0 Ejecutable (`poc/mcp_server.py`):** expone `initialize`, `resources/list`, `resources/read` (`ontology://catalog`, `ontology://standards`), `tools/list` y `tools/call` (`sdl_query_objects`, `sdl_check_freshness`), validando contratos contra [`../schemas/mcp-tools.json`](../schemas/mcp-tools.json) y aplicando códigos de error gobernados (`-32601`, `-32602`, `-32001`..`-32005`).

## Ejecución de la Batería de Pruebas

Desde la raíz del repositorio:

```bash
python -m unittest discover -s poc -v
```

## Ejecución del Servidor MCP (stdio JSON-RPC 2.0)

Desde la raíz del repositorio:

```bash
python -m poc.mcp_server --tenant-id tenant-a --actor-id agent-demo
```

Ejemplo de llamada directa por tubería estándar:

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"sdl_check_freshness","arguments":{"objectType":"Order"}}}' | python -m poc.mcp_server
```
