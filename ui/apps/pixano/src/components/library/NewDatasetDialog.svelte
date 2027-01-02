<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { AlertDialog } from "bits-ui";
  import { Images } from "phosphor-svelte";

  import AttrsEditor from "./import-wizard/AttrsEditor.svelte";
  import { validateAttrRows, type AttrRow } from "./import-wizard/rawSchema";
  import WizardChoiceCard from "./import-wizard/WizardChoiceCard.svelte";
  import {
    WIZARD_GHOST_BUTTON_CLASS,
    WIZARD_INPUT_CLASS,
    WIZARD_LABEL_CLASS,
    WIZARD_PRIMARY_BUTTON_CLASS,
  } from "./import-wizard/wizardStyles";
  import { refusalText } from "./import-wizard/wizardUtils";
  import { goto } from "$app/navigation";
  import { createDatasetOfImages } from "$lib/api/datasets";
  import {
    BLOCKING_ALERT_ACTIONS_CLASS,
    BLOCKING_ALERT_CONTENT_WIDE_CLASS,
    BLOCKING_ALERT_HEADER_CLASS,
    BLOCKING_ALERT_OVERLAY_CLASS,
    BLOCKING_ALERT_SUPPORTING_TEXT_CLASS,
    BLOCKING_ALERT_TITLE_CLASS,
    BLOCKING_ALERT_VIEWPORT_CLASS,
  } from "$lib/constants/modalConstants";
  import { getExplorerRoute } from "$lib/utils/routes";

  interface Props {
    onClose: () => void;
  }
  let { onClose }: Props = $props();

  // The longest name that the server takes.
  const MAX_NAME_LENGTH = 128;

  let name = $state("");
  let description = $state("");
  let attributes = $state<AttrRow[]>([]);
  let creating = $state(false);
  let error = $state("");

  const attributesError = $derived(validateAttrRows(attributes));
  const canCreate = $derived(name.trim() !== "" && !attributesError && !creating);

  async function create(event: SubmitEvent) {
    event.preventDefault();
    if (!canCreate) return;
    creating = true;
    error = "";
    try {
      const dataset = await createDatasetOfImages({
        name: name.trim(),
        description: description.trim(),
        attributes: attributes.map((row) => ({
          name: row.name,
          type: row.type,
          collection: row.list,
        })),
      });
      // The Library is read again, for the dataset that it now holds.
      await goto(getExplorerRoute(dataset.id), { invalidateAll: true });
    } catch (err: unknown) {
      error = refusalText(err, "The dataset could not be created.");
    } finally {
      creating = false;
    }
  }
</script>

<AlertDialog.Root
  open={true}
  onOpenChange={(open) => {
    if (!open && !creating) onClose();
  }}
>
  <AlertDialog.Portal>
    <AlertDialog.Overlay class={BLOCKING_ALERT_OVERLAY_CLASS} />
    <div class={BLOCKING_ALERT_VIEWPORT_CLASS}>
      <div class="flex min-h-full items-center justify-center">
        <AlertDialog.Content class={BLOCKING_ALERT_CONTENT_WIDE_CLASS}>
          <form onsubmit={create}>
            <div class={BLOCKING_ALERT_HEADER_CLASS}>
              <AlertDialog.Title class={BLOCKING_ALERT_TITLE_CLASS}>New dataset</AlertDialog.Title>
              <AlertDialog.Description class={BLOCKING_ALERT_SUPPORTING_TEXT_CLASS}>
                It opens empty. You then fill it.
              </AlertDialog.Description>

              <div class="mt-6 space-y-6">
                <fieldset class="min-w-0 space-y-2">
                  <legend class={WIZARD_LABEL_CLASS}>What it holds</legend>
                  <div class="grid gap-2 sm:grid-cols-2">
                    <WizardChoiceCard
                      icon={Images}
                      title="Images"
                      description="Every annotation tool works on them."
                      selected={true}
                      onclick={() => undefined}
                    />
                  </div>
                </fieldset>

                <div class="space-y-2">
                  <label class={WIZARD_LABEL_CLASS} for="new-dataset-name">Name</label>
                  <!-- svelte-ignore a11y_autofocus -->
                  <input
                    id="new-dataset-name"
                    type="text"
                    class={WIZARD_INPUT_CLASS}
                    maxlength={MAX_NAME_LENGTH}
                    autocomplete="off"
                    autofocus
                    bind:value={name}
                  />
                </div>

                <div class="space-y-2">
                  <label class={WIZARD_LABEL_CLASS} for="new-dataset-description">
                    Description <span class="font-normal text-muted-foreground">(optional)</span>
                  </label>
                  <input
                    id="new-dataset-description"
                    type="text"
                    class={WIZARD_INPUT_CLASS}
                    autocomplete="off"
                    bind:value={description}
                  />
                </div>

                <fieldset class="min-w-0 space-y-2">
                  <legend class={WIZARD_LABEL_CLASS}>
                    Object attributes <span class="font-normal text-muted-foreground">
                      (optional)
                    </span>
                  </legend>
                  <AttrsEditor
                    bind:rows={attributes}
                    hint="What you say of each object that you annotate, e.g. its category."
                    allowRequired={false}
                    allowDefault={false}
                  />
                </fieldset>

                {#if error}<p class="text-sm text-destructive" role="alert">{error}</p>{/if}
              </div>
            </div>
            <div class={BLOCKING_ALERT_ACTIONS_CLASS}>
              <button
                type="button"
                class={WIZARD_GHOST_BUTTON_CLASS}
                disabled={creating}
                onclick={onClose}
              >
                Cancel
              </button>
              <button type="submit" class={WIZARD_PRIMARY_BUTTON_CLASS} disabled={!canCreate}>
                {creating ? "Creating…" : "Create dataset"}
              </button>
            </div>
          </form>
        </AlertDialog.Content>
      </div>
    </div>
  </AlertDialog.Portal>
</AlertDialog.Root>
