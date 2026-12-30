# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The embedding spaces of a dataset: one per model, and a default."""

from dataclasses import replace

import pytest

from pixano.datasets.embedding_spaces import (
    TABLE_PREFIX,
    AmbiguousModelError,
    EmbeddingSpaces,
    is_embeddings_table,
    space_id,
)


CLIP = "clip"
CLIP_CHECKPOINT = "MobileCLIP2-S2"
SIGLIP = "siglip"


def _two_models() -> EmbeddingSpaces:
    spaces = EmbeddingSpaces()
    clip = spaces.new_space(CLIP, CLIP_CHECKPOINT, 512)
    spaces = spaces.with_space(clip)
    return spaces.with_space(spaces.new_space(SIGLIP, "so400m", 1152))


def _untold() -> EmbeddingSpaces:
    """The space of a model whose server tells no checkpoint."""
    spaces = EmbeddingSpaces()
    return spaces.with_space(spaces.new_space(CLIP, "", 512))


class TestFindingASpace:
    def test_by_its_id_by_its_models_name_and_the_default_when_none_is_named(self) -> None:
        spaces = _two_models()
        clip, siglip = spaces.spaces

        assert spaces.find(siglip.id) == siglip
        assert spaces.find(SIGLIP) == siglip
        assert spaces.find(None) == clip
        assert spaces.find("") == clip
        assert spaces.find("dinov2") is None

    def test_a_name_two_checkpoints_share_names_the_default_one_first(self) -> None:
        spaces = _two_models()
        other_clip = spaces.new_space(CLIP, "ViT-L-14", 768)
        spaces = spaces.with_space(other_clip).with_default(other_clip.id)

        assert spaces.find(CLIP) == other_clip

    def test_a_model_is_its_name_and_its_checkpoint(self) -> None:
        spaces = _two_models()
        clip = spaces.spaces[0]

        assert spaces.matching(CLIP, CLIP_CHECKPOINT) == clip
        assert spaces.matching(CLIP, "ViT-L-14") is None
        # A caller that cannot tell the checkpoint means the model of that name...
        assert spaces.matching(CLIP, "") == clip
        assert spaces.matching(CLIP, "", 512) == clip
        # ...unless its vectors' dimension says it is another.
        assert spaces.matching(CLIP, "", 768) is None

    def test_a_space_recorded_without_its_checkpoint_is_that_names_at_its_dimension(self) -> None:
        spaces = _untold()

        assert spaces.matching(CLIP, CLIP_CHECKPOINT) == spaces.spaces[0]
        assert spaces.matching(CLIP, CLIP_CHECKPOINT, 512) == spaces.spaces[0]
        assert spaces.matching(CLIP, "ViT-L-14", 768) is None

    def test_a_writer_that_does_not_tell_its_checkpoint_is_never_handed_one_of_several(self) -> None:
        spaces = _two_models()
        other_clip = spaces.new_space(CLIP, "ViT-B-32", 512)
        spaces = spaces.with_space(other_clip)

        # A reader is handed the default one; a writer, none by guess.
        assert spaces.matching(CLIP, "", 512) == spaces.spaces[0]
        with pytest.raises(AmbiguousModelError, match=f"{CLIP_CHECKPOINT}, ViT-B-32"):
            spaces.matching(CLIP, "", 512, strict=True)
        # Told, or alone of its name at that dimension, it is no guess.
        assert spaces.matching(CLIP, "ViT-B-32", 512, strict=True) == other_clip
        assert spaces.matching(SIGLIP, "", 1152, strict=True) == spaces.spaces[1]

    def test_the_very_model_matches_whatever_the_dimension(self) -> None:
        spaces = _two_models()

        assert spaces.matching(CLIP, CLIP_CHECKPOINT, 768) == spaces.spaces[0]

    def test_a_writer_finds_a_space_by_its_id_only(self) -> None:
        spaces = _two_models()
        clip = spaces.spaces[0]

        assert spaces.get(clip.id) == clip
        assert spaces.get(CLIP) is None


