# Open questions

The questions still open about the new UI (`ui/apps/web`), and the limits it accepts on purpose.

Add an entry when a decision is deferred; remove it, and record the outcome in the relevant doc or code, once resolved.

## Per-dataset layout preference — accepted limitations

**Status:** open (deliberate trade-offs, shipped knowingly).

The workspace remembers how a user arranges a dataset's widgets and replays it on
the dataset's other records (`ui/apps/web/src/lib/workspace/datasetLayout.ts`,
`datasetLayoutRepository.ts`; see FRONTEND_ARCHITECTURE.md §4). These limits were
accepted to keep the first version small — each is a decision, not an oversight.

- **Storage is browser-local.** The arrangement never follows a user across
  machines or browsers. `DatasetLayoutRepository` exists precisely so this can
  move to a user-scoped preference endpoint by swapping the implementation
  injected into `WorkspaceManager`, with no call-site changes.
- **No way to forget an arrangement.** `clear()` was dropped from the port when
  "Reset layout" was redefined as "restore what this record opened with", leaving
  no caller. Consequences: a dataset can never go back to purely automatic
  placement once arranged, and entries for deleted datasets linger in
  `localStorage`. Re-adding `clear()` plus a "Forget arrangement" action is the
  fix if either becomes a real complaint.
- **Only view-backed widgets are remembered.** A widget dragged in from the
  palette has no counterpart in the next record's views, so nothing would restore
  it onto. "Fit layout" does re-tile them on screen; they just are not persisted.
- **Concurrent tabs: last writer wins.** No `storage` event listener, so two tabs
  on the same dataset overwrite each other's arrangement.
- **The arrangement no longer adapts to the viewport.** Before this feature every
  record opened with a placement recomputed for the current screen. Once a
  dataset has been arranged, its records replay cell coordinates captured on
  whatever screen the user arranged them on, and nothing re-fits automatically —
  an arrangement built on a large display can extend past the fold on a laptop.
  "Fit layout" is the manual escape hatch; re-fitting on viewport change (or
  storing the viewport alongside the arrangement and re-planning when it differs
  markedly) is the fix if this bites.

## Entity reassignment — a hook with a single caller

**Status:** open (accepted deliberately; revisit if no second caller appears).

A `PayloadBuilder` (`ui/apps/web/src/lib/annotations/payloadBuilders.ts`) may
declare an optional `geometryForEntity` hook, and exactly one kind does:
`classification`, whose labels mirror its entity's own label, so moving it
without rewriting them would leave a chip asserting a class the annotation no
longer belongs to. Every other kind carries geometry independent of its entity.

The hook sits on the kind's builder, not on the call that opens the entity form.
It was first an option of `beginEntityReassign`, passed by the chip's
double-click alone; the widget toolbar and the `E` shortcut open the same form
without knowing the kind, and saved the previous class under the new entity.

An abstraction with one caller is normally speculative generality. It was kept
because the concrete alternative is `if (annotation.kind === "classification")`
inside shared code — the exact coupling the plugin architecture exists to
prevent, and the point at which the next kind adds its own `else if`. The hook
keeps the shared layer ignorant of which kinds exist.

Two things to watch:

- **If a second caller never appears**, and the classification kind's labels are
  ever stored differently (or derived at render time from `annotation.entity`
  rather than duplicated into `geometry`), the hook loses its only reason to
  exist and should be removed with it.
- **The shared layer applies the hook's answer by writing to the collection.**
  That is deliberate — `reassignEntity` re-reads the live annotation so the
  update body carries the entity id it just assigned. The hook itself is a pure
  function returning the new geometry, or `null` to refuse the move.

## The Jobs panel opened without a dataset

**Status:** open (left as it was when the panel of a dataset was given its own jobs, 2026-11-12).

A Jobs panel opened on a dataset lists that dataset's jobs only (`jobsOfDataset`, in the new
UI's jobs store). The new UI also opens it from the dataset list, with no dataset: it then
lists every dataset's recent jobs, as it did everywhere before, and a row names only its
job's kind — nothing tells which dataset a job runs on, and its Cancel is offered all the same.
The store holds the datasets' identifiers, not their names; naming the dataset on a row, when
the panel has none, would take the list of datasets the explorer already reads.

## An entity the save queue gave up on stays in the dataset

**Status:** open (an accepted limit).

The new interface's save queue deletes an entity it created and no longer
names, and only conditionally (`DELETE …/entities/{id}?only_if_unnamed=true`):
the server deletes it only if no stored row names it. It never deletes an
entity named by a write that failed without the server refusing it — a network
error, a lost answer, a 5xx —, since that write may have been stored
(`mayHaveStored` in `ui/apps/web/src/lib/workspace/mutationQueue.svelte.ts`).
When it was not, the entity stays in the dataset, named by nothing: a draft
deleted after its create's answer was lost, a reassignment lost and then
changed. `reset()` — a Discard, another record opened — forgets the entities
the queue created as well, so one whose create had left before a Discard can
stay the same way.

It was accepted as the price of never deleting what a stored row names: the
browser sees one record, and cannot tell what a write whose answer was lost
stored. Keeping the delete queued after a Discard would show one unsaved item
right after it. FRONTEND_ARCHITECTURE.md describes the queue's rules.

Options:

- **A server-side sweep** of the entities nothing names, as a maintenance
  command or a job.
- **Read the record back after a failure that is not a refusal**, before
  deciding what the queue still owns. It would also close the other cases of a
  lost answer, where the server stored a write the browser takes for failed.
- **An identifier per write**, so that a retry can ask whether a write landed.
