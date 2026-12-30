/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { REVIEW_STATUS, REVIEW_STATUS_FIELD } from "$lib/constants/reviewConstants";
import { views } from "$lib/stores/workspaceStores.svelte";
import { BaseSchema, Message, type Schema } from "$lib/types/dataset";
import { rleToString } from "$lib/utils/maskUtils";
import { toMessageTransportPayload } from "$lib/utils/messageUtils";
import { carriesUnsavedAccept } from "$lib/utils/reviewStatus";

export interface MutationTarget {
  resource: string;
  id: string;
}

export interface ResourceMutation {
  op: "create" | "update" | "delete";
  target: MutationTarget;
  body?: Record<string, unknown>;
  table: string;
  /**
   * On the delete of an entity: delete it only when no stored row names it (`only_if_unnamed`,
   * API-35). The server decides, since it sees every table and this app one record.
   */
  onlyIfUnnamed?: boolean;
  /**
   * On a delete with `onlyIfUnnamed`: the body of the entity's edit staged before it, saved
   * first, since the server may keep the entity (UI-35).
   */
  editBefore?: Record<string, unknown>;
}

/** The resource of the entities, whose edits the review reads (`createReviewReflection`). */
export const ENTITY_RESOURCE = "entities";

const RESOURCE_BY_BASE_SCHEMA: Partial<Record<BaseSchema, string>> = {
  [BaseSchema.Item]: "records",
  [BaseSchema.Entity]: ENTITY_RESOURCE,
  [BaseSchema.Tracklet]: "tracklets",
  [BaseSchema.BBox]: "bboxes",
  [BaseSchema.Mask]: "masks",
  [BaseSchema.MultiPath]: "multi-paths",
  [BaseSchema.Keypoints]: "keypoints",
  [BaseSchema.TextSpan]: "text-spans",
  [BaseSchema.Message]: "messages",
};

const SHARED_EXCLUDED_FIELDS = new Set([
  "item_id",
  "view_name",
  "source_id",
  "timestamp",
  "inference_metadata",
  // The review status read from a row is never a decision of the user, and the server reads a
  // status sent as one. Sent back, it would be refused: the second edit of a model's row stored
  // with no status would ask to empty the status its first edit accepted it with, and a split of
  // a model's tracklet, whose clone is a person's row, would carry a status. Left out here, it is
  // left out of every serializer built on the shared payload: entities, tracklets and annotations
  // alike. The one status sent is an Accept taken here (`withUnsavedAccept`, `toAcceptMutation`).
  REVIEW_STATUS_FIELD,
]);

function withoutUndefined<T extends Record<string, unknown>>(payload: T): T {
  return Object.fromEntries(
    Object.entries(payload).filter(([, value]) => value !== undefined),
  ) as T;
}

function resolveViewId(schema: Schema): string {
  const data = schema.data as Record<string, unknown>;
  const explicitViewId = data.view_id;
  if (typeof explicitViewId === "string" && explicitViewId !== "") {
    return explicitViewId;
  }

  const viewName = data.view_name;
  if (typeof viewName !== "string" || viewName === "") {
    return "";
  }

  const currentView = views.value[viewName];
  if (!currentView) {
    return "";
  }
  if (Array.isArray(currentView)) {
    return currentView.length > 0 ? currentView[0].id : "";
  }

  return currentView.id;
}

function normalizeBasePayload(schema: Schema): Record<string, unknown> {
  const rawData = schema.data as Record<string, unknown>;
  const data = Object.fromEntries(
    Object.entries(rawData).filter(([key]) => !SHARED_EXCLUDED_FIELDS.has(key)),
  );

  const record_id =
    typeof rawData.record_id === "string" && rawData.record_id !== ""
      ? rawData.record_id
      : typeof rawData.item_id === "string"
        ? rawData.item_id
        : "";

  const payload = {
    id: schema.id,
    ...data,
    record_id,
    source_type: typeof rawData.source_type === "string" ? rawData.source_type : undefined,
    source_name: typeof rawData.source_name === "string" ? rawData.source_name : undefined,
    source_metadata:
      typeof rawData.source_metadata === "string"
        ? rawData.source_metadata
        : rawData.source_metadata !== undefined
          ? JSON.stringify(rawData.source_metadata)
          : undefined,
  } satisfies Record<string, unknown>;

  return withoutUndefined(payload);
}

