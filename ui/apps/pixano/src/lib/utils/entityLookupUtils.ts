/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { PRE_ANNOTATION } from "$lib/constants/workspaceConstants";
import { shownViewImageOf } from "$lib/stores/valueImageStores.svelte";
import { viewFramesSeen, type ViewFramesSeenOfView } from "$lib/stores/videoStores.svelte";
import { entities } from "$lib/stores/workspaceStores.svelte";
import {
  Annotation,
  BaseSchema,
  Entity,
  entityHasTracklets,
  WorkspaceType,
  type AnnotationThumbnail,
  type BBox,
  type FileThumbnail,
  type FrameThumbnail,
  type Mask,
  type MultiPath,
  type Schema,
  type ShownViewImage,
  type StillThumbnail,
  type Tracklet,
} from "$lib/types/dataset";
import type { ItemsMeta, MView } from "$lib/types/workspace";
import { regionInPixels, regionMayHaveCrop, shapeRegionOf } from "$lib/utils/imageCrops";
import { formatClassOf, frameCropKindOf, noFramesSeen } from "$lib/utils/videoFrameBudget";
import { findSequenceFrameByIndex } from "$lib/utils/videoFrameIdentity";
import type { WorkspaceManifest, WorkspaceTableGroup } from "$lib/workspace/manifest";
import { resolveWorkspaceTable } from "$lib/workspace/manifest";

/**
 * Pure variant of getTopEntity that accepts an entities list directly,
 * avoiding reading the store through the Svelte 5 proxy during loadData().
 */
export const tryGetTopEntityFromList = (
  obj: Annotation | Entity,
  entitiesList: Entity[],
): Entity | null => {
  let entity: Entity | undefined;
  if (obj.table_info.group === "entities") {
    entity = obj as Entity;
    while (entity && entity.data.parent_id !== "") {
      entity = entitiesList.find(
        (parent_entity) => entity && parent_entity.id === entity.data.parent_id,
      );
    }
    if (!entity) {
      return null;
    }
  } else {
    const ann = obj as Annotation;
    if (ann.ui.top_entities && ann.ui.top_entities.length > 0) {
      return ann.ui.top_entities[0];
    }
    ann.ui.top_entities = [];
    entity = entitiesList.find((entity) => entity.id === ann.data.entity_id);
    while (entity && entity.data.parent_id !== "") {
      ann.ui.top_entities.unshift(entity);
      entity = entitiesList.find(
        (parent_entity) => entity && parent_entity.id === entity.data.parent_id,
      );
    }
    if (!entity) {
      return null;
    }
    ann.ui.top_entities.unshift(entity);
  }
  return entity;
};

export const getTopEntityFromList = (obj: Annotation | Entity, entitiesList: Entity[]): Entity => {
  const entity = tryGetTopEntityFromList(obj, entitiesList);
  if (!entity) {
    if (obj.table_info.group === "entities") {
      console.error("ERROR: Unable to find top level Entity of entity", obj);
      throw new Error(`ERROR: Unable to find top level Entity of entity (id=${obj.id})`);
    }
    console.error("ERROR: Unable to find top level Entity of annotation", obj);
    throw new Error(`ERROR: Unable to find top level Entity of annotation (id=${obj.id})`);
  }
  return entity;
};

export const getTopEntity = (obj: Annotation | Entity): Entity => {
  return getTopEntityFromList(obj, entities.value);
};

export const tryGetTopEntity = (obj: Annotation | Entity): Entity | null => {
  return tryGetTopEntityFromList(obj, entities.value);
};

type SourceFieldStampedSchema = Schema & {
  data: {
    source_type?: string;
    source_name?: string;
    source_metadata?: string;
  };
};

export const PIXANO_SOURCE = {
  type: "other",
  name: "Pixano",
  metadata: "{}",
} as const;

