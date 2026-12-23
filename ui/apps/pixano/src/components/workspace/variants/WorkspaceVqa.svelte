<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  // Imports
  import { Canvas2D } from "$components/workspace/canvas2d";
  import ValueImageNotices from "$components/workspace/ValueImageNotices.svelte";
  import { nanoid } from "nanoid";
  import { untrack } from "svelte";

  import {
    isNewAnswerEvent,
    isUpdatedMessageEvent,
    VqaArea,
    type ContentChangeEvent,
    type DeleteQuestionEvent,
    type GenerateAnswerEvent,
    type StoreQuestionEvent,
    type VqaMessageContext,
  } from "../vqaCanvas";
  import { InteractiveSegmenter } from "$lib/segmentation";
  import {
    createErrorSmartSegmentationUiState,
    createIdleSmartSegmentationUiState,
    createPendingSmartSegmentationUiState,
  } from "$lib/segmentation/smartInferenceStatus";
  import { ensureInferenceRegistryLoaded } from "$lib/services/inferenceService.svelte";
  import {
    inferenceServerStore,
    selectedStaticSegmentationModel,
    vqaModels,
  } from "$lib/stores/inferenceStores.svelte";
  import {
    clearRecordImages,
    modelCallRangeOf,
    showRecordImages,
  } from "$lib/stores/valueImageStores.svelte";
  import {
    completionModelsStore,
    type PixanoInferenceCompletionModel,
  } from "$lib/stores/vqaStores.svelte";
  import {
    addAnswer,
    addQuestion,
    deleteQuestion,
    generateAnswer,
    generateQuestion,
    updateMessageContent,
  } from "$lib/stores/workspaceMutations";
  import {
    annotationColors,
    brushSettings,
    embeddings,
    filters,
    imageSmoothing,
    itemBboxes,
    itemKeypoints,
    itemMasks,
    itemMultiPaths,
    messages,
    modelsUiStore,
    newShape,
    preAnnotationIsActive,
    selectedTool,
    smartSegmentationUiState,
  } from "$lib/stores/workspaceStores.svelte";
  import { ToolType, type InteractiveSegmenterAIInput, type SelectionTool } from "$lib/tools";
  import type { InferenceModelSelection, WireRange } from "$lib/types/inference";
  import {
    ShapeType,
    type ImageFilters,
    type SaveMaskShape,
    type Shape,
  } from "$lib/types/shapeTypes";
  import type { WorkspaceViewerItem } from "$lib/types/workspace";
  import {
    AiProcessingBadge,
    effectProbe,
    Image,
    ResizeHandle,
    type LoadedImagesPerView,
  } from "$lib/ui";
  import { imageBoxActions } from "$lib/utils/boxActions";
  import { editModeBlockedReason, enterEditMode, exitEditMode } from "$lib/utils/editMode";
  import { applyNewShapeEditing } from "$lib/utils/entityAnnotationEditing";
  import { loadImagesFromViews } from "$lib/utils/imageLoadUtils";
  import { clickBesideShapesKeepsFocus, clickEditsBoxes } from "$lib/utils/reviewKeyboard";
  import { rangeToWire } from "$lib/valueImages/exactNumbers";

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

  // utility vars for resizing with slide bar
  let vqaAreaMaxWidth = $state(500); //default width
  const minVqaAreaWidth = 260; //minimum width for VqaArea (less may hide some elements)
  let expanding = $state(false);

  // Images per view type
  let imagesPerView: LoadedImagesPerView = $state({});
  let loaded: boolean = $state(false); // Loading status of images per view
  let prevSelectedItemId: string = $state("");
  let imageLoadRequestId = 0;
  const hasImages = $derived(Object.keys(imagesPerView).length > 0);
  const interactiveSegmenter = new InteractiveSegmenter();
  let smartPreviewMasks = $state<Record<string, SaveMaskShape | null>>({});

  let isGenerating: boolean = $state(false);

  const handleCanvasShapeChange = (shape: Shape) => {
    if (shape.status === "creating") return;

    if (
      selectedTool.value?.type === ToolType.Brush &&
      shape.status === "saving" &&
      shape.type === ShapeType.mask &&
      smartPreviewMasks[shape.viewRef.name]
    ) {
      clearSmartPreview(shape.viewRef.name);
      interactiveSegmenter.clear(shape.viewRef);
      smartSegmentationUiState.value = createIdleSmartSegmentationUiState();
    }

    newShape.value = shape;
  };

  function clearSmartPreview(viewName?: string): void {
    if (viewName) {
      const next = { ...smartPreviewMasks };
      delete next[viewName];
      smartPreviewMasks = next;
      return;
    }
    smartPreviewMasks = {};
  }

  function resetSmartSegmentationFeedback(): void {
    smartSegmentationUiState.value = createIdleSmartSegmentationUiState();
  }

  function consumeResetStateOnNextMicrotask(shape: typeof newShape.value): void {
    queueMicrotask(() => {
      if (newShape.value === shape) {
        newShape.value = { status: "none" };
      }
    });
  }

  function resolveImageSource(viewName: string): {
    width: number;
    height: number;
  } | null {
    const rawView = selectedItem.views?.[viewName];
    if (!rawView || Array.isArray(rawView)) return null;
    const view = rawView as Image;

    return {
      width: Number(view.data.width),
      height: Number(view.data.height),
    };
  }

  async function handleSmartSegmentationRequest(
    requestId: string,
    request: InteractiveSegmenterAIInput,
  ): Promise<void> {
    const modelSelection = selectedStaticSegmentationModel.value;

    if (request.action === "clear") {
      clearSmartPreview(request.viewRef.name);
      interactiveSegmenter.clear(request.viewRef);
      resetSmartSegmentationFeedback();
      return;
    }

    if (request.action === "confirm") {
      const previewMask = smartPreviewMasks[request.viewRef.name];
      if (previewMask) {
        resetSmartSegmentationFeedback();
        newShape.value = previewMask;
      }
      return;
    }

    if (smartSegmentationUiState.value.phase === "pending") {
      return;
    }

    if (!modelSelection) return;

    const image = resolveImageSource(request.viewRef.name);
    if (!image) return;

    smartSegmentationUiState.value = createPendingSmartSegmentationUiState(
      requestId,
      request.viewRef.name,
    );

    try {
      const prediction = await interactiveSegmenter.predictMask({
        datasetId: selectedItem.ui.datasetId,
        viewRef: request.viewRef,
        itemId: selectedItem.item.id,
        image,
        model: modelSelection.name,
        providerName: modelSelection.provider_name,
        // The model reads a value image on the range on which it shows (UI-105).
        range: modelCallRangeOf(request.viewRef.name),
        prompt: {
          points: request.prompt.points.map((point) => ({
            x: point.x,
            y: point.y,
            label: point.label as 0 | 1,
          })),
          box: request.prompt.box
            ? {
                x: request.prompt.box.x,
                y: request.prompt.box.y,
                width: request.prompt.box.width,
                height: request.prompt.box.height,
              }
            : null,
        },
      });

      if (smartSegmentationUiState.value.requestId !== requestId) {
        return;
      }

      resetSmartSegmentationFeedback();
      smartPreviewMasks = {
        ...smartPreviewMasks,
        [request.viewRef.name]: prediction?.previewMask ?? null,
      };
    } catch (error) {
      if (smartSegmentationUiState.value.requestId !== requestId) {
        return;
      }

      smartSegmentationUiState.value = createErrorSmartSegmentationUiState(
        requestId,
        request.viewRef.name,
        error,
      );
    }
  }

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
    const recordImages = await loadImagesFromViews(selectedItem.views as Record<string, Image>, {
      unwrapArrays: true,
      filterImages: true,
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
      clearSmartPreview();
      interactiveSegmenter.clear();
      resetSmartSegmentationFeedback();
      void updateImages(true).catch(() => {
        console.error("Error loading the images.");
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
        effectProbe("VqaViewer.applyNewShape", {
          status: shape?.status ?? "none",
          preAnnotationIsActive: isPreAnnotation,
        });
        applyNewShapeEditing(shape);
      });
    }
  });

  const handleAnswerContentChange = (event: ContentChangeEvent) => {
    if (isNewAnswerEvent(event)) {
      addAnswer(event);
    } else if (isUpdatedMessageEvent(event)) {
      updateMessageContent(event);
    }
  };

  const getImageViewContext = (): Pick<
    VqaMessageContext,
    "recordId" | "viewId" | "entityIds" | "datasetId" | "imageIds" | "imageRanges"
  > | null => {
    const recordId = selectedItem.item.id;
    const datasetId = selectedItem.ui.datasetId;
    const imageIds: string[] = [];
    // The range on which each image shows, which the model reads it on (UI-105).
    const imageRanges: Array<WireRange | null> = [];
    let firstViewId = "";

    for (const [viewName, view] of Object.entries(selectedItem.views)) {
      if (!Array.isArray(view) && typeof view.data.url === "string" && view.data.url !== "") {
        imageIds.push(view.id);
        const range = modelCallRangeOf(viewName);
        imageRanges.push(range === null ? null : rangeToWire(range));
        if (!firstViewId) firstViewId = view.id;
      }
    }

    if (imageIds.length === 0) return null;

    return {
      recordId,
      viewId: firstViewId,
      entityIds: [],
      datasetId,
      imageIds,
      imageRanges,
    };
  };

  const createNewConversationContext = (): VqaMessageContext | null => {
    const baseContext = getImageViewContext();
    if (!baseContext) return null;
    return {
      ...baseContext,
      conversationId: nanoid(22),
    };
  };

  const handleStoreQuestion = (event: StoreQuestionEvent) => {
    const context = createNewConversationContext();
    if (!context) {
      console.error("ERROR: No image view context found for VQA message creation");
      return;
    }

    addQuestion({ newQuestionData: event, context });
  };

  const handleDeleteQuestion = (event: DeleteQuestionEvent) => {
    deleteQuestion(event);
  };

  const handleGenerateAnswer = async (event: GenerateAnswerEvent): Promise<string | null> => {
    const { questionId, completionModel } = event;

    const question = messages.value.find((m) => m.id === questionId);

    if (question === undefined) {
      console.error("ERROR: Message not found");
      return null;
    }
    const imageContext = getImageViewContext();
    return generateAnswer(
      completionModel,
      question,
      imageContext?.datasetId ?? "",
      imageContext?.imageIds ?? [],
      imageContext?.imageRanges,
    );
  };

  const handleGenerateQuestion = async (
    completionModel: InferenceModelSelection,
    questionType: import("$lib/types/dataset").QuestionTypeEnum,
  ) => {
    const context = createNewConversationContext();
    if (!context) {
      console.error("ERROR: No image view context found for VQA question generation");
      return null;
    }
    return generateQuestion(completionModel, context, questionType);
  };

  const expand = (e: MouseEvent) => {
    if (expanding) {
      vqaAreaMaxWidth = Math.max(e.pageX, minVqaAreaWidth);
    }
  };

  $effect(() => {
    const toolType = selectedTool.value?.type;
    if (toolType === ToolType.InteractiveSegmenter || toolType === ToolType.Brush) return;
    untrack(() => {
      clearSmartPreview();
      interactiveSegmenter.clear();
      resetSmartSegmentationFeedback();
    });
  });

  $effect(() => {
    void selectedStaticSegmentationModel.value;
    untrack(() => {
      clearSmartPreview();
      interactiveSegmenter.clear();
      resetSmartSegmentationFeedback();
    });
  });

  $effect(() => {
    const shape = newShape.value;
    if (shape.status !== "none" || !shape.shouldReset) return;

    untrack(() => {
      if (shape.resetReason === "save-confirmed" && shape.resetShapeType === ShapeType.mask) {
        const viewRef = shape.resetViewRef;
        if (viewRef) {
          clearSmartPreview(viewRef.name);
          interactiveSegmenter.clear(viewRef);
          resetSmartSegmentationFeedback();
        }
      }
      consumeResetStateOnNextMicrotask(shape);
    });
  });

  $effect(() => {
    untrack(() => {
      void ensureInferenceRegistryLoaded();
    });
  });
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
  <div class="w-full grow overflow-hidden" style={`max-width: ${vqaAreaMaxWidth}px`}>
    <VqaArea
      messages={messages.value}
      inferenceServer={inferenceServerStore.value}
      vqaModels={vqaModels.value}
      completionModels={completionModelsStore.value}
      onCompletionModelsChange={(models: PixanoInferenceCompletionModel[]) => {
        completionModelsStore.value = models;
      }}
      onAnswerContentChange={handleAnswerContentChange}
      onStoreQuestion={handleStoreQuestion}
      onGenerateAnswer={handleGenerateAnswer}
      onDeleteQuestion={handleDeleteQuestion}
      onGenerateQuestion={handleGenerateQuestion}
    />
  </div>
  <ResizeHandle
    ariaLabel="Resize VQA and image panels"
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
        canvasSize={vqaAreaMaxWidth + resize}
        imageSmoothing={imageSmoothing.value}
        selectedTool={selectedTool.value}
        brushSettings={brushSettings.value}
        newShape={newShape.value}
        {smartPreviewMasks}
        smartInferenceStatus={smartSegmentationUiState.value}
        showSmartPromptCursorOverlay={true}
        onSelectedToolChange={(tool: SelectionTool) => (selectedTool.value = tool)}
        onNewShapeChange={handleCanvasShapeChange}
        onBrushSettingsChange={(settings: BrushSettings) => (brushSettings.value = settings)}
        onAIRequest={(requestId, request) => {
          void handleSmartSegmentationRequest(requestId, request);
        }}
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

    {#if !loaded}
      <div class="absolute inset-0 z-10 bg-canvas/95 flex items-center justify-center">
        <AiProcessingBadge message="Loading images..." />
      </div>
    {/if}
  </div>
</div>
{#if isGenerating}
  <AiProcessingBadge overlay message="Processing..." />
{/if}