function serializeEntity(schema: Schema): Record<string, unknown> {
  const payload = normalizeBasePayload(schema);
  delete payload.view_id;
  delete payload.frame_id;
  delete payload.frame_index;
  delete payload.entity_id;
  delete payload.tracklet_id;
  delete payload.entity_dynamic_state_id;
  return payload;
}

function serializeTracklet(schema: Schema): Record<string, unknown> {
  const payload = normalizeBasePayload(schema);
  payload.view_id = resolveViewId(schema);
  if ("start_frame" in payload) {
    payload.start_timestep = payload.start_frame;
    delete payload.start_frame;
  }
  if ("end_frame" in payload) {
    payload.end_timestep = payload.end_frame;
    delete payload.end_frame;
  }
  return withoutUndefined(payload);
}

function serializeAnnotation(schema: Schema): Record<string, unknown> {
  const payload = normalizeBasePayload(schema);
  payload.view_id = resolveViewId(schema);

  if (schema.table_info.base_schema === BaseSchema.Mask && Array.isArray(payload.counts)) {
    payload.counts = rleToString(payload.counts as number[]);
  }

  return withoutUndefined(payload);
}

function serializeRecord(schema: Schema): Record<string, unknown> {
  return withoutUndefined({ id: schema.id, ...schema.data });
}

export function serializeSchema(schema: Schema): Record<string, unknown> {
  switch (schema.table_info.base_schema) {
    case BaseSchema.Item:
      return serializeRecord(schema);
    case BaseSchema.Entity:
      return serializeEntity(schema);
    case BaseSchema.Tracklet:
      return serializeTracklet(schema);
    case BaseSchema.BBox:
    case BaseSchema.Mask:
    case BaseSchema.MultiPath:
    case BaseSchema.Keypoints:
    case BaseSchema.TextSpan:
      return serializeAnnotation(schema);
    case BaseSchema.Message:
      return toMessageTransportPayload(schema as Message) as unknown as Record<string, unknown>;
    default:
      throw new Error(`Unsupported resource serialization for '${schema.table_info.base_schema}'.`);
  }
}

export function resourceForSchema(schema: Schema): string {
  const resource = RESOURCE_BY_BASE_SCHEMA[schema.table_info.base_schema];
  if (!resource) {
    throw new Error(`Unsupported resource '${schema.table_info.base_schema}' for persistence.`);
  }
  return resource;
}

/**
 * An Accept taken alone: the status and nothing else, so that the row is stored as the model
 * wrote it — the server merges an update over the stored row.
 */
export function toAcceptMutation(schema: Schema): ResourceMutation {
  return {
    op: "update",
    target: { resource: resourceForSchema(schema), id: schema.id },
    body: { [REVIEW_STATUS_FIELD]: REVIEW_STATUS.ACCEPTED },
    table: schema.table_info.name,
  };
}

/** The delete of an entity that spares it while a stored row names it (`only_if_unnamed`). */
export function toDeleteIfUnnamedMutation(entity: Schema): ResourceMutation {
  return { ...toResourceMutation("delete", entity), onlyIfUnnamed: true };
}

/**
 * The body of an update of a model's row accepted here and not saved yet carries the Accept. A
 * create's body does not: the rows this app creates are a person's, or a model's it saves for a
 * person — its smart segmentation's — stored with no status. The save queue folds a later update
 * into a create not sent yet, Accept included: the server takes a model's new row accepted.
 */
function withUnsavedAccept(
  changeType: ResourceMutation["op"],
  schema: Schema,
  body: Record<string, unknown>,
): Record<string, unknown> {
  if (changeType !== "update" || !carriesUnsavedAccept(schema)) return body;
  return { ...body, [REVIEW_STATUS_FIELD]: REVIEW_STATUS.ACCEPTED };
}

export function toResourceMutation(
  changeType: ResourceMutation["op"],
  schema: Schema,
): ResourceMutation {
  return {
    op: changeType,
    target: {
      resource: resourceForSchema(schema),
      id: schema.id,
    },
    body:
      changeType === "delete"
        ? undefined
        : withUnsavedAccept(changeType, schema, serializeSchema(schema)),
    table: schema.table_info.name,
  };
}
