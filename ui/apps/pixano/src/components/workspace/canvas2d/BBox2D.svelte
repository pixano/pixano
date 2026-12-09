<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import type Konva from "konva";
  import type { Box } from "konva/lib/shapes/Transformer";
  import { onDestroy } from "svelte";
  import { Group, Rect, Transformer } from "svelte-konva";

  import { resolveNeutralPeekPresentation } from "./canvasEventHandlers";
  import {
    clampNormalizedCoords,
    clampRectToImage,
    getRectNormalizedCoords,
    imageBoundBoxFunc,
  } from "./canvasGeometry";
  import LabelTag from "./LabelTag.svelte";
  import type { AnnotationColorFn } from "$lib/coloring/colorResolver";
  import type { BBox } from "$lib/types/dataset";
  import { ShapeType, type Shape } from "$lib/types/shapeTypes";

  interface Props {
    bbox: BBox;
    colorOf: AnnotationColorFn;
    zoomFactor: number;
    listening: boolean;
    imageWidth?: number;
    imageHeight?: number;
    merge?: (ann: { id: string }) => void;
    onNewShapeChange?: (shape: Shape) => void;
    /** A click on the box itself (not its handles or label), when the canvas handles it. */
    onSelect?: (event: Konva.KonvaEventObject<MouseEvent>) => void;
    /** While edited, the interior grabs the pointer too, so the box drags from anywhere. */
    interiorDraggable?: boolean;
    /** The box starts (true) or stops (false) being dragged or resized. */
    onInteractionChange?: (active: boolean) => void;
    forceNeutralColor?: boolean;
  }

  let {
    bbox,
    colorOf,
    zoomFactor,
    listening,
    imageWidth = 0,
    imageHeight = 0,
    merge,
    onNewShapeChange,
    onSelect,
    interiorDraggable = false,
    onInteractionChange,
    forceNeutralColor = false,
  }: Props = $props();

  let interacting = false;
  function setInteracting(active: boolean) {
    if (interacting === active) return;
    interacting = active;
    onInteractionChange?.(active);
  }
  onDestroy(() => setInteracting(false));

  let rectComponent: { node: Konva.Rect } | undefined = $state();
  let trComponent: { node: Konva.Transformer } | undefined = $state();

  let editing = $derived(bbox.ui.displayControl.editing);
  let peekPresentation = $derived(
    resolveNeutralPeekPresentation({
      isPeeking: forceNeutralColor,
      highlighted: bbox.ui.displayControl.highlighted,
      baseOpacity: bbox.ui.opacity ?? 1,
    }),
  );
  let color = $derived.by(() => {
    if (forceNeutralColor || bbox.ui.displayControl.highlighted === "none")
      return peekPresentation.neutralColor;
    return colorOf(bbox);
  });
  let opacity = $derived(peekPresentation.opacity);

  // Attach transformer to rect when editing
  $effect(() => {
    const tr = trComponent?.node;
    const rect = rectComponent?.node;
    if (editing && tr && rect) {
      tr.nodes([rect]);
      tr.getLayer()?.batchDraw();
    } else if (tr) {
      tr.nodes([]);
    }
  });

  function handleClick(event: Konva.KonvaEventObject<MouseEvent>) {
    if (onSelect) {
      // Clicks on the Transformer's handles or on the label bubble here too: ignore them.
      if (event.target === rectComponent?.node) onSelect(event);
      return;
    }
    if (bbox.ui.displayControl.highlighted !== "self") {
      onNewShapeChange?.({
        status: "editing",
        shapeId: bbox.id,
        top_entity_id: (bbox.ui.top_entities ?? [])[0]?.id,
        viewRef: { name: bbox.data.view_name, id: bbox.data.frame_id },
        highlighted: "self",
        type: ShapeType.none,
      });
    }
    merge?.(bbox);
  }

  function emitCoords(rect: Konva.Rect) {
    if (!imageWidth || !imageHeight) return;
    // Every edit of a saved box, of the image workspace and of a video track, leaves here:
    // the last guard against a box the server would refuse or store past the image.
    const coords = clampNormalizedCoords(
      getRectNormalizedCoords(
        rect.x(),
        rect.y(),
        rect.width() * rect.scaleX(),
        rect.height() * rect.scaleY(),
        imageWidth,
        imageHeight,
      ),
    );
    if (!coords) return;
    onNewShapeChange?.({
      status: "editing",
      type: ShapeType.bbox,
      shapeId: bbox.id,
      viewRef: { name: bbox.data.view_name, id: bbox.data.frame_id },
      coords: [...coords],
    });
  }

  function handleDragMove(e: Konva.KonvaEventObject<DragEvent>) {
    const rect = e.target as Konva.Rect;
    if (!imageWidth || !imageHeight) return;
    const clamped = clampRectToImage(
      rect.x(),
      rect.y(),
      rect.width(),
      rect.height(),
      imageWidth,
      imageHeight,
    );
    rect.x(clamped.x);
    rect.y(clamped.y);
  }

  function handleDragEnd(e: Konva.KonvaEventObject<DragEvent>) {
    setInteracting(false);
    emitCoords(e.target as Konva.Rect);
  }

  function handleTransform(e: Konva.KonvaEventObject<Event>) {
    const rect = e.target as Konva.Rect;
    // Normalize scale into width/height
    rect.setAttrs({
      width: rect.width() * rect.scaleX(),
      height: rect.height() * rect.scaleY(),
      scaleX: 1,
      scaleY: 1,
    });
  }

  // A handle taken past an edge of the image stops the box there while the pointer goes on:
  // the box shown is the box saved. Konva bounds the box before it resizes the node, then puts
  // the handles back on it.
  const keepBoxOnImage = imageBoundBoxFunc<Box>(
    () => rectComponent?.node.getParent(),
    () => ({ width: imageWidth, height: imageHeight }),
  );

  function handleTransformEnd(e: Konva.KonvaEventObject<Event>) {
    setInteracting(false);
    emitCoords(e.target as Konva.Rect);
  }
