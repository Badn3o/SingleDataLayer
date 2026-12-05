-- =============================================================================
-- Single Data Layer (SDL) — Apache Iceberg Substrate DDL
-- Author: David Sanz
-- Baseline: Iceberg Format v2 (compatible with v3 row-lineage & deletion vectors)
-- =============================================================================

CREATE NAMESPACE IF NOT EXISTS sdl.commerce;
CREATE NAMESPACE IF NOT EXISTS sdl.logistics;
CREATE NAMESPACE IF NOT EXISTS sdl.governance;

-- Entidad: Order
CREATE TABLE IF NOT EXISTS sdl.commerce.orders (
  order_id STRING NOT NULL,
  tenant_id STRING NOT NULL,
  cust_email STRING,
  gross_total DECIMAL(12,2),
  status STRING,
  updated_at TIMESTAMP
)
USING iceberg
PARTITIONED BY (tenant_id, days(updated_at))
TBLPROPERTIES (
  'format-version' = '2',
  'write.format.default' = 'parquet',
  'write.parquet.compression-codec' = 'zstd',
  'write.wap.enabled' = 'true',
  'write.target-file-size-bytes' = '268435456',
  'history.expire.max-snapshot-age-ms' = '2592000000' -- 30 días
);

-- Entidad: Shipment
CREATE TABLE IF NOT EXISTS sdl.logistics.shipments (
  shipment_id STRING NOT NULL,
  tenant_id STRING NOT NULL,
  order_id STRING NOT NULL,
  dispatched_at TIMESTAMP
)
USING iceberg
PARTITIONED BY (tenant_id, days(dispatched_at))
TBLPROPERTIES (
  'format-version' = '2',
  'write.format.default' = 'parquet',
  'write.parquet.compression-codec' = 'zstd',
  'write.wap.enabled' = 'true',
  'write.target-file-size-bytes' = '268435456',
  'history.expire.max-snapshot-age-ms' = '2592000000'
);

-- Tabla de Trazas Agénticas (W3C Trace Context + OpenTelemetry GenAI SemConv)
CREATE TABLE IF NOT EXISTS sdl.governance.agent_traces (
  trace_id STRING NOT NULL,       -- 16-byte lowercase hex (32 chars)
  span_id STRING NOT NULL,        -- 8-byte lowercase hex (16 chars)
  timestamp_utc TIMESTAMP NOT NULL,
  actor_type STRING NOT NULL,     -- 'human' | 'agent'
  actor_id STRING NOT NULL,
  tenant_id STRING NOT NULL,
  module_scope STRING NOT NULL,
  gen_ai_provider_name STRING,
  gen_ai_tool_name STRING,
  mcp_method_name STRING,
  sdl_object_type STRING NOT NULL,
  sdl_query_hash STRING NOT NULL,
  sdl_snapshot_id STRING NOT NULL,
  sdl_branch STRING NOT NULL,
  sdl_rows_returned BIGINT NOT NULL,
  sdl_bytes_scanned BIGINT NOT NULL,
  sdl_cache_hit BOOLEAN NOT NULL,
  sdl_pii_columns_masked ARRAY<STRING>,
  sdl_latency_ms BIGINT NOT NULL,
  sdl_status STRING NOT NULL      -- 'ok' | 'denied' | 'truncated' | 'error'
)
USING iceberg
PARTITIONED BY (days(timestamp_utc))
TBLPROPERTIES (
  'format-version' = '2',
  'write.format.default' = 'parquet',
  'write.parquet.compression-codec' = 'zstd',
  'history.expire.max-snapshot-age-ms' = '604800000' -- 7 días
);
