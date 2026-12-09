# Single Data Layer (SDL) — PoC Ejecutable Local, Servidor MCP y Compilador Archify IR

**Autor:** David Sanz

Implementación de referencia autocontenida en Python (requiere únicamente `jsonschema` Draft 2020-12 y librería estándar) para verificar extremo a extremo la arquitectura **Single Data Layer (SDL)**:

1. **Validación de Ontología (`Ontology-as-Code`)** frente a [`../schemas/ontology.schema.json`](../schemas/ontology.schema.json) (incluyendo SCD Tipo 2, vistas semánticas multi-entidad y referencias documentales RAG).
2. **Camino de Consulta Gobernado (`poc/sdl_engine.py`):** lista blanca estricta, inyección determinista de RLS (`tenantId`), travesía acotada 1-hop (`traverse`), *Pruning Gate* en tablas masivas y enmascaramiento PII en servidor (`redact`, `partial`, `hash`).
3. ***Snapshot Pinning* y SLA de Frescura:** reproducibilidad determinista (SHA-256 idéntico) tras nuevos *commits* y degradación aislada (*Scoped Fail-Closed*) cuando expira `freshnessSlaMinutes`.
4. **Patrón WAP (*Write-Audit-Publish*):** aislamiento de escrituras en rama y bloqueo en puerta de auditoría ante claves primarias nulas o duplicadas.
5. **Explotación Masiva ML / Data Science (`BatchExportQuery`):** flujo columnar paginado sin el límite interactivo de 10.000 filas, con `snapshotId` obligatorio, seudonimización HMAC determinista y presupuesto FinOps (`maxBytesScanned`).
6. **Servidor MCP JSON-RPC 2.0 Ejecutable (`poc/mcp_server.py`):** expone `initialize`, `resources/list`, `resources/read` (`ontology://catalog`, `ontology://standards`), `tools/list` y `tools/call` (`sdl_query_objects`, `sdl_check_freshness`), validando contratos contra [`../schemas/mcp-tools.json`](../schemas/mcp-tools.json) y aplicando códigos de error gobernados (`-32601`, `-32602`, `-32001`..`-32005`).
7. **Proyección Derivada de Solo Lectura hacia Archify (`poc/archify_adapter.py`):** compila automáticamente [`../examples/ontology.example.json`](../examples/ontology.example.json) en representaciones intermedias (IR) válidas de Archify (`generate_erd_ir()`, `generate_lifecycle_ir()` v3 y `generate_architecture_ir()`), proyectando exclusivamente metadatos estructurales, políticas `sensitivity`/`maskingPolicy`, índices RAG `preRetrievalRls`, estados operativos y `measuredCoverage`, con guardia estricta *Zero-PII / Zero-Row* (véase [`../docs/12-ontologia-visible-archify.md`](../docs/12-ontologia-visible-archify.md)).

## Ejecución de la Batería de Pruebas

Desde la raíz del repositorio:

```bash
python -m unittest discover -s poc -v
```

*(Opcional: definir `ARCHIFY_SCHEMAS_DIR` apuntando al directorio `schemas/` de Archify para forzar la validación Draft 2020-12 contra `erd.schema.json`, `lifecycle.schema.json`, `architecture.schema.json` y `common.schema.json` en entornos de integración continua).*

## Ejecución del Servidor MCP (stdio JSON-RPC 2.0)

Desde la raíz del repositorio:

```bash
python -m poc.mcp_server --tenant-id tenant-a --actor-id agent-demo
```

Ejemplo de llamada directa por tubería estándar:

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"sdl_check_freshness","arguments":{"objectType":"Order"}}}' | python -m poc.mcp_server
```

## Compilación de Artefactos IR de Solo Lectura para Archify

Desde la raíz del repositorio:

```bash
python -m poc.archify_adapter --diagram erd
python -m poc.archify_adapter --diagram lifecycle
python -m poc.archify_adapter --diagram all --out-dir build/archify-ir
```

## Inspector CLI *In-Process* y Explorador Interactivo `file://` (v2.6 · Visualizador en etapa temprana / Alpha)

> **Nota sobre estado de madurez:** El visualizador HTML interactivo (`poc/ontology_explorer.py`) se publica en **etapa muy temprana (*Alpha* experimental)** como prototipo funcional de exploración local sin red; la interfaz gráfica y el layout del grafo evolucionarán en próximas versiones.

Desde la raíz del repositorio (cero servidores HTTP, cero dependencias `npm`):

```bash
python -m poc.inspector validate
python -m poc.inspector simulate --entity Order --actor-id agent-demo --tenant-id tenant-sim
python -m poc.inspector export-html --output build/sdl-ontology-explorer.html
```