class TestChangingSpaces:
    def test_every_space_gets_a_table_of_its_own_name(self) -> None:
        spaces = _two_models()
        clip, siglip = spaces.spaces

        assert (clip.table, siglip.table) == (f"{TABLE_PREFIX}{clip.id}", f"{TABLE_PREFIX}{siglip.id}")

    def test_the_first_space_is_the_default(self) -> None:
        spaces = _two_models()

        assert spaces.default == spaces.spaces[0].id

    def test_a_space_dropped_hands_the_default_to_the_first_left(self) -> None:
        spaces = _two_models()
        clip, siglip = spaces.spaces

        left = spaces.without(clip.id)

        assert (left.spaces, left.default) == ((siglip,), siglip.id)
        assert spaces.without(clip.id).without(siglip.id).default is None

    def test_another_space_can_be_made_the_default(self) -> None:
        spaces = _two_models()
        siglip = spaces.spaces[1]

        assert spaces.with_default(siglip.id).default == siglip.id
        with pytest.raises(KeyError):
            spaces.with_default("dinov2-00000000")

    def test_a_space_replaced_keeps_its_place_and_the_default(self) -> None:
        spaces = _two_models().with_default(_two_models().spaces[1].id)
        siglip = spaces.spaces[1]

        replaced = spaces.replacing(replace(siglip, index_type="IVF_SQ"))

        assert [space.id for space in replaced.spaces] == [space.id for space in spaces.spaces]
        assert (replaced.default, replaced.spaces[1].index_type) == (siglip.id, "IVF_SQ")
        with pytest.raises(KeyError):
            spaces.replacing(replace(siglip, id="dinov2-00000000"))

    def test_a_space_learning_its_checkpoint_keeps_its_id_and_table(self) -> None:
        spaces = _untold()
        space = spaces.spaces[0]

        learnt = spaces.with_checkpoint(space, CLIP_CHECKPOINT).spaces[0]

        assert (learnt.id, learnt.table, learnt.checkpoint) == (space.id, space.table, CLIP_CHECKPOINT)

    def test_a_new_space_never_takes_the_id_of_one_that_learnt_its_checkpoint(self) -> None:
        spaces = _untold()
        learnt = spaces.with_checkpoint(spaces.spaces[0], CLIP_CHECKPOINT)

        new = learnt.new_space(CLIP, "", 512)

        assert new.id != learnt.spaces[0].id == space_id(CLIP, "")
        assert new.table == f"{TABLE_PREFIX}{new.id}"
        assert len(learnt.with_space(new).spaces) == 2

    def test_a_space_of_an_id_or_a_table_held_is_refused(self) -> None:
        spaces = _two_models()
        clip = spaces.spaces[0]

        with pytest.raises(ValueError):
            spaces.with_space(clip)
        with pytest.raises(ValueError):
            spaces.with_space(replace(clip, id="clip-00000000"))

    def test_a_default_naming_no_space_is_refused(self) -> None:
        clip = _two_models().spaces[0]

        with pytest.raises(ValueError):
            EmbeddingSpaces(spaces=(clip,), default="dinov2-00000000")
        with pytest.raises(ValueError):
            EmbeddingSpaces(spaces=(clip,), default=None)


def test_a_space_id_is_readable_and_tells_checkpoints_apart() -> None:
    assert space_id(CLIP, CLIP_CHECKPOINT).startswith("clip-")
    assert space_id(CLIP, CLIP_CHECKPOINT) != space_id(CLIP, "ViT-L-14")
    assert space_id("Open CLIP/ViT", "").startswith("open-clip-vit-")
    # Cut where the name had punctuation, the readable part ends with no dash of its own.
    assert "--" not in space_id("a" * 39 + "/vit", "")


@pytest.mark.parametrize(
    ("name", "holds_embeddings"),
    [("embeddings", False), ("embeddings_clip-3f2a9c1d", True), ("records", False), ("image_embeddings", False)],
)
def test_a_spaces_table_is_told_by_its_name(name: str, holds_embeddings: bool) -> None:
    assert is_embeddings_table(name) is holds_embeddings
