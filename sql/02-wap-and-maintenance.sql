-- =============================================================================
-- Single Data Layer (SDL) — WAP Pattern, Tagging & Autonomous Maintenance
-- Author: David Sanz
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. WRITE-AUDIT-PUBLISH (WAP) SOBRE RAMAS ICEBERG
-- -----------------------------------------------------------------------------

-- Paso A (Write): Crear rama aislada con TTL obligatorio de 2 días
ALTER TABLE sdl.commerce.orders
  CREATE BRANCH IF NOT EXISTS agent_enrichment_20261205 RETAIN 2 DAYS;

-- Apuntar la sesión de escritura a la rama aislada (main no se ve afectada)
SET spark.wap.branch = agent_enrichment_20261205;

-- Paso B (Audit): Ejecutar validaciones de calidad sobre la rama aislada
-- (Unicidad de PK, tasa de nulos, volumen y freshness)
SELECT COUNT(*) AS total, COUNT(DISTINCT order_id) AS unique_pks
FROM sdl.commerce.orders VERSION AS OF 'agent_enrichment_20261205';

-- Paso C (Publish): Promoción atómica sin copia de datos
CALL sdl.system.fast_forward(
  table => 'sdl.commerce.orders',
  branch => 'main',
  to => 'agent_enrichment_20261205'
);

-- Alternativa ante avance concurrente de main (múltiples escritores):
-- CALL sdl.system.cherrypick_snapshot('sdl.commerce.orders', <snapshot_id_rama>);

-- -----------------------------------------------------------------------------
-- 2. INMUTABILIDAD DE LARGO PLAZO MEDIANTE TAGS
-- -----------------------------------------------------------------------------
ALTER TABLE sdl.commerce.orders
  CREATE TAG IF NOT EXISTS audit_2026_q4 RETAIN 365 DAYS;

-- -----------------------------------------------------------------------------
-- 3. PROCEDIMIENTOS DE MANTENIMIENTO AUTÓNOMO (TABLE HEALTH)
-- -----------------------------------------------------------------------------

-- Compactación de small files (objetivo: 256 MB)
CALL sdl.system.rewrite_data_files(
  table => 'sdl.commerce.orders',
  strategy => 'sort',
  sort_order => 'zorder(tenant_id, order_id)',
  options => map('target-file-size-bytes', '268435456', 'min-input-files', '5')
);

-- Compactación de manifiestos
CALL sdl.system.rewrite_manifests('sdl.commerce.orders');

-- Expiración controlada de snapshots (respeta Tags activos)
CALL sdl.system.expire_snapshots(
  table => 'sdl.commerce.orders',
  older_than => TIMESTAMP '2026-11-05 00:00:00',
  retain_last => 10
);

-- Limpieza de ficheros huérfanos (margen >= 72 horas)
CALL sdl.system.remove_orphan_files(
  table => 'sdl.commerce.orders',
  older_than => TIMESTAMP '2026-12-02 19:00:00'
);
