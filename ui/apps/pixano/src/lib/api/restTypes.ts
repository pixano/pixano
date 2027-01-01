/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface DatasetInfoResponse {
  id: string;
  name: string;
  description: string;
  size: string;
  preview: string;
  creation_date: string;
  bookmarks: string[];
  workspace: string;
  storage_mode: string;
  num_records: number;
  record?: SchemaDescriptor | null;
  entity?: SchemaDescriptor | null;
  entity_dynamic_state?: SchemaDescriptor | null;
  bbox?: SchemaDescriptor | null;
  mask?: SchemaDescriptor | null;
  keypoint?: SchemaDescriptor | null;
  tracklet?: SchemaDescriptor | null;
  message?: SchemaDescriptor | null;
  text_span?: SchemaDescriptor | null;
  views?: Record<string, SchemaDescriptor>;
}

export interface DatasetResponse {
  id: string;
  tables: Record<string, string>;
  feature_values: Record<string, unknown>;
  info: DatasetInfoResponse;
}

export interface SchemaFieldDescriptor {
  type?: string;
  collection?: boolean;
  required?: boolean;
  default?: unknown;
}

export interface ColumnDescriptorResponse {
  name: string;
  type: string;
  collection: boolean;
  source: string;
  filterable: boolean;
  sortable: boolean;
  searchable: boolean;
  indexed: boolean;
  operators: string[];
  values?: string[] | null;
  values_complete: boolean;
  /** The table the column is read from: the records', or their statistics' (`record_statistics`). */
  table?: string;
  /** What a person reads in place of the name: a statistic's label. */
  label?: string | null;
  /** The unit of a statistic's values, if they have one. */
  unit?: string | null;
}

/** One embeddings model of a dataset — its space —, as a search can use it. */
export interface EmbeddingSpaceStatusResponse {
  /** What a search, the default and the address name it by. */
  id: string;
  /** The model's name, as the inference serves it. */
  model_id: string;
  /** The weights loaded under that name; empty when they were not told. */
  checkpoint: string;
  dim: number;
  /** Whether a search that names no model reads this one. */
  default: boolean;
  /** Its health, as `SearchCapabilitiesResponse.status` words it. */
  status: string;
  detail?: string | null;
  /** The media it holds a vector of. */
  embedded_rows: number;
}

/**
 * What the explorer can search by. A dataset holds the embeddings of several models; `status`,
 * `detail` and `embedded_rows` are those of the default one, the one a search naming no model reads.
 */
export interface SearchCapabilitiesResponse {
  modes: string[];
  /** The models a semantic search can name, the default one first. */
  models: string[];
  /** Embedding-storage health: "absent" | "ready" | "partial" | "missing_table" | "empty" | "dim_mismatch" | "corrupt". */
  status?: string;
  detail?: string | null;
  embedded_rows?: number;
  total_records?: number;
  /** Embeddings belong to media: completeness is embedded_rows out of total_media. */
  total_media?: number;
  /** Every embeddings model of the dataset, with its health. */
  spaces?: EmbeddingSpaceStatusResponse[];
}

export interface FilterSchemaResponse {
  table: string;
  columns: ColumnDescriptorResponse[];
  search: SearchCapabilitiesResponse;
}

/** The next record to review, as `GET /datasets/{id}/review/next` answers. */
export interface NextRecordToReview {
  /**
   * The first record after the one left, in record id order, wrapping round to the first. Null
   * when no record holds a model's annotation still to review.
   */
  record_id: string | null;
  /** How many records hold one, the record being left included when it still holds one. */
  remaining: number;
}

export interface NeighborsResponse {
  prev?: string | null;
  next?: string | null;
  position?: number | null;
  total: number;
}

export interface SchemaDescriptor {
  base?: string;
  name?: string;
  fields?: Record<string, SchemaFieldDescriptor>;
  /**
   * The pixel values that a view declares, `null` when it declares none (IO-144, API-95). Only the
   * descriptor of a view, in `views`, carries them.
   */
  pixel_values?: PixelValues | null;
}

/**
 * A number of the pixel values of a view, as JSON writes it (DATA-66): a JSON number, or a whole
 * number beyond ±(2⁵³ − 1) written as the string of its decimal digits, a minus sign before them or
 * not. Such a string is the exact number: read it as a `bigint`, never as a `number`, which would
 * round it.
 */
export type PixelValueNumber = number | string;

/** A range of the numbers of the files: its minimum and its maximum, both included. */
export type PixelValueRange = [PixelValueNumber, PixelValueNumber];

/**
 * The pixel values that a view of images or frames declares (DATA-62), with every field, the
 * defaults included (API-95). The ranges and the invalid values are numbers as the files hold
 * them, before the conversion `number × scale + offset`.
 */
export interface PixelValues {
  /** What the numbers measure, such as `depth`, `thermal` or `intensity`. */
  modality: string;
  /** The type of the numbers in the files: numpy's name, such as `uint16` or `float32`. */
  dtype: string;
  /** The unit of the converted values, such as `m` or `°C`. */
  unit: string | null;
  /** The factor of the conversion, never 0: 1 when the view declares none. */
  scale: PixelValueNumber;
  /** The term of the conversion: 0 when the view declares none. */
  offset: PixelValueNumber;
  /** The smallest and the largest valid numbers. */
  valid_range: PixelValueRange | null;
  /** The numbers that stand for a missing or a bad measure. */
  invalid_values: PixelValueNumber[];
  /** The range to read the view on when nobody chose one. */
  default_display_range: PixelValueRange | null;
}

