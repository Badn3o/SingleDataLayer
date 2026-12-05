# Single Data Layer (SDL) — PoC Ejecutable Local

Implementación mínima autocontenida en Python (requiere únicamente `jsonschema` y librería estándar) para verificar los cuatro pilares de la SDL en local:

1. **Validación de Ontología (`Ontology-as-Code`)** frente a `../schemas/ontology.schema.json`.
2. **Camino de Consulta Gobernado:** lista blanca estricta, inyección determinista de RLS (`tenantId`) y enmascaramiento PII en servidor.
3. ***Snapshot Pinning*:** reproducibilidad determinista (SHA-256 idéntico) tras nuevos *commits*.
4. **Patrón WAP (*Write-Audit-Publish*):** aislamiento de escrituras en rama y bloqueo en puerta de auditoría ante claves duplicadas.

## Ejecución

Desde la raíz del repositorio:

```bash
python -m unittest discover -s poc -v
```
