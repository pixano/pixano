/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { setValueRange, type ValueViewDisplay } from "$lib/stores/valueImageStores.svelte";
import {
  commitTypedEnd,
  EMPTY_END_FIELDS,
  fieldTextOf,
  withDraft,
  type EndFields,
  type RangeEnd,
} from "$lib/valueImages/valueRangeControls";

/**
 * The fields of the two ends of the range of a view of value images (UI-95): what the person types
 * in each, taken when they press Enter or leave the field, and why a text was not taken. A range
 * that another control sets, the slider or a range button, empties both fields: each shows its end
 * again, and a text that was not taken is not taken later, when the person leaves its field.
 */
export class RangeEndFields {
  #fields = $state.raw<EndFields>(EMPTY_END_FIELDS);
  readonly #display: () => ValueViewDisplay;

  /** @param display - The display of the view, read again at each use. */
  constructor(display: () => ValueViewDisplay) {
    this.#display = display;
  }

  /** Why the text of each field was not taken. */
  get errors(): EndFields["errors"] {
    return this.#fields.errors;
  }

  /** The text of the field of an end: what the person is typing in it, else the end. */
  textOf(end: RangeEnd): string {
    const { range, typed } = this.#display();
    return fieldTextOf(this.#fields, end, range, typed);
  }

  /** The person types in the field of an end. */
  type(end: RangeEnd, text: string): void {
    this.#fields = withDraft(this.#fields, end, text);
  }

  /** The person presses Enter in the field of an end, or leaves it: its text is taken, or says why not. */
  commit(end: RangeEnd): void {
    const { view, range } = this.#display();
    const { fields, taken } = commitTypedEnd(range, this.#fields, end);
    this.#fields = fields;
    if (taken) setValueRange(view, taken.range, { [end]: taken.text });
  }

  /** Another control sets the range: each field shows its end again. */
  clear(): void {
    this.#fields = EMPTY_END_FIELDS;
  }

  /** A range button sets the range of the view: each field shows its end again. */
  useRange(set: (view: string) => void): void {
    this.clear();
    set(this.#display().view);
  }
}
