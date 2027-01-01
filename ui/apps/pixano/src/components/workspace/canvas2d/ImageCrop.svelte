<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  // The crop of a still image around a shape (UI-93), drawn from the image that the Workspace
  // shows for its view: an ordinary image as it decoded it, a TIFF's included, or a value image on
  // the range and the palette of the view, drawn again each time it is painted again (UI-99).

  import { drawImageCrop } from "./imageCropDrawing";
  import { valuePaintRevision } from "$lib/stores/valueImageStores.svelte";
  import type { ShownViewImage } from "$lib/types/dataset";
  import type { BoundingBox } from "$lib/types/geometry";

  interface Props {
    /** The image that the Workspace shows for the view. */
    image: ShownViewImage;
    /** The part of the image to show, in its pixels: what lies beyond the image shows nothing. */
    crop: BoundingBox;
    /** The size of the crop on the screen, in CSS pixels. */
    width: number;
    height: number;
  }

  let { image, crop, width, height }: Props = $props();

  let canvas = $state<HTMLCanvasElement | undefined>(undefined);

  $effect(() => {
    // A value image is painted again in place on another range or palette.
    if (image.kind === "value") void valuePaintRevision.value;
    if (!canvas) return;
    drawImageCrop(canvas, image, crop, { width, height }, window.devicePixelRatio);
  });
</script>

<!-- A value image is never smoothed, not even by the last scaling to the screen (UI-102). -->
<canvas
  bind:this={canvas}
  class="block shrink-0"
  style:width="{width}px"
  style:height="{height}px"
  style:image-rendering={image.kind === "value" ? "pixelated" : null}
></canvas>
