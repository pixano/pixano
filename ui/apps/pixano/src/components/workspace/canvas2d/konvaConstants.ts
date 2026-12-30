/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

export const INPUTRECT_STROKEWIDTH: number = 1.5;
export const BBOX_STROKEWIDTH: number = 2.0;

// Draft shape colors (shared across CreateMultiPath, CreateRectangle, PolygonVertices)
export const DRAFT_LINE_COLOR = "hsl(330, 65%, 50%)";
export const DRAFT_FILL_COLOR = "hsla(330, 60%, 95%, 0.2)";
export const DRAFT_RECT_FILL_COLOR = "hsla(330, 60%, 95%, 0.45)";
export const FIRST_VERTEX_COLOR = "hsl(330, 65%, 50%)";
export const OTHER_VERTEX_COLOR = "hsl(142, 60%, 40%)";

// Brush
export const BRUSH_MASK_COLOR = "rgba(255, 0, 80, 0.5)";

// Interaction thresholds
export const EDGE_SNAP_PX = 8;
export const INTERACTION_COOLDOWN_MS = 120;
// Pointer travel before a press on the canvas becomes a pan (Konva's default). Shorter
// travel stays a click, so a slightly shaky click still selects or deselects.
export const PAN_DRAG_DISTANCE_PX = 3;
export const FILTER_DEBOUNCE_MS = 50;

// Value images (UI-102): the checkerboard behind a pixel that holds no value, in squares of a few
// screen pixels at every zoom. Its two colors are magentas, which no palette paints and none comes
// near: an image pixel smaller on the screen than a square shows one of them alone, which must
// not read as a measured value, as a gray would in the gray palette.
export const NO_VALUE_SQUARE_PX = 6;
export const NO_VALUE_DARK_COLOR = "#ff00ff";
export const NO_VALUE_LIGHT_COLOR = "#ff66ff";
// The same two colors as their red, green and blue bytes, for the crops painted pixel by pixel.
export const NO_VALUE_DARK_RGB: readonly [number, number, number] = [0xff, 0x00, 0xff];
export const NO_VALUE_LIGHT_RGB: readonly [number, number, number] = [0xff, 0x66, 0xff];
