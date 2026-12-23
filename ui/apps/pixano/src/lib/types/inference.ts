/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { QuestionTypeEnum } from "./dataset";
import type { WireRange } from "$lib/valueImages/exactNumbers";

export type { WireNumber, WireRange } from "$lib/valueImages/exactNumbers";

export interface ConversationPromptContext {
  conversation_id: string;
  record_id: string;
  view_id: string;
  entity_ids: string[];
}

export enum MultimodalImageNLPTask {
  CAPTIONING = "image_captioning",
  VLM = "vlm",
  EMBEDDING = "embedding",
  MATCHING = "image_text_matching",
  QUESTION_ANSWERING = "image_question_answering",
}

export enum ImageTask {
  CLASSIFICATION = "image_classification",
  DEPTH_ESTIMATION = "depth_estimation",
  INSTANCE_SEGMENTATION = "instance_segmentation",
  FEATURE_EXTRACTION = "image_feature_extraction",
  KEYPOINT_DETECTION = "keypoint_detection",
  SEGMENTATION = "image_mask_generation",
  OBJECT_DETECTION = "object_detection",
  SEMANTIC_SEGMENTATION = "semantic_segmentation",
  UNIVERSAL_SEGMENTATION = "universal_segmentation",
  ZERO_SHOT_CLASSIFICATION = "image_zero_shot_classification",
  DETECTION = "detection",
}

export enum VideoTask {
  TRACKING = "video_mask_generation",
}

export type Task = MultimodalImageNLPTask | ImageTask | VideoTask;

export interface ConnectedProvider {
  name: string;
  url: string | null;
}

export interface InferenceProviderRegistry {
  connected: boolean;
  providers: ConnectedProvider[];
  default_provider: string | null;
}

export interface InferenceServerInfo {
  version: string;
  models: string[];
  models_to_task: Record<string, string>;
}

export interface InferenceModelSelection {
  name: string;
  provider_name: string;
}

/**
 * How a model is called, as pixano-inference publishes it on `/v1/models` from 0.7.1 (snake_case
 * through Pixano's API). Absent on older servers and on models that declare none.
 */
export interface InferenceModelInterface {
  capability?: string;
  prompts?: string[];
  prompt_free?: boolean;
  classes?: string;
  class_names?: string[] | null;
  thresholds?: string[];
  outputs?: string[];
  [key: string]: unknown;
}

export interface InferenceModel extends InferenceModelSelection {
  task: Task;
  model_path?: string | null;
  model_class?: string | null;
  interface?: InferenceModelInterface | null;
}

/**
 * A tracking model that follows prompted objects (SAM2-style). Without an interface every
 * tracking model qualifies: that is what tracking models were before the server said more.
 */
export function supportsPromptedTracking(model: InferenceModel): boolean {
  if (model.task !== VideoTask.TRACKING) return false;
  return model.interface == null || (model.interface.prompts?.length ?? 0) > 0;
}

/**
 * A tracking model that detects what it follows (ByteTrack-style). Only a model whose interface
 * says `prompt_free` qualifies: a prompted model run without prompts fails on the server, so an
 * unknown model is not offered.
 */
export function supportsTrackingByDetection(model: InferenceModel): boolean {
  if (model.task !== VideoTask.TRACKING) return false;
  return model.interface?.prompt_free === true;
}

export type InferenceLoadStatus = "idle" | "loading" | "loaded" | "error";

export interface InferenceServerState {
  status: InferenceLoadStatus;
  connected: boolean;
  providers: ConnectedProvider[];
  defaultProvider: string | null;
  models: InferenceModel[];
}

export interface SystemPrompt {
  content: string;
  question_type: QuestionTypeEnum;
  as_system: boolean;
}

export interface CondititionalGenerationTextImageInput {
  model: string;
  provider_name?: string | null;
  prompt: string | Array<{ role: string; content: string }>;
  dataset_id?: string | null;
  image_ids?: string[] | null;
  /**
   * The range on which each image of `image_ids` is read, in the same order: null for an image
   * shown without one, such as an ordinary image (UI-105). None when no image has one.
   */
  range?: Array<WireRange | null> | null;
  max_new_tokens?: number;
  temperature?: number;
}

