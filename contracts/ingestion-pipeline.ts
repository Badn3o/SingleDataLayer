/**
 * Single Data Layer (SDL) — Ingestion Models & Schema Contract Gate
 * Author: David Sanz
 */

export type IngestionMode =
  | 'batch-wap'
  | 'streaming-cdc'
  | 'federated-virtual'
  | 'raw-archive';

export type WriteStrategy = 'copy-on-write' | 'merge-on-read';

export type DriftAction = 'allow-full-compat' | 'quarantine-branch' | 'fail-closed';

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
  wapBranchRetentionHours: number; // Mandatory TTL for WAP/quarantine branches
  rawArchiveUri?: string;          // Optional cold object-storage archive for >30d replay
  contractGate: SchemaContractGate;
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
}
