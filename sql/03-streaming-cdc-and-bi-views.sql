-- =============================================================================
-- Single Data Layer (SDL) — Streaming CDC, Quarantine & Governed BI Views
-- Author: David Sanz
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. TABLA ICEBERG OPTIMIZADA PARA STREAMING / CDC (MERGE-ON-READ)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sdl.logistics.shipments_cdc (
  shipment_id STRING NOT NULL,
  tenant_id STRING NOT NULL,
  order_id STRING NOT NULL,
  carrier_status STRING NOT NULL,
  dispatched_at TIMESTAMP,
  cdc_op STRING NOT NULL,          -- 'INSERT' | 'UPDATE' | 'DELETE'
  cdc_seq BIGINT NOT NULL
)
USING iceberg
PARTITIONED BY (tenant_id, days(dispatched_at))
TBLPROPERTIES (
  'format-version' = '2',
  'write.format.default' = 'parquet',
  'write.parquet.compression-codec' = 'zstd',
  'write.delete.mode' = 'merge-on-read',
  'write.update.mode' = 'merge-on-read',
  'write.merge.mode' = 'merge-on-read',
  'write.wap.enabled' = 'true',
  'commit.retry.num-retries' = '8'
);

-- -----------------------------------------------------------------------------
-- 2. RAMA DE CUARENTENA ANTE SCHEMA DRIFT O FALLO DE CONTRATO EN INGESTA
-- -----------------------------------------------------------------------------
ALTER TABLE sdl.commerce.orders
  CREATE BRANCH IF NOT EXISTS quarantine_20261205_01 RETAIN 7 DAYS;

-- Los registros que incumplen el contrato de esquema se escriben aquí
-- sin contaminar 'main' ni detener la ingesta del resto de particiones válidas.

-- -----------------------------------------------------------------------------
-- 3. PROYECCIÓN GOBERNADA PARA BI TRADICIONAL (SEMANTIC VIEW)
--    Consumida por Power BI / Tableau / Superset vía Gateway Arrow Flight SQL
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW sdl.commerce.sv_daily_orders_by_tenant AS
SELECT
  tenant_id,
  CAST(updated_at AS DATE) AS order_date,
  COUNT(DISTINCT order_id) AS order_count,
  SUM(gross_total) AS gross_revenue
FROM sdl.commerce.orders
GROUP BY tenant_id, CAST(updated_at AS DATE);