</script>

<Group {listening} onclick={handleClick}>
  <Rect
    bind:this={rectComponent}
    name="box-edit"
    id={`rect${bbox.id}`}
    x={bbox.data.coords[0]}
    y={bbox.data.coords[1]}
    width={bbox.data.coords[2]}
    height={bbox.data.coords[3]}
    stroke={color}
    fill="rgba(0,0,0,0.001)"
    fillEnabled={editing && interiorDraggable}
    strokeScaleEnabled={false}
    perfectDrawEnabled={false}
    shadowForStrokeEnabled={false}
    {opacity}
    visible={!bbox.ui.displayControl.hidden}
    draggable={editing}
    ondragstart={() => setInteracting(true)}
    ontransformstart={() => setInteracting(true)}
    ondragmove={handleDragMove}
    ondragend={handleDragEnd}
    ontransform={handleTransform}
    ontransformend={handleTransformEnd}
  />
  {#if editing}
    <!-- No flip: Konva records one as a negative scale or a half turn, which the cut at the
         image's edges would read as a box elsewhere. ignoreStroke: the bounded box is the box's
         geometry, not its outline, so it stops on the image's edge and not half a stroke short. -->
    <Transformer
      bind:this={trComponent}
      rotateEnabled={false}
      keepRatio={false}
      flipEnabled={false}
      ignoreStroke={true}
      boundBoxFunc={keepBoxOnImage}
    />
  {/if}
  <LabelTag
    id={bbox.id}
    x={bbox.data.coords[0]}
    y={bbox.data.coords[1]}
    visible={!bbox.ui.displayControl.hidden}
    {zoomFactor}
    {opacity}
    tooltip={bbox.ui.tooltip ?? ""}
    {color}
  />
</Group>
