/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import type { DatasetLayout } from "./datasetLayout.js";
import { AnnotationCollection } from "$lib/annotations/annotationCollection.svelte.js";
import type { ReviewFilterKey } from "$lib/annotations/reviewStatus.js";
import type { LiveAnnotationDraft } from "$lib/annotations/scene/sceneContext.js";
import type { EntityRow } from "$lib/api/annotations.js";
import type { FieldInfo } from "$lib/types/dataset.js";

/** A raised flag of staged work: the widget holding the work, and how to drop it. */
export interface StagedWorkHolder {
  readonly widgetId: string;
  /** Drops the work and lowers the flag (`SceneContextBase.claimStagedWork`). */
  readonly discard: () => void;
}

/**
 * Reactive "what record is currently loaded?" state, shared by the
 * sub-services of the workspace.
 *
 * `RecordLoader` writes the selection at the start of each load;
 * `MutationQueue` reads it to know which dataset to target. Holding the
 * pair on a tiny shared object (rather than on `WorkspaceManager`) lets
 * each sub-service depend on this narrow type instead of the full manager
 * class.
 *
 * The annotation collection lives here because annotations are record-scoped
 * truth: every widget viewing the record reads and writes the same instance
 * (see ui/apps/web/docs/ARCHITECTURE_TOOLING.md, Phase 6).
 *
 * Lives in a `.svelte.ts` file so the runes compiler picks up `$state`.
 */
export class WorkspaceSession {
  datasetId = $state<string | null>(null);
  recordId = $state<string | null>(null);
  entities = $state<EntityRow[]>([]);
  entitySchemaName = $state<string | null>(null);
  /** Field definitions of the dataset's entity table, used to generate the entity form. */
  entitySchemaFields = $state<Record<string, FieldInfo> | null>(null);
  /** Shared annotations of the loaded record; replaced on every load. */
  annotations = $state(new AnnotationCollection());
  /**
   * Entity ids whose annotations are currently shown. `null` means "all
   * visible" (the default). A set isolates the listed entities. Record-scoped
   * shared state so every widget viewing the record filters identically.
   */
  visibleEntityIds = $state<Set<string> | null>(null);
  /**
   * The review status chips switched off: annotations under these keys are not
   * displayed (drafts always are). None is, by default.
   *
   * A reviewer's preference rather than a property of the record, so neither a
   * record load nor `reset()` touches it: "Save & next" keeps the filter the
   * reviewer was working with.
   *
   * Always replaced, never mutated: Svelte 5 does not track a Set's add/delete,
   * so a toggle assigns a new one — hence the read-only type.
   */
  hiddenReviewStatuses = $state<ReadonlySet<ReviewFilterKey>>(new Set());
  /**
   * In-progress geometry the active editing gesture broadcasts on every pointer
   * move, so widgets in other mediums can preview it live (e.g. re-projecting a
   * 3D box onto images while it is dragged). Committed truth stays in
   * `annotations`; this slot is null whenever no gesture is running.
   */
  liveDraft = $state<LiveAnnotationDraft | null>(null);
  /**
   * The raised flags of work no mutation carries yet — work begun in a tool
   * and waiting for the person to confirm it, such as a polygon before Enter
   * or a 3D box moved but not yet applied from its HUD — keyed by flag. Raised
   * and lowered by each holder through its widget's seam
   * (`SceneContextBase.claimStagedWork`); while any is raised, the record is
   * not all saved.
   *
   * What the workspace shows of the manager's own record of the flags
   * (`WorkspaceManager`), which alone is written to: always replaced, never
   * mutated, since Svelte 5 does not track a Map's set/delete — like
   * `hiddenReviewStatuses`.
   */
  stagedWork = $state<ReadonlyMap<string, StagedWorkHolder>>(new Map());
  /**
   * The decision lock a running "Save & next" holds, naming the record it is
   * on: the one it saves, then the one it opens (`ReviewController.saveAndNext`).
   * Null when none runs. Opening a record other than by the run's own move —
   * from the record list, the record it saves included — releases it
   * (`ReviewController.recordOpening`): the reviewer has left the run behind.
   *
   * Raw state, never a proxy: the run that took the lock knows it by identity,
   * so it never releases a lock another run has taken since.
   */
  decisionLock = $state.raw<{ readonly datasetId: string; readonly recordId: string } | null>(null);

  /**
   * True while no review decision may be taken: "Save & next" holds the lock,
   * from its save to the opening of the next record. Every decision path reads
   * it through its mutation sink (`MutationSink.decisionsLocked`).
   */
  get decisionsLocked(): boolean {
    return this.decisionLock !== null;
  }

  /**
   * The arrangement this record opened with, so "Reset layout" can undo the
   * moves made since. Written by `RecordLoader` at the end of each load.
   */
  openingLayout = $state<DatasetLayout | null>(null);

  /** Whether an entity's persisted annotations are shown (`visibleEntityIds`). */
  isEntityVisible(entityId: string): boolean {
    const visible = this.visibleEntityIds;
    return visible === null || visible.has(entityId);
  }

  /** Reset the selection (e.g. on `clearWorkspace`). */
  reset(): void {
    this.datasetId = null;
    this.recordId = null;
    this.entities = [];
    this.entitySchemaName = null;
    this.entitySchemaFields = null;
    this.annotations = new AnnotationCollection();
    this.visibleEntityIds = null;
    this.liveDraft = null;
    this.stagedWork = new Map();
    this.openingLayout = null;
  }
}
