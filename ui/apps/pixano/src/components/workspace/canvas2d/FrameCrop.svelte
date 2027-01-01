<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  // The crop of a shape on a frame of a video that the app decodes itself (UI-93), whichever
  // frame the video shows: drawn from what the crop keeps of its frame (`frameCropOf`), a value
  // frame painted on the range and the palette of its view, again each time either changes, an
  // ordinary frame as decoded. A frame that cannot show has no crop, and shows nothing (UI-103).

  import ImageCrop from "./ImageCrop.svelte";
  import { frameDisplayOf } from "$lib/stores/valueImageStores.svelte";
  import type { FrameThumbnail, ShownViewImage } from "$lib/types/dataset";
  import type { FrameCropFit } from "$lib/utils/imageCrops";
  import { frameCropOf, type FrameCrop, type FrameCropRequest } from "$lib/utils/videoOperations";
  import { paintedSampleOf } from "$lib/valueImages/valueImageCrops";

  interface Props {
    /** The shape on its frame. */
    thumb: FrameThumbnail;
    /** How the crop fits on the screen: the shape's rectangle in a square, or the preview. */
    fit: FrameCropFit;
  }

  let { thumb, fit }: Props = $props();

  const request = $derived<FrameCropRequest>({
    view: thumb.view,
    frameIndex: thumb.frameIndex,
    frameId: thumb.frameId,
    region: thumb.region,
    fit,
    pixelRatio: typeof window === "undefined" ? 1 : window.devicePixelRatio,
  });
  const key = $derived(JSON.stringify(request));

  // The crop last made, and what it was asked for.
  let made = $state.raw<{ readonly key: string; readonly crop: FrameCrop | null } | null>(null);

  $effect(() => {
    const asked = request;
    const askedKey = key;
    let current = true;
    void frameCropOf(asked).then((crop) => {
      if (current) made = { key: askedKey, crop };
    });
    return () => {
      current = false;
    };
  });

  // The crop of this shape on this frame: none while it is made, rather than another shape's.
  const crop = $derived(made !== null && made.key === key ? made.crop : null);

  // A value frame's crop, painted on the range and the palette of its view as they are now.
  const image = $derived.by((): ShownViewImage | null => {
    if (crop === null) return null;
    if (crop.kind === "ordinary") return crop.image;
    const { range, palette } = frameDisplayOf(crop.shown);
    return paintedSampleOf(crop.shown, range, palette);
  });
</script>

{#if crop !== null && image !== null}
  <ImageCrop {image} crop={crop.crop} width={crop.size.width} height={crop.size.height} />
{/if}