export const applyPixanoSourceFields = <T extends SourceFieldStampedSchema>(obj: T): T => {
  obj.data.source_type = PIXANO_SOURCE.type;
  obj.data.source_name = PIXANO_SOURCE.name;
  obj.data.source_metadata = PIXANO_SOURCE.metadata;
  return obj;
};

export const getAnnotationsToPreAnnotate = (objects: Annotation[]): Annotation[] => {
  return objects.filter(
    (object) => object.data.source_name === PRE_ANNOTATION && !object.ui.review_state,
  );
};

/**
 * Canonical fallback table names for annotation types that may not exist
 * yet in the dataset schema.  When the first annotation of a new type is
 * created, the backend will auto-create the table with the base schema.
 */
const CANONICAL_TABLE_FALLBACKS: Partial<Record<BaseSchema, string>> = {
  [BaseSchema.MultiPath]: "multi_paths",
};

export const getTable = (
  workspaceManifest: WorkspaceManifest,
  group: WorkspaceTableGroup,
  baseSchema: BaseSchema,
): string => {
  const table = resolveWorkspaceTable(workspaceManifest, group, baseSchema);
  if (table) {
    return table;
  }
  const canonical = CANONICAL_TABLE_FALLBACKS[baseSchema];
  if (canonical) {
    return canonical;
  }
  throw new Error(`No table found for group '${group}' and base schema '${baseSchema}'.`);
};

export const sortAndFilterAnnotations = (
  objects: Annotation[],
  confidenceFilterValue: number[],
  currentFrameIndex: number,
): Annotation[] => {
  return objects
    .filter((object) => {
      if (object.ui.datasetItemType === WorkspaceType.IMAGE && object.is_type(BaseSchema.BBox)) {
        const confidence = (object as BBox).data.confidence || 0;
        return confidence >= confidenceFilterValue[0];
      }
      if (
        object.ui.datasetItemType === WorkspaceType.VIDEO &&
        object.is_type(BaseSchema.BBox) &&
        object.ui.frame_index === currentFrameIndex
      ) {
        const confidence = (object as BBox).data.confidence || 0;
        return confidence >= confidenceFilterValue[0];
      }
      return false;
    })
    .sort((a, b) => {
      const firstBoxXPosition = (a as BBox).data.coords[0] || 0;
      const secondBoxXPosition = (b as BBox).data.coords[0] || 0;
      return firstBoxXPosition - secondBoxXPosition;
    });
};

/**
 * The workspaces whose viewer does not show the images of a record through the Workspace's store,
 * from which the crops are drawn: the video's, which shows the frames of a video, and the 3D one.
 * Every other type opens a viewer that does (`resolveWorkspaceVariant`).
 */
const FILE_CROP_WORKSPACES: ReadonlySet<WorkspaceType> = new Set([
  WorkspaceType.VIDEO,
  WorkspaceType.PCL_3D,
]);

/** The crop of a frame that the browser decodes from its file, in an `<img>`, as before. */
const FROM_FILE = "file";

/** What the app has read of the frames of a view of the video open, or nothing yet. */
export type FramesSeenOf = (view: string) => ViewFramesSeenOfView | undefined;

/** What the app has read of the frames of a view of the video open, as the store keeps it. */
const framesSeenOfStore: FramesSeenOf = (view) => {
  const seen = viewFramesSeen.value;
  return Object.hasOwn(seen, view) ? seen[view] : undefined;
};

/**
 * The crop of the image of a view around a shape, which the inspector's preview, the entity cards
 * and the relink menu show (UI-93). In a workspace that shows still images, it is drawn from the
 * image that the Workspace shows for the view, and placed in the pixels of its file, whatever size
 * the dataset records (DATA-64). In the video workspace, it is drawn from the frame that the app
 * decodes, when the app decodes the frames of its row's format itself (`frameCropKindOf`); a JPEG
 * or an 8-bit PNG frame, in a view that holds no value PNG, and the images of the 3D workspace, are
 * decoded from their files, as before.
 *
 * @param imageOf - The image that the Workspace shows for a view: the store's by default.
 * @param framesSeenOf - What the app has read of the frames of a view of the video: the store's by
 *   default, read for each frame's crop, so that a crop derived again from it changes with it.
 * @returns Null for a shape that has no rectangle, for a still image that the Workspace does not
 *   show, and for a shape that lies outside its image.
 */
