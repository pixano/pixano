/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { BaseSchema } from "$lib/types/dataset";
import { ShapeType } from "$lib/types/shapeTypes";

// source ids
export const GROUND_TRUTH = "Ground Truth";
export const HUMAN = "User";
export const OTHER = "Unqualified";
export const MODEL_RUN = "Model Run";
export const PRE_ANNOTATION = "Pre-annotation";

export const EXISTING_SOURCE_IDS = [GROUND_TRUTH, PRE_ANNOTATION];

export const mapShapeType2BaseSchema: Partial<Record<ShapeType, BaseSchema>> = {
  [ShapeType.bbox]: BaseSchema.BBox,
  [ShapeType.keypoints]: BaseSchema.Keypoints,
  [ShapeType.mask]: BaseSchema.Mask,
  [ShapeType.polygon]: BaseSchema.MultiPath,
  [ShapeType.polyline]: BaseSchema.MultiPath,
  [ShapeType.track]: BaseSchema.Tracklet,
  [ShapeType.textSpan]: BaseSchema.TextSpan,
};

// PRE-ANNOTATION
export const HIGHLIGHTED_BOX_STROKE_FACTOR = 4;
export const HIGHLIGHTED_MASK_STROKE_FACTOR = 2;
export const NOT_ANNOTATION_ITEM_OPACITY = 0.3;
export const NEUTRAL_ENTITY_COLOR = "rgba(148, 163, 184, 0.55)";
export const PEEK_NEUTRAL_ENTITY_COLOR = "rgba(148, 163, 184, 0.95)";
export const PEEK_NEUTRAL_ANNOTATION_OPACITY = 0.65;
export const PEEK_NEUTRAL_MASK_OVERLAY_ALPHA = 0.4;

// CROPS: the crops of an image around a shape, in the inspector's preview (UI-93)
/** The margin of the preview's crop on each side of the shape, as a fraction of the shape's size. */
export const PREVIEW_CROP_MARGIN = 0.2;
/** The preview grows a smaller crop until its longer side is this long, in CSS pixels. */
export const PREVIEW_MIN_SIDE = 180;
/** The preview shrinks a larger crop until it fits in this height and this width, in CSS pixels. */
export const PREVIEW_MAX_HEIGHT = 200;
export const PREVIEW_MAX_WIDTH = 300;
