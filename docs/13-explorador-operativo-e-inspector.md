# 13 · Explorador Interactivo `file://` *(Alpha)*, Inspector *In-Process* e Invariantes Semánticos

**Autor:** David Sanz  
**Documento:** Verificación Imperativa, Simulación de Gobierno y Exploración Interactiva sin Red · Serie *Single Data Layer (SDL)*

> **Aviso de madurez (v2.6.0):** El visualizador interactivo HTML (`poc/ontology_explorer.py` / `sdl-ontology-explorer.html`) se encuentra en una **etapa muy temprana de desarrollo (*Alpha* experimental)**. Su objetivo actual es demostrar el contrato arquitectónico *Zero-Server / Zero-Row / Zero-Physical-Binding* sobre `file://`; el motor de layout visual y la ergonomía de la interfaz evolucionarán en iteraciones sucesivas.

---

## 1. Motivación: Cerrar la Brecha entre Diagramas Estáticos y Verificación Interactiva

En [`docs/12-ontologia-visible-archify.md`](12-ontologia-visible-archify.md) se estableció cómo proyectar `ontology.json` hacia diagramas estáticos de **Archify** (`erd`, `lifecycle`, `architecture`, `pr-pack`) para documentación y revisiones en Pull Requests bajo el principio de **Proyección Derivada de Solo Lectura**.

En despliegues con decenas o cientos de entidades gobernadas aparecen tres necesidades complementarias que un diagrama estático por sí solo no cubre, pero donde abrir un servidor web conectado a datos reales introduciría riesgos severos (*DNS rebinding*, *confused deputy* sobre `localhost`, agotamiento de cuotas MCP o filtración de filas/esquemas físicos):

1. **Validación imperativa de invariantes referenciales cruzados:** JSON Schema Draft 2020-12 valida estructura sintáctica, pero no puede verificar que ambos extremos de un `link` tengan el mismo tipo lógico, que el 100% de las propiedades declaradas estén particionadas de forma exacta entre `columns` y `unbound` ($\text{columns} \oplus \text{unbound}$), ni que los códigos logísticos/comerciales **GS1** (`GTIN`, `GLN`, `SSCC`) cumplan su dígito de control matemático módulo-10.
2. **Exploración topológica interactiva a escala (`>100` entidades) con Doble Lente:** *Data Stewards* y arquitectos necesitan filtrar dinámicamente por bloque funcional (`groups`), estado (`healthy` / `degraded` / `deprecated`), buscar atributos y conmutar en tiempo real entre **Lente de Negocio** y **Lente de Gobernanza/Ingeniería** sin depender de servidores Node.js ni conexiones de red.
3. **Simulación determinista *in-process* del *Governed Query Path* ($\mathcal{Q}_{\text{gov}}$):** antes de exponer una ontología a agentes MCP, los ingenieros necesitan probar en terminal cómo responden RLS, `maskingPolicy` y `PruningGate` ante distintos `ExecutionContext` sin abrir sockets locales.

---

## 2. Arquitectura de Cuatro Pilares (`v2.6`)

`Single Data Layer v2.6` resuelve estas tres necesidades preservando intacta la pureza del repositorio (**100% Python `stdlib` + `jsonschema`, cero `npm`, cero CDNs externos y cero sockets de red**):

| Pilar | Módulo de Referencia | Rol Específico en *Agentic SPOT* | Superficie de Red / Datos |
|---|---|---|---|
| **1. Invariantes Cruzados + GS1** | `poc/sdl_engine.py` | Valida integridad referencial entre `objectTypes`, `groups`, `links`, `bindings` ($\text{columns} \oplus \text{unbound}$) y `semanticViews`, más dígito módulo-10 GS1 en puertas WAP. | En memoria · Validación *Fail-Closed* |
| **2. Proyección CI/PR Zero-Binding** | `poc/archify_adapter.py` | Emite IR de Archify ocultando por defecto `catalog.namespace.table` (`redact_physical_bindings=True`) y bloqueando cualquier token físico de `bindings`. | `0` sockets · `0` filas · `0` bindings |
| **3. HTML Graph Explorer (`file://`)** | `poc/ontology_explorer.py` | Compila un único `.html` autocontenido con CSP `default-src 'none'`, grafo interactivo, doble lente (Negocio / Gobernanza), calculadora GS1 y simulador estático de políticas. | `0` sockets (`file://`) · `0` filas · `0` bindings |
| **4. Inspector CLI *In-Process*** | `poc/inspector.py` | Ejecuta `validate`, `simulate` y `export-html` invocando `SDLEngine` y `SDLMCPServer` directamente en el mismo proceso Python. | `0` sockets · Filas sintéticas efímeras |

