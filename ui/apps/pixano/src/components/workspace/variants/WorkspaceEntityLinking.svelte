<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  // Imports
  import { Canvas2D } from "$components/workspace/canvas2d";
  import ValueImageNotices from "$components/workspace/ValueImageNotices.svelte";
  import { CircleNotch } from "phosphor-svelte";
  import { untrack } from "svelte";

  import TextAnnotator from "../textAnnotator/TextAnnotator.svelte";
  import { clearRecordImages, showRecordImages } from "$lib/stores/valueImageStores.svelte";
  import {
    annotationColors,
    annotations,
    brushSettings,
    embeddings,
    filters,
    imageSmoothing,
    itemBboxes,
    itemKeypoints,
    itemMasks,
    itemMultiPaths,
    modelsUiStore,
    newShape,
    preAnnotationIsActive,
    selectedTool,
    textSpans,
    textViews,
  } from "$lib/stores/workspaceStores.svelte";
  import type { SelectionTool } from "$lib/tools";
  import type { ImageFilters, Shape } from "$lib/types/shapeTypes";
  import type { WorkspaceViewerItem } from "$lib/types/workspace";
  import {
    CanvasStateOverlay,
    effectProbe,
    Image,
    isImage,
    ResizeHandle,
    TextSpan,
    type LoadedImagesPerView,
  } from "$lib/ui";
  import { imageBoxActions } from "$lib/utils/boxActions";
  import { editModeBlockedReason, enterEditMode, exitEditMode } from "$lib/utils/editMode";
  import { applyNewShapeEditing } from "$lib/utils/entityAnnotationEditing";
  // Import stores and API functions
  import { getTopEntity } from "$lib/utils/entityLookupUtils";
  import { highlightEntity } from "$lib/utils/highlightOperations";
  import { loadImagesFromViews } from "$lib/utils/imageLoadUtils";
  import { clickBesideShapesKeepsFocus, clickEditsBoxes } from "$lib/utils/reviewKeyboard";

  interface Props {
    // Attributes
    selectedItem: WorkspaceViewerItem;
    resize: number;
  }

  interface BrushSettings {
    brushRadius: number;
    lazyRadius: number;
    friction: number;
  }

  let { selectedItem, resize }: Props = $props();

  // Images per view type
  let imagesPerView: LoadedImagesPerView = $state({});
  let loaded: boolean = $state(false); // Loading status of images per view
  let loadError = $state(false);
  let prevSelectedItemId: string = $state("");
  let imageLoadRequestId = 0;
  const hasImages = $derived(Object.keys(imagesPerView).length > 0);

  // utility vars for resizing with slide bar
  let entityLinkingAreaWidth = $state(700); //default width
  let expanding = $state(false);

  const handleCanvasShapeChange = (shape: Shape) => {
    if (shape.status === "creating") return;
    newShape.value = shape;
  };

  const handleTextSpanAreaShapeChange = (shape: import("$lib/ui").Shape) => {
    newShape.value = shape;
  };

  /**
   * Update the images based on the selected item views.
   */
  const updateImages = async (clearExistingViews = false): Promise<void> => {
    const requestId = ++imageLoadRequestId;
    loaded = false;
    clearRecordImages();
    if (clearExistingViews) {
      imagesPerView = {};
    }

    if (!selectedItem.views) {
      imagesPerView = {};
      loaded = true;
      return;
    }

    embeddings.value = {};
    modelsUiStore.update((store) => ({ ...store, yetToLoadEmbedding: true }));
    const image_views = Object.fromEntries(
      Object.entries(selectedItem.views).filter(([, value]) => isImage(value)),
    ) as Record<string, Image>;
    const recordImages = await loadImagesFromViews(image_views, {
      sortKeys: true,
      pixelValues: selectedItem.ui.pixelValues,
    });

    if (requestId !== imageLoadRequestId) return;
    imagesPerView = showRecordImages(selectedItem.ui.datasetId, recordImages);
    loaded = true;
  };

  // Reactive statement to update images when selectedItem changes. A change of the range or of
  // the palette of a value image paints it again from the numbers already loaded (UI-99).
  $effect(() => {
    const selectedItemId = selectedItem?.item?.id ?? "";
    if (selectedItemId !== prevSelectedItemId) {
      prevSelectedItemId = selectedItemId;
      void updateImages(true).catch(() => {
        console.error("Error loading the images.");
        loadError = true;
      });
    }
  });

  // The value images of the record go with the viewer, and so does a record still loading.
  $effect(() => () => {
    imageLoadRequestId += 1;
    clearRecordImages();
  });

  // Reactive statement to update item objects when new shape is being edited and pre-annotation is not active
  $effect(() => {
    const shape = newShape.value;
    const isPreAnnotation = preAnnotationIsActive.value;
    if (shape?.status === "editing" && !isPreAnnotation) {
      untrack(() => {
        effectProbe("EntityLinkingViewer.applyNewShape", {
          status: shape?.status ?? "none",
          preAnnotationIsActive: isPreAnnotation,
        });
        applyNewShapeEditing(shape);
      });
    }
  });

  const handleCreateTemporaryTextSpan = (tempTextSpan: TextSpan) => {
    annotations.update((anns) => [...anns, tempTextSpan]);
  };

  const handleTextSpanClick = (textSpan: TextSpan) => {
    highlightEntity(getTopEntity(textSpan).id, false);
  };

  const expand = (e: MouseEvent) => {
    if (expanding) {
      entityLinkingAreaWidth = Math.max(e.pageX, 180);
    }
  };
