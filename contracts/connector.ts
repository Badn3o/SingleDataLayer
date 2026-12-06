/**
 * Single Data Layer (SDL) — Declarative Connector & Governed Query Contract
 * Author: David Sanz
 */

export type PrimitiveType =
  | 'string'
  | 'integer'
  | 'number'
  | 'boolean'
  | 'date'
  | 'timestamp'
  | 'documentRef';

export type SensitivityLevel = 'public' | 'internal' | 'confidential' | 'pii';
export type MaskingPolicy = 'none' | 'hash' | 'redact' | 'partial';

export interface ExecutionContext {
  actorType: 'human' | 'agent';
  actorId: string;
  tenantId: string;
  userPermissions: string[];
  traceId: string; // W3C Trace Context: 16-byte lowercase hex (32 chars)
  maxCostBudgetUnits?: number;
}

export interface ConnectorHealth {
  connectorId: string;
  status: 'healthy' | 'degraded' | 'unavailable';
  latencyMs: number;
  checkedAtUtc: string;
  details?: string;
}

export interface ObjectSet {
  objectType: string;
  snapshotId: string;
  branch: string;
  rows: Array<Record<string, string | number | boolean | null>>;
  rowCount: number;
  truncated: boolean;
  piiColumnsMasked: string[];
}

export interface ConnectorResult<T> {
  ok: boolean;
  data?: T;
  error?: {
    code:
      | 'BAD_REQUEST'
      | 'UNAUTHORIZED'
      | 'FORBIDDEN'
      | 'NOT_FOUND'
      | 'QUOTA_EXCEEDED'
      | 'TIMEOUT'
      | 'INTERNAL_ERROR';
    message: string; // Always sanitized: zero credentials or internal paths
  };
  metrics: {
    latencyMs: number;
    bytesScanned: number;
    cacheHit: boolean;
  };
}

export type QueryFilter =
  | { property: string; op: 'eq' | 'neq' | 'gte' | 'lte'; value: string | number | boolean }
  | { property: string; op: 'in'; value: Array<string | number> }
  | { property: string; op: 'between'; value: [string | number, string | number] }
  | { property: string; op: 'is_null' | 'is_not_null' };

export interface ObjectQuery {
  objectType: string;
  properties?: string[]; // Optional when `aggregation` is provided
  filters?: QueryFilter[];
  window?: { property: string; from: string; to: string };
  traverse?: {
    link: string;
    targetProperties: string[];
    maxDepth: 1; // Bounded 1-hop traversal to prevent combinatorial explosion
  };
  aggregation?: {
    groupBy: string[];
    metrics: Array<{
      fn: 'count' | 'sum' | 'avg' | 'min' | 'max';
      property?: string;
      alias: string;
    }>;
  };
  orderBy?: Array<{ property: string; direction: 'asc' | 'desc' }>;
  limit: number; // Server enforces min(limit, MAX_POLICY_LIMIT) for interactive JSON queries
  snapshotId?: string; // Snapshot Pinning for deterministic reproducibility
  branch?: string;     // Defaults to 'main'; isolated branch for WAP Audit
}

export type BatchExportFormat =
  | 'arrow-flight'
  | 'arrow-ipc-stream'
  | 'parquet-paged';

export type BatchPiiStrategy = 'enforce-ontology' | 'deterministic-hash';

/**
 * Governed high-throughput columnar export contract for ML training,
 * feature engineering, and Data Science workloads. Bypasses the 10,000-row
 * interactive JSON cap while strictly enforcing Snapshot Pinning, RLS,
 * server-side PII masking/tokenization, and FinOps byte budgets.
 */
export interface BatchExportQuery {
  objectType: string;
  properties: string[]; // Validated against ontology whitelist
  filters?: QueryFilter[];
  window?: { property: string; from: string; to: string };
  traverse?: {
    link: string;
    targetProperties: string[];
    maxDepth: 1;
  };
  snapshotId: string;   // Mandatory Snapshot Pinning for reproducible ML datasets
  branch?: string;      // Defaults to 'main'; supports isolated ML sandbox branches
  format: BatchExportFormat;
  batchSizeRows?: number; // RecordBatch / page size (e.g. 65536) for backpressure
  maxBytesScanned: number; // Mandatory FinOps ceiling replacing the 10,000-row cap
  piiMaskingMode?: BatchPiiStrategy;
}

export interface BatchExportChunk {
  chunkIndex: number;
  rowCount: number;
  byteLength: number;
  payload: Uint8Array;
}

export interface BatchExportStream {
  exportId: string;
  objectType: string;
  snapshotId: string;
  branch: string;
  format: BatchExportFormat;
  piiColumnsMasked: string[];
  rlsEnforced: boolean;
  flightEndpoint?: string;
  chunks: AsyncIterable<BatchExportChunk>;
}

export interface DataConnector {
  readonly id: string;
  readonly kind: 'iceberg' | 'warehouse' | 'api' | 'memory';
  health(): Promise<ConnectorHealth>;
  freshness(objectType: string): Promise<ConnectorResult<string | null>>;
  fetch(query: ObjectQuery, ctx: ExecutionContext): Promise<ConnectorResult<ObjectSet>>;
  exportBatch(query: BatchExportQuery, ctx: ExecutionContext): Promise<ConnectorResult<BatchExportStream>>;
}
