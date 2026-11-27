<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import type Konva from "konva";
  import { Group, Rect, Transformer } from "svelte-konva";

  import { cutRectToImage } from "./canvasGeometry";
  import { DRAFT_LINE_COLOR, DRAFT_RECT_FILL_COLOR } from "./konvaConstants";
  import LabelTag from "./LabelTag.svelte";
  import type { Reference } from "$lib/types/dataset";
  import type { BoundingBox, Point2D } from "$lib/types/geometry";
  import type { CreateRectangleShape, SaveRectangleShape } from "$lib/types/shapeTypes";

  interface Props {
    zoomFactor: number;
    newShape: CreateRectangleShape | SaveRectangleShape;
    viewRef: Reference;
    editable?: boolean;
    /** The image's size, in pixels: the draft is cut at its edges while it is resized. */
    imageWidth?: number;
    imageHeight?: number;
    onTransformEnd?: (geometry: BoundingBox) => void;
    onDragEnd?: (position: Point2D) => void;
  }

  let {
    zoomFactor,
    newShape,
    viewRef,
    editable = false,
    imageWidth = 0,
    imageHeight = 0,
    onTransformEnd,
    onDragEnd,
  }: Props = $props();

  let rectComponent: { node: Konva.Rect } | undefined = $state();
  let trComponent: { node: Konva.Transformer } | undefined = $state();

  // Attach transformer to rect when editable
  $effect(() => {
    const tr = trComponent?.node;
    const rect = rectComponent?.node;
    if (editable && tr && rect) {
      tr.nodes([rect]);
      tr.getLayer()?.batchDraw();
    } else if (tr) {
      tr.nodes([]);
    }
  });

  /**
   * Collapse the transformer's scale into the size, and cut the draft at the image's edges so
   * that it does not show reaching past them. The save cuts it again (`buildRectangleSaveShape`):
   * this is what the person sees while resizing.
   */
  function fitToImage(rect: Konva.Rect): BoundingBox {
    const resized = {
      x: rect.x(),
      y: rect.y(),
      width: rect.width() * rect.scaleX(),
      height: rect.height() * rect.scaleY(),
    };
    const inside =
      imageWidth && imageHeight
        ? cutRectToImage(resized, imageWidth, imageHeight, { keepOutside: true })
        : null;
    const geometry = inside ?? resized;
    rect.setAttrs({ ...geometry, scaleX: 1, scaleY: 1 });
    return geometry;
  }

  function handleTransform(e: Konva.KonvaEventObject<Event>) {
    fitToImage(e.target as Konva.Rect);
  }

  function handleTransformEnd(e: Konva.KonvaEventObject<Event>) {
    onTransformEnd?.(fitToImage(e.target as Konva.Rect));
  }

  function handleDragEnd(e: Konva.KonvaEventObject<DragEvent>) {
    const rect = e.target as Konva.Rect;
    onDragEnd?.({ x: rect.x(), y: rect.y() });
  }

  let x = $derived(newShape.status === "creating" ? newShape.x : newShape.attrs.x);
  let y = $derived(newShape.status === "creating" ? newShape.y : newShape.attrs.y);
  let width = $derived(newShape.status === "creating" ? newShape.width : newShape.attrs.width);
  let height = $derived(newShape.status === "creating" ? newShape.height : newShape.attrs.height);
</script>

{#if newShape.viewRef.name === viewRef.name}
  <Group id="drag-rect-group">
    <Rect
      bind:this={rectComponent}
      id="drag-rect"
      {x}
      {y}
      {width}
      {height}
      stroke={DRAFT_LINE_COLOR}
      fill={DRAFT_RECT_FILL_COLOR}
      strokeScaleEnabled={false}
      perfectDrawEnabled={false}
      shadowForStrokeEnabled={false}
      listening={editable}
      draggable={editable}
      ondragend={handleDragEnd}
      ontransform={handleTransform}
      ontransformend={handleTransformEnd}
    />
    {#if editable}
      <Transformer
        bind:this={trComponent}
        rotateEnabled={false}
        keepRatio={false}
        flipEnabled={false}
      />
    {/if}
    {#if x && y}
      <LabelTag
        id="drag-rect-tag"
        {x}
        {y}
        {zoomFactor}
        tooltip={`${Math.round(Math.abs(width))}px x ${Math.round(Math.abs(height))}px`}
        color="white"
      />
    {/if}
  </Group>
{/if}