</script>

<div
  class="h-full flex"
  onmouseup={() => {
    expanding = false;
  }}
  onmousemove={expand}
  role="tab"
  tabindex="0"
>
  <div class="w-full grow overflow-hidden" style={`max-width: ${entityLinkingAreaWidth}px`}>
    <TextAnnotator
      textViews={textViews.value}
      selectedItemId={selectedItem.item.id}
      colorOf={annotationColors.value.colorOfAnnotation}
      textSpans={textSpans.value}
      newShape={newShape.value}
      onNewShapeChange={handleTextSpanAreaShapeChange}
      onCreateTemporaryTextSpan={handleCreateTemporaryTextSpan}
      onTextSpanClick={handleTextSpanClick}
    />
  </div>
  <ResizeHandle
    ariaLabel="Resize text and image panels"
    onmousedown={() => {
      expanding = true;
    }}
  />
  <div class="overflow-hidden grow relative">
    <ValueImageNotices />
    {#if loaded && hasImages}
      <Canvas2D
        {imagesPerView}
        selectedItemId={selectedItem.item.id}
        colorOf={annotationColors.value.colorOfAnnotation}
        bboxes={itemBboxes.value}
        masks={itemMasks.value}
        multiPaths={itemMultiPaths.value}
        keypoints={itemKeypoints.value}
        filters={filters.value as unknown as ImageFilters}
        canvasSize={entityLinkingAreaWidth + resize}
        imageSmoothing={imageSmoothing.value}
        selectedTool={selectedTool.value}
        brushSettings={brushSettings.value}
        newShape={newShape.value}
        onSelectedToolChange={(tool: SelectionTool) => (selectedTool.value = tool)}
        onNewShapeChange={handleCanvasShapeChange}
        onBrushSettingsChange={(settings: BrushSettings) => (brushSettings.value = settings)}
        canEditBoxes={!preAnnotationIsActive.value && editModeBlockedReason() === null}
        onEditBox={(box) => enterEditMode(box)}
        editBoxOnClick={clickEditsBoxes()}
        keepFocusOnEmptyClick={clickBesideShapesKeepsFocus()}
        onStopEditingBox={exitEditMode}
        getBoxActions={imageBoxActions}
      />
    {:else}
      <div class="w-full h-full bg-canvas"></div>
    {/if}

    {#if loadError}
      <CanvasStateOverlay
        variant="error"
        title="The image could not be loaded"
        message="The media file may be missing or unreachable."
      />
    {:else if !loaded}
      <div class="absolute inset-0 z-10 bg-canvas/95 flex items-center justify-center">
        <CircleNotch weight="regular" class="h-10 w-10 animate-spin stroke-white" />
      </div>
    {/if}
  </div>
</div>