export const defineAnnotationThumbnail = (
  metas: ItemsMeta | undefined,
  views: MView,
  object: Annotation,
  imageOf: (view: string) => ShownViewImage | undefined = shownViewImageOf,
  framesSeenOf: FramesSeenOf = framesSeenOfStore,
): AnnotationThumbnail | null => {
  if (!metas) return null;
  if (metas.type === WorkspaceType.VIDEO) {
    const frame = frameThumbnailOf(views, object, framesSeenOf);
    if (frame !== FROM_FILE) return frame;
  }
  return FILE_CROP_WORKSPACES.has(metas.type)
    ? fileThumbnailOf(metas, views, object)
    : stillThumbnailOf(object, imageOf);
};

/**
 * The crop of a shape on a frame of a video that the app decodes itself, as `frameCropKindOf` says
 * from the format that the frame's row records and what the app has read of the frames of its
 * view; `FROM_FILE` for a frame whose crop the browser decodes from its file, as before.
 *
 * @returns Null for a shape that has no rectangle, or none that can lie in its frame
 *   (`regionMayHaveCrop`).
 */
const frameThumbnailOf = (
  views: MView,
  object: Annotation,
  framesSeenOf: FramesSeenOf,
): FrameThumbnail | null | typeof FROM_FILE => {
  const view = object.data.view_name;
  const frameIndex = object.ui.frame_index;
  if (!view || frameIndex === undefined || !Object.hasOwn(views, view)) return FROM_FILE;
  const frames = views[view];
  if (!Array.isArray(frames)) return FROM_FILE;
  const row = findSequenceFrameByIndex(frames, frameIndex);
  if (!row) return FROM_FILE;
  const seen = framesSeenOf(view);
  const kind = frameCropKindOf(
    formatClassOf(row.data.format),
    seen?.seen ?? noFramesSeen,
    seen?.declaredType ?? null,
  );
  if (kind === FROM_FILE) return FROM_FILE;
  const region = shapeRegionOf(object);
  if (!region || !regionMayHaveCrop(region)) return null;
  return { kind: "frame", view, frameIndex, frameId: row.id, region };
};

/** The crop of a still image around a shape, drawn from the image that its view shows. */
const stillThumbnailOf = (
  object: Annotation,
  imageOf: (view: string) => ShownViewImage | undefined,
): StillThumbnail | null => {
  const view = object.data.view_name;
  if (!view) return null;
  const image = imageOf(view);
  const region = shapeRegionOf(object);
  if (!image || !region) return null;
  const rect = regionInPixels(region, image);
  return rect ? { kind: "still", view, image, rect } : null;
};

