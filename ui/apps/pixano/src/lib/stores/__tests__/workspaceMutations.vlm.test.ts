/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { beforeEach, describe, expect, it, vi } from "vitest";

import { generateAnswer, generateQuestion } from "../workspaceMutations";
import { MessageTypeEnum, QuestionTypeEnum } from "$lib/types/dataset";
import type { CondititionalGenerationTextImageInput, VLMOutput } from "$lib/types/inference";
import type { VqaMessageContext } from "$lib/types/vqa";
import { createMessage } from "$lib/utils/messageUtils";

// The questions and the answers of a vision-language model read each image of the record on the
// range on which it shows (UI-105): one range per image id, null for an ordinary image, and none at
// all when no image has one, so that a call on ordinary images stays as it was.

const { vlmMock } = vi.hoisted(() => ({
  vlmMock: vi.fn<(input: CondititionalGenerationTextImageInput) => Promise<unknown>>(),
}));

vi.mock("$lib/api", () => ({ vlm: vlmMock }));

vi.mock("../workspaceStores.svelte", () => ({ messages: { value: [] } }));

vi.mock("../workspaceBaseStores.svelte", () => ({
  annotations: { value: [], update: vi.fn() },
}));

vi.mock("$lib/utils/saveItemUtils", () => ({ saveTo: vi.fn() }));

const MODEL = { name: "stub-vlm", provider_name: "vllm@127.0.0.1:8091" };
const IMAGE_IDS = ["depth-image", "rgb-image", "wide-image"];
const IMAGE_RANGES = [[500, 4000] as const, null, [9007199254740991, "9007199254740992"] as const];

const answered: { data: VLMOutput } = {
  data: {
    generated_text: "stub answer",
    usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
    generation_config: {},
  },
};

const question = createMessage({
  type: MessageTypeEnum.QUESTION,
  user: "user",
  question_type: QuestionTypeEnum.OPEN,
  inference_metadata: {},
  number: 0,
  record_id: "record-1",
  view_id: "depth-image",
  conversation_id: "conversation-1",
  entity_ids: [],
  content: "What is in front?",
  choices: [],
});

const context = (imageRanges?: VqaMessageContext["imageRanges"]): VqaMessageContext => ({
  recordId: "record-1",
  viewId: "depth-image",
  conversationId: "conversation-1",
  entityIds: [],
  datasetId: "dataset-1",
  imageIds: IMAGE_IDS,
  ...(imageRanges ? { imageRanges } : {}),
});

const sent = (): CondititionalGenerationTextImageInput => vlmMock.mock.calls[0][0];

beforeEach(() => {
  vlmMock.mockReset();
  vlmMock.mockResolvedValue(answered);
});

describe("the vlm calls of the VQA workspace (UI-105)", () => {
  it("send with an answer the range of each image, in the order of its ids, exact", async () => {
    expect(await generateAnswer(MODEL, question, "dataset-1", IMAGE_IDS, IMAGE_RANGES)).toBe(
      "stub answer",
    );

    expect(sent()).toMatchObject({ dataset_id: "dataset-1", image_ids: IMAGE_IDS });
    expect(sent().range).toEqual([[500, 4000], null, [9007199254740991, "9007199254740992"]]);
    expect(JSON.stringify(sent())).toContain(
      '"image_ids":["depth-image","rgb-image","wide-image"],' +
        '"range":[[500,4000],null,[9007199254740991,"9007199254740992"]]',
    );
  });

  it("send with a question the range of each image of its context", async () => {
    const generated = await generateQuestion(MODEL, context(IMAGE_RANGES));

    expect(generated?.content).toBe("stub answer");
    expect(sent().image_ids).toEqual(IMAGE_IDS);
    expect(sent().range).toEqual([[500, 4000], null, [9007199254740991, "9007199254740992"]]);
  });

  it("send no range when no image has one, as on ordinary images", async () => {
    await generateAnswer(MODEL, question, "dataset-1", IMAGE_IDS, [null, null, null]);
    await generateAnswer(MODEL, question, "dataset-1", IMAGE_IDS);
    await generateQuestion(MODEL, context([null, null, null]));
    await generateQuestion(MODEL, context());

    expect(vlmMock).toHaveBeenCalledTimes(4);
    for (const [input] of vlmMock.mock.calls) {
      expect(input.image_ids).toEqual(IMAGE_IDS);
      expect(input).not.toHaveProperty("range");
    }
  });

  it("send no range without the images of a dataset that it goes with", async () => {
    await generateAnswer(MODEL, question, "dataset-1", [], []);
    await generateAnswer(MODEL, question, "", IMAGE_IDS, IMAGE_RANGES);

    const [[withoutImages], [withoutDataset]] = vlmMock.mock.calls;
    expect(withoutImages).toMatchObject({ dataset_id: "dataset-1", image_ids: null });
    expect(withoutImages).not.toHaveProperty("range");
    expect(withoutDataset).toMatchObject({ dataset_id: null, image_ids: IMAGE_IDS });
    expect(withoutDataset).not.toHaveProperty("range");
  });
});
