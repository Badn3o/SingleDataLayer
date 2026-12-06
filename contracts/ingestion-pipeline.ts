/**
 * Single Data Layer (SDL) — Ingestion Models & Schema Contract Gate
 * Author: David Sanz
 */

export type IngestionMode =
  | 'batch-wap'
  | 'backfill-wap'
  | 'streaming-cdc'
  | 'federated-virtual'
  | 'raw-archive';

export type WriteStrategy = 'copy-on-write' | 'merge-on-read';

export type DriftAction = 'allow-full-compat' | 'quarantine-branch' | 'fail-closed';

export type LateArrivalAction =
  | 'merge-on-read-upsert'
  | 'quarantine-branch'
  | 'route-to-dlq';

export type BackfillPromotionStrategy = 'fast-forward' | 'cherrypick-snapshot';

export interface WatermarkPolicy {
  eventTimeColumn: string;          // Business event timestamp column (e.g. 'updated_at')
  sequenceColumn?: string;          // Monotonic CDC tie-breaker (e.g. 'cdc_seq' / LSN)
  watermarkDelayMinutes: number;    // Allowed out-of-order lateness window
  closedPartitionHorizonHours?: number; // Beyond this age, partitions/tags are treated as closed
  onLateArrival: LateArrivalAction; // Action when event arrives older than watermark / closed horizon
  dlqUri?: string;                  // Target URI when onLateArrival === 'route-to-dlq'
}

export interface BackfillPolicy {
  branchPrefix: string;             // e.g. 'backfill_'
  rangeStartUtc: string;            // ISO-8601 inclusive lower bound
  rangeEndUtc: string;              // ISO-8601 exclusive upper bound
  partitionChunkSize: number;       // Max partitions processed per WAP micro-batch
  maxConcurrentChunks: number;      // Concurrency cap (typically 1-2) to protect main p95 SLO
  maxBytesPerSecond?: number;       // Optional I/O bandwidth throttle
  compactBeforePublish: boolean;    // Mandatory rewrite_data_files on WAP branch prior to publish
  promotionStrategy: BackfillPromotionStrategy;
  preBackfillTag?: string;          // Safety snapshot tag created on 'main' before promotion
}

export interface SchemaContractGate {
  sourceId: string;
  targetObjectType: string;
  expectedColumns: Array<{
    name: string;
    type: string;
    nullable: boolean;
    fieldId?: number;
  }>;
  onSchemaDrift: DriftAction;
  quarantineBranchPrefix: string; // e.g. 'quarantine_'
  maxNullRatePercent: number;
  minExpectedRowsPerBatch?: number;
}

export interface IngestionJobConfig {
  jobId: string;
  mode: IngestionMode;
  targetCatalog: string;
  targetNamespace: string;
  targetTable: string;
  writeStrategy: WriteStrategy;
  wapBranchRetentionHours: number; // Mandatory TTL for WAP/quarantine/backfill branches
  rawArchiveUri?: string;          // Optional cold object-storage archive for >30d replay
  contractGate: SchemaContractGate;
  watermarkPolicy?: WatermarkPolicy; // Required when mode === 'streaming-cdc'
  backfillPolicy?: BackfillPolicy;   // Required when mode === 'backfill-wap'
}

export interface IngestionAuditResult {
  jobId: string;
  branch: string;
  snapshotId: string;
  rowsWritten: number;
  rowsRejected: number;
  schemaDriftDetected: boolean;
  promotedToMain: boolean;
  quarantined: boolean;
  checkedAtUtc: string;
  watermarkUtc?: string;
  lateRowsHandled?: number;
  chunksCompleted?: number;
  compactedBeforePublish?: boolean;
}
