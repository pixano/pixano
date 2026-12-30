<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  // Imports
  import { Canvas2D } from "$components/workspace/canvas2d";
  import ValueImageNotices from "$components/workspace/ValueImageNotices.svelte";
  import { untrack } from "svelte";

  import TimelinePanel from "../VideoPlayer/TimelinePanel.svelte";
  import {
    resolveVideoMaskResetAction,
    shouldClearVideoMaskSessionOnToolSwitch,
    shouldHydrateVideoPreview,
  } from "./videoMaskSessionLifecycle";
  import { buildCurrentSequenceFrameLocatorsByView } from "./videoSequenceFrameRefs";
  import { navigating } from "$app/state";
  import { annotationEntityId, type AnnotationColorFn } from "$lib/coloring/colorResolver";
  import { saveMaskShapeToTrackingOutput } from "$lib/segmentation/maskNormalization";
  import {
    createErrorSmartSegmentationUiState,
    createIdleSmartSegmentationUiState,
    createPendingSmartSegmentationUiState,
  } from "$lib/segmentation/smartInferenceStatus";
  import {
    pixanoInferenceToValidateTrackingMasks,
    selectedVideoSegmentationModel,
  } from "$lib/stores/inferenceStores.svelte";
  import { timelineAddInViewTarget } from "$lib/stores/timelineInspectorStore.svelte";
  import {
    detectionTrackColorById,
    resetTrackingByDetectionSession,
    trackingByDetectionPreviewBBoxes,
    trackingByDetectionSession,
  } from "$lib/stores/trackingByDetectionStore.svelte";
  import {
    addTrackingKeyframe,
    beginVosPendingInterval,
    cancelTrackingSession,
    commitVosInterval,
    confirmPendingKeyframe,
    discardPendingKeyframe,
    failVosPendingInterval,
    finalizeTrackingSession,
    hasPendingKeyframe,
    isAwaitingNewSegmentKeyframe,
    isTracking,
    isVosSessionActive,
    pendingKeyframeIndex,
    resetVosSession,
    setPendingKeyframe,
    setVosAnchor,
    startNewTrackingSegment,
    startNewVosSegment,
    startTrackingSession,
    trackingPreviewBBoxes,
    trackingSession,
    vosAnchorFrameIndex,
    vosSession,
    vosTrackedMasks,
  } from "$lib/stores/trackingStore.svelte";
  import { viewCallRangeOf } from "$lib/stores/valueImageStores.svelte";
  import {
    currentFrameIndex,
    currentItemId,
    imagesPerView,
    lastFrameIndex,
    playbackState,
    resetVideoStores,
    videoViewNames,
  } from "$lib/stores/videoStores.svelte";
  import {
    annotationColors,
    annotations,
    brushSettings,
    current_itemBBoxes,
    current_itemKeypoints,
    current_itemMasks,
    current_itemMultiPaths,
    entities,
    imageSmoothing,
    newShape,
    selectedTool,
    smartSegmentationUiState,
  } from "$lib/stores/workspaceStores.svelte";
  import {
    ToolType,
    vosTool,
    type InteractiveSegmenterAIInput,
    type SelectionTool,
  } from "$lib/tools";
  import { Sam2VideoTracker } from "$lib/trackers";
  import { createTrackingJobRunner, type ActiveTrackingJob } from "$lib/tracking/trackingJobRunner";
  import type { VideoTrackingJobStatus } from "$lib/types/inference";
  import type { WorkspaceViewerItem } from "$lib/types/workspace";
  import { toLegacyReference } from "$lib/types/workspaceLocators";
  import {
    AiProcessingBadge,
    ResizeHandle,
    SequenceFrame,
    ShapeType,
    type EditShape,
    type SaveMaskShape,
  } from "$lib/ui";
  import { videoBoxActions } from "$lib/utils/boxActions";
  import { editModeBlockedReason, enterEditMode, exitEditMode } from "$lib/utils/editMode";
  import {
    tryHighlightSelectionShape,
    updateExistingAnnotation,
  } from "$lib/utils/entityAnnotationEditing";
  import { scrollIntoView } from "$lib/utils/highlightOperations";
  import { saveTo } from "$lib/utils/saveItemUtils";
  import { videoFrameSourcesOf } from "$lib/utils/videoFrameBudget";
  import { toggleFusionEntity } from "$lib/utils/videoFusion";
  import { endVideoFrames, loadInitialFrames, setBufferSpecs } from "$lib/utils/videoOperations";
  import { editKeyItemInTracklet } from "$lib/utils/videoShapeEditing";
  import { commitNormalizedWorkspaceRuntime } from "$lib/utils/workspaceRuntimeMutations";

  interface Props {
    selectedItem: WorkspaceViewerItem;
    resize: number;
  }

  interface BrushSettings {
    brushRadius: number;
    lazyRadius: number;
    friction: number;
  }

  let { selectedItem, resize }: Props = $props();

  $effect(() => {
    if (selectedItem) {
      currentFrameIndex.value = 0;
    }
  });

  let inspectorMaxHeight = $state(250);
  let expanding = $state(false);
  let isLoaded = $state(false);
  let loadingCycle = 0;
  let lastLoadedVideoKey = "";
  let sam2Tracker = $state<Sam2VideoTracker | null>(null);
  let smartPreviewMasks = $state<Record<string, SaveMaskShape | null>>({});
  let activeVosJob = $state<ActiveTrackingJob | null>(null);
  const isRouteLoading = $derived(navigating.from !== null);
  // The object armed from the timeline, while the session draws in its camera.
  const addingInView = $derived.by(() => {
    const target = timelineAddInViewTarget.value;
    return target && trackingSession.value.tracker?.viewName === target.viewName ? target : null;
  });
  const TRACKING_JOB_POLL_MS = 500;

  function getSequenceFrameViews(item: WorkspaceViewerItem): Record<string, SequenceFrame[]> {
    const entries = Object.entries(item.views).flatMap(([viewName, view]) => {
      if (!Array.isArray(view) || view.length === 0) {
        return [];
      }
      return [[viewName, view as SequenceFrame[]] as const];
    });
    return Object.fromEntries(entries);
  }

  function clearSmartPreview(viewName?: string): void {
    untrack(() => {
      if (viewName) {
        if (!(viewName in smartPreviewMasks)) return;
        const next = { ...smartPreviewMasks };
        delete next[viewName];
        smartPreviewMasks = next;
        return;
      }

      if (Object.keys(smartPreviewMasks).length === 0) return;
      smartPreviewMasks = {};
    });
  }

  function setSmartPreview(viewName: string, mask: SaveMaskShape): void {
    untrack(() => {
      if (smartPreviewMasks[viewName] === mask) return;
      smartPreviewMasks = {
        ...smartPreviewMasks,
        [viewName]: mask,
      };
    });
  }

  function resetSmartTracking(): void {
    void vosJobRunner.cancelActive();
    clearSmartPreview();
    sam2Tracker?.clear();
    sam2Tracker = null;
    resetVosSession();
    smartSegmentationUiState.value = createIdleSmartSegmentationUiState();
    pixanoInferenceToValidateTrackingMasks.value = [];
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

  function resolveFrameSources(viewName: string) {
    const frames = selectedItem.views?.[viewName] as SequenceFrame[] | undefined;
    if (!Array.isArray(frames)) return [];
    return frames.map((frame) => ({
      frameIndex: Number(frame.data.frame_index),
      viewRef: { id: frame.id, name: viewName },
      width: Number(frame.data.width),
      height: Number(frame.data.height),
    }));
  }

  function resolveFrameIndex(viewRef: { id: string; name: string }): number | null {
    const frames = selectedItem.views?.[viewRef.name] as SequenceFrame[] | undefined;
    if (!Array.isArray(frames)) return null;
    const frame = frames.find((candidate) => candidate.id === viewRef.id);
    return frame ? Number(frame.data.frame_index) : null;
  }

  function resolveViewRefByFrameIndex(
    viewName: string,
    frameIndex: number,
  ): { id: string; name: string } | null {
    const frames = selectedItem.views?.[viewName] as SequenceFrame[] | undefined;
    if (!Array.isArray(frames)) return null;
    const frame = frames.find((candidate) => Number(candidate.data.frame_index) === frameIndex);
    return frame ? { id: frame.id, name: viewName } : null;
  }

  const currentSequenceFrameLocatorsByView = $derived.by(() => {
    const frameIndex = currentFrameIndex.value;
    return buildCurrentSequenceFrameLocatorsByView(getSequenceFrameViews(selectedItem), frameIndex);
  });

  const currentSequenceFrameRefsByView = $derived.by(() => {
    return Object.fromEntries(
      Object.entries(currentSequenceFrameLocatorsByView).map(([logicalName, locator]) => [
        logicalName,
        toLegacyReference(locator),
      ]),
    );
  });

  const vosJobRunner = createTrackingJobRunner({
    pollMs: TRACKING_JOB_POLL_MS,
    onActiveChange: (active) => {
      activeVosJob = active;
    },
  });

  function runVosTrackingJob({
    requestId,
    viewName,
    tracker,
    kind,
    submit,
  }: {
    requestId: string;
    viewName: string;
    tracker: Sam2VideoTracker;
    kind: "preview" | "interval";
    submit: () => Promise<VideoTrackingJobStatus | null>;
  }): Promise<VideoTrackingJobStatus | null> {
    return vosJobRunner.run({
      requestId,
      kind,
      viewName,
      submit,
      getStatus: (jobId) => tracker.getTrackingJobStatus(jobId),
      cancel: (jobId) => tracker.cancelTrackingJob(jobId),
    });
  }

  function getOrCreateTracker(viewName: string): Sam2VideoTracker | null {
    const frameSources = resolveFrameSources(viewName);
    if (frameSources.length === 0) {
      return null;
    }

    // Its calls read the value frames of the view on the view's range (UI-105).
    const tracker =
      sam2Tracker && sam2Tracker.viewName === viewName
        ? sam2Tracker
        : new Sam2VideoTracker(
            selectedItem.ui.datasetId,
            selectedItem.item.id,
            viewName,
            undefined,
            undefined,
            () => viewCallRangeOf(viewName),
          );
    tracker.setFrameSources(frameSources);
    sam2Tracker = tracker;
    return tracker;
  }

  function buildTrackerPrompt(
    prompt: InteractiveSegmenterAIInput["prompt"] | null,
    mask: SaveMaskShape | null,
  ) {
    return {
      points:
        prompt?.points.map((point) => ({
          x: point.x,
          y: point.y,
          label: point.label as 0 | 1,
        })) ?? [],
      box: prompt?.box
        ? {
            x: prompt.box.x,
            y: prompt.box.y,
            width: prompt.box.width,
            height: prompt.box.height,
          }
        : null,
      mask,
    };
  }

  function syncVosTrackingOutputs(): void {
    pixanoInferenceToValidateTrackingMasks.value = vosTrackedMasks.value;
  }

  function getCurrentVosSaveMask(): SaveMaskShape | null {
    const tracker = sam2Tracker;
    const currentMask = tracker?.interpolateAt(currentFrameIndex.value)?.data.mask ?? null;
    if (currentMask) {
      return currentMask;
    }
    return vosSession.value.anchor?.mask ?? null;
  }

  async function handleVosTrack(): Promise<void> {
    const modelSelection = selectedVideoSegmentationModel.value;
    const anchor = vosSession.value.anchor;
    if (!modelSelection || !anchor) return;

    const targetFrame = currentFrameIndex.value;
    if (targetFrame <= anchor.frameIndex) {
      smartSegmentationUiState.value = createErrorSmartSegmentationUiState(
        `vos-track-${Date.now()}`,
        anchor.viewRef.name,
        new Error("Tracking currently supports only later end frames."),
      );
      return;
    }

    const requestId = `vos-track-${Date.now()}`;
    beginVosPendingInterval({
      requestId,
      startFrame: anchor.frameIndex,
      endFrame: targetFrame,
      direction: "forward",
    });
    smartSegmentationUiState.value = createPendingSmartSegmentationUiState(
      requestId,
      anchor.viewRef.name,
      "Tracking in progress...",
    );

    const tracker = getOrCreateTracker(anchor.viewRef.name);
    if (!tracker) {
      failVosPendingInterval(requestId);
      smartSegmentationUiState.value = createErrorSmartSegmentationUiState(
        requestId,
        anchor.viewRef.name,
        new Error(`Could not resolve the current SequenceFrame for view '${anchor.viewRef.name}'.`),
      );
      return;
    }

    const keyframe = {
      frameIndex: anchor.frameIndex,
      viewRef: anchor.viewRef,
      objectId: 1,
      model: modelSelection.name,
      providerName: modelSelection.provider_name,
      itemId: selectedItem.item.id,
      prompt: buildTrackerPrompt(anchor.prompt, anchor.sourceKind === "mask" ? anchor.mask : null),
      mask: anchor.mask,
    };

    tracker.addKeyframe(keyframe);

    try {
      const jobStatus = await runVosTrackingJob({
        requestId,
        viewName: anchor.viewRef.name,
        tracker,
        kind: "interval",
        submit: () => tracker.submitPropagateIntervalJob(anchor.frameIndex, targetFrame, keyframe),
      });

      if (smartSegmentationUiState.value.requestId !== requestId) {
        return;
      }

      if (!jobStatus || jobStatus.status === "canceled") {
        return;
      }

      if (jobStatus.status !== "completed") {
        throw new Error(jobStatus.detail ?? "Tracking job failed.");
      }

      tracker.applyTrackingResult(jobStatus.data, keyframe);
      const targetMask = tracker.interpolateAt(targetFrame)?.data.mask ?? null;
      const targetViewRef = resolveViewRefByFrameIndex(anchor.viewRef.name, targetFrame);
      const intervalOutputs = tracker.getTrackingOutputsInRange(anchor.frameIndex, targetFrame);
      if (!targetMask || !targetViewRef || intervalOutputs.length === 0) {
        failVosPendingInterval(requestId);
        smartSegmentationUiState.value = createErrorSmartSegmentationUiState(
          requestId,
          anchor.viewRef.name,
          new Error("Tracking did not return any masks for the requested interval."),
        );
        return;
      }

      commitVosInterval({
        requestId,
        outputs: intervalOutputs,
        nextAnchor: {
          frameIndex: targetFrame,
          viewRef: targetViewRef,
          sourceKind: "mask",
          prompt: null,
          mask: targetMask,
        },
      });
      syncVosTrackingOutputs();
      resetSmartSegmentationFeedback();

      const currentMask = tracker.interpolateAt(currentFrameIndex.value)?.data.mask ?? targetMask;
      setSmartPreview(anchor.viewRef.name, currentMask);
    } catch (error) {
      if (smartSegmentationUiState.value.requestId !== requestId) {
        return;
      }

      failVosPendingInterval(requestId);
      smartSegmentationUiState.value = createErrorSmartSegmentationUiState(
        requestId,
        anchor.viewRef.name,
        error,
      );
    }
  }

  async function handleSmartSegmentationRequest(
    requestId: string,
    request: InteractiveSegmenterAIInput,
  ): Promise<void> {
    if (request.action === "clear") {
      resetSmartTracking();
      return;
    }

    const isVos = selectedTool.value?.type === ToolType.VOS;
    if (isVos && !isVosSessionActive.value && isTracking.value) {
      cancelTrackingSession();
    }
    const modelSelection = selectedVideoSegmentationModel.value;
    if (!modelSelection) return;

    if (request.action === "confirm") {
      if (isVos) {
        return;
      }

      const previewMask = smartPreviewMasks[request.viewRef.name];
      if (!previewMask) return;
      newShape.value = previewMask;
      return;
    }

    const frameIndex = resolveFrameIndex(request.viewRef);
    const tracker = getOrCreateTracker(request.viewRef.name);
    if (!tracker || frameIndex === null) {
      smartSegmentationUiState.value = createErrorSmartSegmentationUiState(
        requestId,
        request.viewRef.name,
        new Error(
          `Could not resolve the current SequenceFrame for view '${request.viewRef.name}'.`,
        ),
      );
      return;
    }

    smartSegmentationUiState.value = createPendingSmartSegmentationUiState(
      requestId,
      request.viewRef.name,
      "Tracking in progress...",
    );

    try {
      const keyframe = {
        frameIndex,
        viewRef: request.viewRef,
        objectId: 1,
        model: modelSelection.name,
        providerName: modelSelection.provider_name,
        itemId: selectedItem.item.id,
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
      };

      const jobStatus = await runVosTrackingJob({
        requestId,
        viewName: request.viewRef.name,
        tracker,
        kind: "preview",
        submit: () => tracker.submitPredictKeyframeJob(keyframe),
      });

      if (smartSegmentationUiState.value.requestId !== requestId) {
        return;
      }

      if (!jobStatus || jobStatus.status === "canceled") {
        return;
      }

      if (jobStatus.status !== "completed") {
        throw new Error(jobStatus.detail ?? "Tracking job failed.");
      }

      const previewMask = tracker.applyTrackingResult(jobStatus.data, keyframe)[0] ?? null;
      if (!previewMask) {
        throw new Error("Tracking did not return a mask for the prompted frame.");
      }
      const previewOutput =
        tracker.getTrackingOutputsInRange(frameIndex, frameIndex)[0] ??
        saveMaskShapeToTrackingOutput(previewMask, frameIndex, {
          modelName: modelSelection.name,
          providerName: modelSelection.provider_name,
        });

      resetSmartSegmentationFeedback();
      setSmartPreview(request.viewRef.name, previewMask);

      if (isVos) {
        setVosAnchor({
          frameIndex,
          viewRef: request.viewRef,
          sourceKind: "prompt",
          prompt: request.prompt,
          mask: previewMask,
          output: previewOutput,
        });
        syncVosTrackingOutputs();
      }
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

  const handleCanvasShapeChange = (shape: import("$lib/ui").Shape) => {
    // Draft creation now stays local in Canvas2D and should not trigger store churn.
    if (shape.status === "creating") return;

    // Intercept bbox saves to start/extend a tracking session
    if (shape.status === "saving" && shape.type === ShapeType.bbox) {
      if (!isTracking.value && isVosSessionActive.value) {
        resetSmartTracking();
      }

      const saveShape = shape;
      const { viewRef, itemId, imageWidth, imageHeight, attrs } = saveShape;

      if (!isTracking.value) {
        // Drawing a new track ends edit mode: the session owns every box edit from now on.
        exitEditMode();
        startTrackingSession(viewRef.name, viewRef, itemId, imageWidth, imageHeight);
      }

      if (hasPendingKeyframe.value) discardPendingKeyframe();

      const normalizedCoords: [number, number, number, number] = [
        attrs.x / imageWidth,
        attrs.y / imageHeight,
        attrs.width / imageWidth,
        attrs.height / imageHeight,
      ];
      addTrackingKeyframe(currentFrameIndex.value, normalizedCoords);

      // Prevent SaveShapeForm from appearing
      newShape.value = { status: "none", shouldReset: true };
      return;
    }

    newShape.value = shape;
  };

  // ─── Video loading ──────────────────────────────────────────────────────────

  $effect(() => {
    const nextItemId = selectedItem?.item?.id;
    if (!nextItemId) return;

    const datasetId = selectedItem.ui.datasetId;
    const nextViews = getSequenceFrameViews(selectedItem);
    const viewNames = Object.keys(nextViews);
    const longestView = viewNames.length
      ? Math.max(...Object.values(nextViews).map((view) => view.length))
      : 0;
    const nextLoadKey = `${nextItemId}:${viewNames.map((viewName) => `${viewName}:${nextViews[viewName].length}`).join("|")}`;
    if (!viewNames.length || longestView <= 0) {
      // A load of the record before ends with nothing to show, and its frames go.
      loadingCycle += 1;
      lastLoadedVideoKey = "";
      isLoaded = false;
      resetSmartTracking();
      resetTrackingByDetectionSession();
      endVideoFrames();
      resetVideoStores();
      return;
    }
    if (nextLoadKey === lastLoadedVideoKey) return;
    lastLoadedVideoKey = nextLoadKey;

    untrack(() => {
      const cycle = ++loadingCycle;

      clearInterval(playbackState.value.intervalId);
      playbackState.update((old) => ({
        ...old,
        intervalId: 0,
        isLoaded: false,
        isBuffering: false,
      }));
      isLoaded = false;
      resetSmartTracking();
      resetTrackingByDetectionSession();

      currentItemId.value = nextItemId;
      videoViewNames.value = viewNames;

      lastFrameIndex.value = longestView - 1;
      // The frames of each view, planned by what their rows tell (UI-104).
      setBufferSpecs({
        datasetId,
        views: videoFrameSourcesOf(nextViews),
        pixelValues: selectedItem.ui.pixelValues,
      });

      void loadInitialFrames(datasetId)
        .then(() => {
          if (cycle !== loadingCycle) return;
          isLoaded = true;
          playbackState.update((old) => ({ ...old, isLoaded: true, isBuffering: false }));
        })
        .catch((error) => {
          if (cycle !== loadingCycle) return;
          console.error("Failed to load initial video frames", error);
          isLoaded = false;
          playbackState.update((old) => ({ ...old, isLoaded: false, isBuffering: false }));
        });
    });
  });

  // The workspace closes: the frames of its video go, and its worker removes them from disk. The
  // effect reads nothing, so that it runs its cleanup only when the workspace closes.
  $effect(() => () => {
    loadingCycle += 1;
    endVideoFrames();
  });

  // ─── Shape editing ──────────────────────────────────────────────────────────

  const updateOrCreateShape = (shape: EditShape) => {
    if (tryHighlightSelectionShape(shape, annotations.value)) {
      newShape.value = { status: "none" };
      return;
    }

    if (shape.type === ShapeType.bbox || shape.type === ShapeType.keypoints) {
      const { objects, save_data } = editKeyItemInTracklet(
        annotations.value,
        shape,
        currentFrameIndex.value,
        current_itemBBoxes.value,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        current_itemKeypoints.value as any,
      );
      commitNormalizedWorkspaceRuntime(objects, entities.value);
      // A ghost materialises into a keyframe of the same track, so a track in edit
      // mode stays editable on this frame without further bookkeeping.
      if (save_data) saveTo(save_data.change_type, save_data.data);
    } else {
      annotations.update((objects) => updateExistingAnnotation(objects, shape));
    }
    newShape.value = { status: "none" };
  };

  $effect(() => {
    const editingShape = newShape.value;
    if (!editingShape || editingShape.status !== "editing") return;
    // Detach the edit from the store's reactive proxy before it reaches the stores:
    // its coords array is copied as-is into the annotation (applyEditedShapeData,
    // cloneForFrame), and the next ghost derivation structuredClones that annotation,
    // which throws on a proxy and freezes the workspace (GitHub #752).
    const shape = $state.snapshot(editingShape);

    const toolType = selectedTool.value?.type ?? ToolType.Pan;
    untrack(() => {
      // Edit-during-tracking: stage as pending keyframe (user confirms with T)
      // editCoords from BBox2D are already normalized [0,1]
      if (isTracking.value && shape.type === ShapeType.bbox) {
        const editCoords = (shape as EditShape & { coords: number[] }).coords;
        setPendingKeyframe(currentFrameIndex.value, [
          editCoords[0],
          editCoords[1],
          editCoords[2],
          editCoords[3],
        ]);
        newShape.value = { status: "none" };
        return;
      }

      if (toolType !== ToolType.Fusion) {
        updateOrCreateShape(shape);
      } else {
        if (shape.top_entity_id) {
          scrollIntoView(shape.top_entity_id);
        }
      }
    });
  });

  // ─── Inspector resize ───────────────────────────────────────────────────────

  const expand = (e: MouseEvent) => {
    if (expanding) {
      inspectorMaxHeight = document.body.scrollHeight - e.pageY;
    }
  };

  // ─── Fusion merge (passed to Canvas2D) ──────────────────────────────────────

  const merge = (clickedAnn: import("$lib/ui").Annotation) => {
    if (selectedTool.value?.type === ToolType.Fusion) {
      toggleFusionEntity(clickedAnn);
    }
  };

  // ─── Tracking: merged bboxes (existing + preview) ─────────────────────────

  const mergedBBoxes = $derived([
    ...(current_itemBBoxes.value ?? []),
    ...(newShape.value?.status === "saving" ? [] : trackingPreviewBBoxes.value),
    ...trackingByDetectionPreviewBBoxes.value,
  ]);

  // Proposed tracks are not entities yet: their preview boxes get their own palette colours.
  const canvasColorOf = $derived.by((): AnnotationColorFn => {
    const colorOfAnnotation = annotationColors.value.colorOfAnnotation;
    const detectionColors = detectionTrackColorById.value;
    return (target) => detectionColors.get(annotationEntityId(target)) ?? colorOfAnnotation(target);
  });

  // ─── Tracking: keyboard handler ───────────────────────────────────────────

  const handleTrackingKeydown = (event: KeyboardEvent) => {
    const isVos = selectedTool.value?.type === ToolType.VOS;
    if (!isTracking.value && !isVos) return;
    const tag = (event.target as HTMLElement)?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;

    if (event.key === "n" || event.key === "N") {
      event.preventDefault();
      event.stopImmediatePropagation();
      if (isVos) {
        if (smartSegmentationUiState.value.phase === "pending") return;
        startNewVosSegment();
        return;
      }
      if (hasPendingKeyframe.value) confirmPendingKeyframe();
      startNewTrackingSegment();
      return;
    }
    if (event.key === "t" || event.key === "T") {
      if (isVos) {
        event.preventDefault();
        event.stopImmediatePropagation();
        void handleVosTrack();
        return;
      }

      if (hasPendingKeyframe.value) {
        event.preventDefault();
        event.stopImmediatePropagation();
        confirmPendingKeyframe();
        return;
      }
      return; // no pending → let Canvas2D handle T for rectangle draft
    }
    if (event.key === "Enter") {
      if (isVos) {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (smartSegmentationUiState.value.phase === "pending") return;
        const saveMask = getCurrentVosSaveMask();
        if (!saveMask || vosTrackedMasks.value.length === 0) return;
        syncVosTrackingOutputs();
        newShape.value = saveMask;
        return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      if (hasPendingKeyframe.value) confirmPendingKeyframe();
      const saveShape = finalizeTrackingSession();
      if (saveShape) newShape.value = saveShape;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      if (isVos) {
        event.stopImmediatePropagation();
        resetSmartTracking();
        return;
      }
      cancelTrackingSession();
    }
  };

  // ─── Tracking: discard pending edit on frame change ─────────────────────

  $effect(() => {
    const currentFrame = currentFrameIndex.value;
    const pendingFrame = pendingKeyframeIndex.value;
    if (pendingFrame !== null && pendingFrame !== currentFrame) {
      untrack(() => discardPendingKeyframe());
    }
  });

  // ─── Tracking: cancel on tool switch away from Rectangle ──────────────────

  $effect(() => {
    const toolType = selectedTool.value?.type;
    if (isTracking.value && toolType !== ToolType.Rectangle) {
      untrack(() => cancelTrackingSession());
    }
  });

  $effect(() => {
    const toolType = selectedTool.value?.type;
    if (
      !shouldClearVideoMaskSessionOnToolSwitch(toolType, {
        isVosSessionActive: isVosSessionActive.value,
        hasTracker: sam2Tracker !== null,
        hasActiveJob: activeVosJob !== null,
      })
    )
      return;

    untrack(() => {
      resetSmartTracking();
    });
  });

  $effect(() => {
    void selectedVideoSegmentationModel.value;
    untrack(() => {
      resetSmartTracking();
    });
  });

  $effect(() => {
    const shape = newShape.value;
    if (shape.status !== "none" || !shape.shouldReset) return;

    untrack(() => {
      const resetAction = resolveVideoMaskResetAction(shape, {
        isVosSessionActive: isVosSessionActive.value,
        hasTracker: sam2Tracker !== null,
        hasActiveJob: activeVosJob !== null,
      });
      if (resetAction === "reset-smart-tracking") {
        resetSmartTracking();
      } else if (resetAction === "clear-preview") {
        clearSmartPreview(shape.resetViewRef?.name);
        resetSmartSegmentationFeedback();
      }
      consumeResetStateOnNextMicrotask(shape);
    });
  });

  $effect(() => {
    const toolType = selectedTool.value?.type;
    const tracker = sam2Tracker;
    const frameIndex = currentFrameIndex.value;
    const anchor = vosSession.value.anchor;
    const activeViewName = anchor?.viewRef.name ?? tracker?.viewName ?? null;
    if (
      !shouldHydrateVideoPreview(toolType, {
        isVosSessionActive: isVosSessionActive.value,
        hasTracker: tracker !== null,
        hasActiveJob: activeVosJob !== null,
      })
    ) {
      if (activeViewName) {
        untrack(() => {
          clearSmartPreview(activeViewName);
        });
      }
      return;
    }
    if (!activeViewName) return;

    const interpolated = tracker?.interpolateAt(frameIndex) ?? null;
    if (interpolated) {
      setSmartPreview(activeViewName, interpolated.data.mask);
      return;
    }

    if (anchor && anchor.viewRef.name === activeViewName && anchor.frameIndex === frameIndex) {
      setSmartPreview(activeViewName, anchor.mask);
      return;
    }

    clearSmartPreview(activeViewName);
  });
</script>

<svelte:window onkeydown={handleTrackingKeydown} />

<section
  class="h-full w-full flex flex-col"
  onmouseup={() => {
    expanding = false;
  }}
  onmousemove={expand}
  role="tab"
  tabindex="0"
>
  <div class="overflow-hidden grow relative">
    <ValueImageNotices />
    {#if !isRouteLoading && isLoaded && current_itemBBoxes.value && current_itemKeypoints.value}
      <Canvas2D
        confirmKeys={["t", "T"]}
        selectedItemId={selectedItem.item.id}
        imagesPerView={imagesPerView.value}
        colorOf={canvasColorOf}
        bboxes={mergedBBoxes}
        masks={current_itemMasks.value}
        multiPaths={current_itemMultiPaths.value}
        keypoints={current_itemKeypoints.value}
        canvasSize={inspectorMaxHeight + resize}
        enableRenderCache={false}
        isPlaybackActive={playbackState.value.intervalId !== 0}
        imageSmoothing={imageSmoothing.value}
        selectedTool={selectedTool.value}
        brushSettings={brushSettings.value}
        newShape={newShape.value}
        {smartPreviewMasks}
        smartInferenceStatus={smartSegmentationUiState.value}
        showSmartPromptCursorOverlay={true}
        {currentSequenceFrameRefsByView}
        onSelectedToolChange={(tool: SelectionTool) => {
          selectedTool.value =
            tool.type === ToolType.InteractiveSegmenter
              ? { ...vosTool, promptMode: tool.promptMode }
              : tool;
        }}
        onNewShapeChange={(shape) => {
          handleCanvasShapeChange(shape as import("$lib/ui").Shape);
        }}
        onBrushSettingsChange={(settings: BrushSettings) => {
          brushSettings.value = settings;
        }}
        onAIRequest={(requestId, request) => {
          void handleSmartSegmentationRequest(requestId, request);
        }}
        {merge}
        canEditBoxes={editModeBlockedReason() === null}
        onEditBox={(box) => enterEditMode(box)}
        onStopEditingBox={exitEditMode}
        getBoxActions={videoBoxActions}
      />
      {#if playbackState.value.isBuffering}
        <div class="absolute inset-0 z-10 flex items-center justify-center pointer-events-none">
          <AiProcessingBadge message="Buffering next frames..." />
        </div>
      {/if}
      {#if trackingByDetectionSession.value.phase === "review"}
        <div
          class="absolute top-2 left-1/2 -translate-x-1/2 z-20 flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-primary/30 bg-primary/10 px-3 py-1.5 text-xs text-foreground shadow-elevation-1 backdrop-blur-md pointer-events-none select-none"
        >
          Proposed tracks — keep or discard them in the inspector, then accept
        </div>
      {/if}
      {#if timelineAddInViewTarget.value && !isTracking.value && selectedTool.value?.type === ToolType.Rectangle}
        <div
          class="absolute top-2 left-1/2 -translate-x-1/2 z-20 flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-primary/30 bg-primary/10 px-3 py-1.5 text-xs text-foreground shadow-elevation-1 backdrop-blur-md pointer-events-none select-none"
        >
          Draw a box in <span class="font-semibold">{timelineAddInViewTarget.value.viewName}</span>
          to add
          <span class="font-semibold">{timelineAddInViewTarget.value.entityId}</span>
          ·
          <kbd
            class="rounded border border-primary/40 bg-primary/15 px-1 font-mono text-[10px] font-semibold"
          >
            Esc
          </kbd>
          cancels
        </div>
      {/if}
      {#if isTracking.value}
        <div
          class="absolute top-2 left-1/2 -translate-x-1/2 z-20 flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-warning/30 bg-warning/10 px-3 py-1.5 text-xs text-foreground shadow-elevation-1 backdrop-blur-md pointer-events-none select-none"
        >
          {#if addingInView}
            <span>
              Adding <span class="font-semibold">{addingInView.entityId}</span>
              in
              <span class="font-semibold">{addingInView.viewName}</span>
              —
            </span>
          {/if}
          {#if hasPendingKeyframe.value}
            Drag to adjust, <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              T
            </kbd>
            confirms the keyframe — navigate away to discard
          {:else if isAwaitingNewSegmentKeyframe.value}
            New segment started — draw a bounding box on a frame to begin
          {:else}
            Draw or edit on a frame, then <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              T
            </kbd>
            keyframe ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              N
            </kbd>
            new segment ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              Enter
            </kbd>
            save ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              Esc
            </kbd>
            cancel
          {/if}
        </div>
      {/if}
      {#if selectedTool.value?.type === ToolType.VOS}
        <div
          class="absolute top-2 left-1/2 -translate-x-1/2 z-20 flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-warning/30 bg-warning/10 px-3 py-1.5 text-xs text-foreground shadow-elevation-1 backdrop-blur-md pointer-events-none select-none"
        >
          {#if smartSegmentationUiState.value.phase === "pending"}
            Tracking the interval… scrubbing is locked until it finishes
          {:else if vosAnchorFrameIndex.value === null}
            Prompt an object to set the anchor, scrub forward, then <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              T
            </kbd>
            track ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              N
            </kbd>
            new segment ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              Enter
            </kbd>
            save ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              Esc
            </kbd>
            reset
          {:else}
            Anchor at frame #{vosAnchorFrameIndex.value} — scrub forward, then
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              T
            </kbd>
            track ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              N
            </kbd>
            new segment ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              Enter
            </kbd>
            save ·
            <kbd
              class="rounded border border-warning/40 bg-warning/15 px-1 font-mono text-[10px] font-semibold"
            >
              Esc
            </kbd>
            reset
          {/if}
        </div>
      {/if}
    {:else}
      <div class="h-full w-full bg-canvas flex items-center justify-center">
        <AiProcessingBadge message="Loading video frames..." />
      </div>
    {/if}
  </div>
  {#if !isRouteLoading && isLoaded && current_itemBBoxes.value && current_itemKeypoints.value}
    <ResizeHandle
      orientation="horizontal"
      ariaLabel="Resize canvas and inspector panels"
      onmousedown={() => {
        expanding = true;
      }}
    />
    <div
      class="h-full grow max-h-[28%] overflow-hidden border-t border-border/40 bg-card/90"
      style={`max-height: ${inspectorMaxHeight}px`}
    >
      <TimelinePanel />
    </div>
  {/if}
</section>