/** The crop of an image or a frame around a shape, decoded from its file. */
const fileThumbnailOf = (
  metas: ItemsMeta,
  views: MView,
  object: Annotation,
): FileThumbnail | null => {
  let coords: number[] | undefined = undefined;
  let frame_index: number | undefined = undefined;

  if (object.is_type(BaseSchema.BBox)) {
    const box = object as BBox;
    coords = box.data.coords;
    frame_index = box.ui.frame_index;
  } else if (object.is_type(BaseSchema.Mask)) {
    const mask = object as Mask;
    if (mask.ui.bounds) {
      const b = mask.ui.bounds;
      coords = [b.x, b.y, b.width, b.height];
    }
    frame_index = mask.ui.frame_index;
  } else if (object.is_type(BaseSchema.MultiPath)) {
    const mp = object as MultiPath;
    const c = mp.data.coords;
    if (c && c.length >= 4) {
      let minX = Infinity,
        minY = Infinity,
        maxX = -Infinity,
        maxY = -Infinity;
      for (let i = 0; i < c.length; i += 2) {
        if (c[i] < minX) minX = c[i];
        if (c[i + 1] < minY) minY = c[i + 1];
        if (c[i] > maxX) maxX = c[i];
        if (c[i + 1] > maxY) maxY = c[i + 1];
      }
      // Coords are already normalised [0, 1]
      coords = [minX, minY, maxX - minX, maxY - minY];
    }
    frame_index = mp.ui.frame_index;
  }

  const view_name = object.data.view_name;
  if (!coords || !view_name) return null;
  if (!(view_name in views)) return null;
  const candidateView = views[view_name];
  if (!candidateView) return null;

  const viewData =
    metas.type === WorkspaceType.VIDEO
      ? (() => {
          if (frame_index === undefined || !Array.isArray(candidateView)) return null;
          const frame = candidateView[frame_index];
          return frame?.data ?? null;
        })()
      : (() => {
          if (Array.isArray(candidateView)) return null;
          return candidateView.data;
        })();

  if (!viewData?.url) return null;
  if (viewData.width === undefined || viewData.height === undefined) return null;

  // Normalise pixel-space coords to [0, 1].  MultiPath coords are already normalised.
  const needsNormalisation =
    object.is_type(BaseSchema.Mask) ||
    (object.is_type(BaseSchema.BBox) && !(object as BBox).data.is_normalized);
  if (needsNormalisation) {
    coords = [
      coords[0] / viewData.width,
      coords[1] / viewData.height,
      coords[2] / viewData.width,
      coords[3] / viewData.height,
    ];
  }
  return {
    kind: "file",
    baseImageDimensions: {
      width: viewData.width,
      height: viewData.height,
    },
    coords,
    uri: viewData.url,
    view: view_name,
  };
};

const getFirstTrackFrame = (entity: Entity): number => {
  return entity.ui.childs && entity.ui.childs.length > 0
    ? Math.min(
        ...entity.ui.childs
          .filter((ann) => ann.is_type(BaseSchema.Tracklet))
          .map((trk) => (trk as Tracklet).data.start_frame),
      )
    : Infinity;
};

/** A row's `name` as text to order by: "" for a value that is none. */
const comparableName = (value: unknown): string => {
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return "";
};

/**
 * The order an entity's card lists its annotations: by kind — a box before its mask —, then
 * tracks by view, in the order of `viewNames`, and the rest by name when both have one, else by
 * id.
 */
export const sortChilds = (a: Annotation, b: Annotation, viewNames: readonly string[]): number => {
  let res = a.table_info.base_schema.localeCompare(b.table_info.base_schema);
  if (res === 0) {
    if (a.is_type(BaseSchema.Tracklet) && b.is_type(BaseSchema.Tracklet)) {
      const orderMap = new Map(viewNames.map((val, index) => [val, index]));
      res =
        (orderMap.get(a.data.view_name) ?? Infinity) - (orderMap.get(b.data.view_name) ?? Infinity);
    } else if ("name" in a.data && "name" in b.data) {
      res = comparableName(a.data["name"]).localeCompare(comparableName(b.data["name"]));
    } else {
      res = a.id.localeCompare(b.id);
    }
  }
  return res;
};

export const sortEntities = (a: Entity, b: Entity): number => {
  let result = 0;
  if (entityHasTracklets(a) && entityHasTracklets(b)) {
    result = getFirstTrackFrame(a) - getFirstTrackFrame(b);
  }
  if (result === 0 && "name" in a.data && "name" in b.data) {
    result = (a.data["name"] as string).localeCompare(b.data["name"] as string);
  }
  if (result === 0) {
    result = a.id.localeCompare(b.id);
  }
  return result;
};