export interface RecordResponse {
  id: string;
  split?: string;
  created_at?: string;
  updated_at?: string;
  view_previews?: Record<string, PreviewDescriptor>;
  /**
   * The values of the columns the dataset computed for the record — its statistics —, by the name
   * the explorer's columns give them (`record_statistics.<name>`).
   */
  computed_values?: Record<string, number | null> | null;
  [key: string]: unknown;
}

export interface PreviewDescriptor {
  resource: string;
  id: string;
  kind: string;
  preview_url: string;
  excerpt?: string | null;
}

export interface RecordComponentResponse {
  id: string;
  record_id?: string;
  created_at?: string;
  updated_at?: string;
  [key: string]: unknown;
}

export interface ImageResponse {
  id: string;
  record_id: string;
  logical_name?: string;
  created_at?: string;
  updated_at?: string;
  width?: number;
  height?: number;
  format?: string;
  src: string;
}

export interface TextResponse {
  id: string;
  record_id: string;
  logical_name?: string;
  created_at?: string;
  updated_at?: string;
  content?: string;
  uri?: string;
}

export interface SFrameResponse {
  id: string;
  record_id: string;
  logical_name?: string;
  created_at?: string;
  updated_at?: string;
  width?: number;
  height?: number;
  format?: string;
  src: string;
  frame_index?: number;
  timestamp?: number;
}

export interface EntityResponse extends RecordComponentResponse {
  parent_id?: string;
}

/** One data format registered with the import/export registry. */
export interface IoFormatResponse {
  name: string;
  title: string;
  can_import: boolean;
  can_export: boolean;
  capabilities: {
    media_kinds: string[];
    annotation_kinds: string[];
    supports_resume: boolean;
  };
}

/** Provenance of one finding sample (file:line style locations). */
export interface IoProvenance {
  file?: string | null;
  line?: number | null;
  json_pointer?: string | null;
  record_key?: string | null;
}

/** One aggregated validation finding from analyze. */
export interface IoFinding {
  code: string;
  severity: "error" | "warning" | "info";
  count: number;
  samples: IoProvenance[];
  suggestion: string;
}

/** A staged client-upload session (POST /io/uploads). */
export interface UploadSessionResponse {
  upload_id: string;
  source: string;
}

/** The resolved schema an import would create (plan `inferred_schema`). */
export interface InferredSchemaResponse {
  workspace?: string;
  views?: Record<string, SchemaDescriptor>;
  record?: SchemaDescriptor | null;
  entity?: SchemaDescriptor | null;
  entity_dynamic_state?: SchemaDescriptor | null;
  [slot: string]: unknown; // bbox, mask, keypoint, classification, tracklet, ...
}

/** The analyze plan the wizard previews before ingesting. */
export interface ImportPlanResponse {
  format: string;
  importer_version: string;
  splits: Record<string, number>;
  totals: { records: number | null; media_bytes: number | null; estimated: boolean };
  inferred_schema?: InferredSchemaResponse | null;
  media_size_estimate_bytes?: number | null;
  report: { findings: Record<string, IoFinding> };
  previews: { record: Record<string, unknown>; thumbnails: Record<string, string> }[];
  plan_id?: string;
}

/** A processing job an import queues once it is done, and what became of it. */
export interface IoFollowUp {
  /** The processing job kind: `embeddings`, `statistics`. */
  kind: string;
  params: Record<string, unknown>;
  /** The queued job's identifier; empty until queued. */
  job_id: string;
  /** Why it was not queued; empty otherwise. */
  error: string;
  /** Why it needed no job — nothing to do, nothing failed —; empty or absent otherwise. */
  skipped?: string;
  /** The parameters the request did not name, which the server's defaults chose. */
  defaulted?: string[];
}

/** Whether an import can queue the embeddings job of what it imports (`GET /io/imports/embeddings`). */
export interface ImportEmbeddingsOffer {
  /** A job queue is configured: without one, the import offers no embeddings at all. */
  queue_configured: boolean;
  /** A job queue is reachable, a worker declared the job, and a model can be named. */
  available: boolean;
  /** Why the job cannot run, when it cannot. */
  reason: string | null;
  /** The server's default for an import (PIXANO_EMBEDDINGS_AFTER_IMPORT). */
  enabled_by_default: boolean;
  models: string[];
  default_model: string | null;
}

/** Whether an import can queue the statistics job of its default statistics (`GET /io/imports/statistics`). */
export interface ImportStatisticsOffer {
  /** A job queue is configured: without one, the import offers no statistics at all. */
  queue_configured: boolean;
  /** A job queue is reachable, and a worker declared the job. */
  available: boolean;
  /** Why the job cannot run, when it cannot. */
  reason: string | null;
  /** The server's default for an import (PIXANO_STATISTICS_AFTER_IMPORT). */
  enabled_by_default: boolean;
}

/** One durable import/export job as stored. */
export interface IoJobResponse {
  job_id: string;
  kind: string;
  dataset: string;
  status: "pending" | "running" | "interrupted" | "done" | "error" | "cancelled" | "rolled_back";
  progress: {
    phase?: string;
    done?: number;
    total?: number | null;
    table_counts?: Record<string, number>;
    message?: string;
  };
  error: { type?: string; message?: string };
  created_at: number;
  updated_at: number;
  /** What the import queues once done; absent from a server that predates them. */
  follow_ups?: IoFollowUp[];
}

/** GET /app/ui — which UIs the deployment exposes. */
export interface UiOptionsResponse {
  new_ui_enabled: boolean;
}