---

## 3. Delimitación Estricta: Archify (`docs/12`) vs. HTML Ontology Explorer (`docs/13`)

Ambas herramientas son proyecciones derivadas de `ontology.json` y comparten la guardia `assert_zero_pii_or_row_leaks(..., redact_physical_bindings=True)`, pero cubren momentos distintos del flujo de trabajo:

- **Archify (`poc/archify_adapter.py`):** orientado a **documentación arquitectónica estática, auditorías DAMA y paquetes visuales de revisión en PRs (`pr-pack`)** donde el foco es comparar `baseSha..headSha` y representar planos topológicos o máquinas de estados `lifecycle`.
- **HTML Ontology Explorer (`poc/ontology_explorer.py`):** orientado a **navegación interactiva de grafos extensos por el usuario en su navegador local (`file://`)**, con búsqueda instantánea de propiedades, aislamiento de vecindario de 1 salto, conmutador en vivo *Negocio / Gobernanza* y simulador interactivo de reglas RLS/PII/Pruning sobre el esquema declarativo.

---

## 4. Invariantes Imperativos Verificados (`validate_ontology_invariants`)

Además de `schemas/ontology.schema.json`, `SDLEngine` e `inspector validate` exigen:

1. **`UNKNOWN_PRIMARY_KEY` / `UNKNOWN_RLS_PROPERTY` / `UNKNOWN_GROUP`:** toda propiedad referenciada en `primaryKey` o `rlsPolicy.tenantProperty` debe existir en `properties`, y todo `group` debe existir en `groups` cuando el mapa raíz está definido.
2. **`INVALID_SCD2_PROPERTY`:** en entidades con `temporalMode` en `{"scd_type_2", "bitemporal"}`, `validFromProperty` y `validToProperty` deben existir y ser de tipo `date` o `timestamp`, e `isCurrentProperty` (si se declara) debe ser `boolean`.
3. **`UNKNOWN_LINK_ENDPOINT` / `UNKNOWN_LINK_PROPERTY` / `LINK_TYPE_MISMATCH`:** todo vínculo en `links` debe conectar entidades y propiedades existentes cuyos tipos lógicos coincidan exactamente.
4. **Partición exhaustiva `columns` $\oplus$ `unbound` (`UNBOUND_CONFLICT` / `UNBOUND_PROPERTY`):** en cada entorno de `bindings`, toda propiedad lógica de una entidad enlazada debe estar mapeada en `columns` o declarada explícitamente en `unbound`, nunca en ambos ni omitida en silencio.
5. **Verificación Matemática GS1 Módulo-10 (`validate_gs1_identifier`):** durante `audit_and_fast_forward`, toda propiedad vinculada con `standard.system == "GS1"` (`GTIN-8/12/13/14`, `GLN-13`, `SSCC-18`) valida su dígito de control antes de promocionar la rama WAP a `main`.

---

## 5. Uso Rápido desde Línea de Comandos

```bash
# 1. Validar JSON Schema + invariantes referenciales cruzados + autodiagnóstico GS1
python -m poc.inspector validate

# 2. Simular en memoria una consulta MCP gobernada y chequeo de frescura (0 puertos de red)
python -m poc.inspector simulate --entity Order --actor-id agent-audit --tenant-id tenant-sim

# 3. Compilar el explorador interactivo autocontenido (abrible directamente con file://)
python -m poc.inspector export-html --output build/sdl-ontology-explorer.html
```