export interface VLMOutput {
  generated_text: string;
  usage: {
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
  };
  generation_config: Record<string, unknown>;
}

export interface VLMResult {
  data: VLMOutput;
  timestamp: string;
  processing_time: number;
  metadata: Record<string, unknown>;
  id: string;
  status: string;
}

export interface NDArrayPayload {
  values: number[];
  shape: number[];
}

export interface CompressedRLEPayload {
  size: [number, number] | number[];
  counts: string | number[];
}

export interface ImageSegmentationTaskInput {
  model: string;
  provider_name?: string | null;
  dataset_id: string;
  view_id: string;
  image_embedding?: NDArrayPayload | null;
  high_resolution_features?: NDArrayPayload[] | null;
  mask_input?: NDArrayPayload | null;
  reset_predictor?: boolean;
  points?: number[][][] | null;
  labels?: number[][] | null;
  boxes?: number[][] | null;
  num_multimask_outputs?: number;
  multimask_output?: boolean;
  return_image_embedding?: boolean;
  return_logits?: boolean;
  /** The range on which the value image of the view shows (UI-105); none for an ordinary image. */
  range?: WireRange | null;
}

export interface ImageSegmentationTaskOutput {
  masks: CompressedRLEPayload[][];
  scores: NDArrayPayload;
  image_embedding?: NDArrayPayload | null;
  high_resolution_features?: NDArrayPayload[] | null;
  mask_logits?: NDArrayPayload | null;
}

export interface ImageSegmentationTaskResult {
  data: ImageSegmentationTaskOutput;
  timestamp: string;
  processing_time: number;
  metadata: Record<string, unknown>;
  id: string;
  status: string;
}

export interface VideoTrackingTaskInput {
  model: string;
  provider_name?: string | null;
  dataset_id: string;
  record_id: string;
  view_name: string;
  start_frame_index: number;
  frame_count: number;
  objects_ids: number[];
  prompt_frame_indexes: number[];
  points?: number[][][] | null;
  labels?: number[][] | null;
  boxes?: number[][] | null;
  propagate?: boolean;
  interval?: {
    start_frame: number;
    end_frame: number;
    direction: "forward" | "backward";
  } | null;
  keyframes?: Array<{
    frame_index: number;
    points?: Array<{ x: number; y: number; label: 0 | 1 }> | null;
    box?: { x: number; y: number; width: number; height: number } | null;
    mask?: CompressedRLEPayload | null;
  }> | null;
  /** Tracking by detection: the classes to follow (null: the model's own set) and the detection floor. */
  classes?: string[] | null;
  box_threshold?: number | null;
  /**
   * The range of the view, on which its value frames are read (UI-105); none for a view of
   * ordinary frames, or one that has no range yet.
   */
  range?: WireRange | null;
}

export interface VideoTrackedObject {
  track_id: number;
  box?: number[] | null;
  score?: number | null;
  class_name?: string | null;
  mask?: CompressedRLEPayload | null;
}

export interface VideoTrackedFrame {
  frame_index: number;
  objects: VideoTrackedObject[];
}

export interface VideoTrackingTaskOutput {
  frames: VideoTrackedFrame[];
}

export interface VideoTrackingTaskResult {
  data: VideoTrackingTaskOutput;
  timestamp: string;
  processing_time: number;
  metadata: Record<string, unknown>;
  id: string;
  status: string;
}

export type VideoTrackingJobState = "queued" | "running" | "completed" | "failed" | "canceled";

export interface VideoTrackingJobStatus {
  job_id: string;
  status: VideoTrackingJobState;
  detail?: string | null;
  data?: VideoTrackingTaskOutput | null;
}

export function getInferenceModelKey(model: InferenceModelSelection): string {
  return `${model.provider_name}::${model.name}`;
}

export function isSameInferenceModel(
  left: InferenceModelSelection | null | undefined,
  right: InferenceModelSelection | null | undefined,
): boolean {
  return (
    left !== null &&
    left !== undefined &&
    right !== null &&
    right !== undefined &&
    left.name === right.name &&
    left.provider_name === right.provider_name
  );
}

export function formatInferenceProviderName(providerName: string): string {
  return providerName.includes("@")
    ? providerName.substring(providerName.indexOf("@") + 1)
    : providerName;
}
