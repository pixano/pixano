# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The pixel values and the ranges of a call, as Pixano gives them to the wire of `pixano-inference`.

Each image of a call carries the pixel values of its view and its effective range: the range given,
else the view's default display range, else none (INF-37, DATA-63). Every number stays exact (DATA-66).
"""

import pytest
from pixano_inference.schemas import ImageRead, PixelValues

from pixano.datasets.pixel_values import PixelValueSpec
from pixano.inference import wire_values
from pixano.inference.types import MediaRead


_UINT64_MAX = 18446744073709551615
_DEFAULT = (1000, 1200)
_DECLARED = PixelValueSpec(modality="depth", dtype="uint16", default_display_range=_DEFAULT)
_UNRANGED = PixelValueSpec(modality="depth", dtype="uint16")


@pytest.mark.parametrize(
    "spec",
    [
        pytest.param(
            PixelValueSpec(
                modality="intensity",
                dtype="uint64",
                unit="counts",
                valid_range=(1, _UINT64_MAX - 1),
                invalid_values=(0, _UINT64_MAX),
                default_display_range=(2**53 - 1, 2**60),
            ),
            id="uint64",
        ),
        pytest.param(
            PixelValueSpec(
                modality="thermal",
                dtype="float32",
                unit="°C",
                scale=0.01,
                offset=-273.15,
                invalid_values=(-0.0, 2**60),
                default_display_range=(-40.5, 120.25),
            ),
            id="float32",
        ),
    ],
)
def test_the_wire_gets_the_pixel_values_of_the_view_exactly(spec: PixelValueSpec):
    sent = wire_values.wire_pixel_values(spec)

    assert isinstance(sent, PixelValues)
    assert sent.model_dump() == {**spec.model_dump(), "invalid_values": list(spec.invalid_values)}
    # A whole number stays a whole number, a floating-point number a floating-point number.
    for field in ("valid_range", "invalid_values", "default_display_range"):
        held, given = getattr(sent, field), getattr(spec, field)
        assert [type(number) for number in held or ()] == [type(number) for number in given or ()]
    assert wire_values.wire_pixel_values(None) is None


def test_the_effective_range_is_the_callers_then_the_views_default():
    assert wire_values.call_range((5, 9), _DECLARED) == (5, 9)
    assert wire_values.call_range(None, _DECLARED) == _DEFAULT
    # No range: the server takes the automatic one (INF-39).
    assert wire_values.call_range(None, _UNRANGED) is None
    assert wire_values.call_range(None, None) is None
    assert wire_values.call_range((5, 9), None) == (5, 9)


# 10¹⁹, a whole number beyond 2⁵³ that a 64-bit float holds exactly, as a float bound of a range.
_TEN_TO_19 = 10**19
_COUNTS = PixelValueSpec(modality="counts", dtype="uint64", default_display_range=(0, 1e19))


@pytest.mark.parametrize(
    ("value_range", "spec", "sent"),
    [
        pytest.param(None, _COUNTS, (0, _TEN_TO_19), id="the-views-default"),
        pytest.param((0, 1e19), PixelValueSpec(modality="counts", dtype="uint64"), (0, _TEN_TO_19), id="the-callers"),
        pytest.param(
            (-1e19, 2.0**53), PixelValueSpec(modality="counts", dtype="int64"), (-_TEN_TO_19, 2**53), id="both-ends"
        ),
    ],
)
def test_a_float_end_beyond_2_53_of_a_view_of_whole_numbers_goes_as_its_int(value_range, spec, sent):
    """DATA-66: every number of a view of an integer type is a whole number, as its pixel values write it. A float
    end beyond ±(2⁵³ − 1), always whole, goes as the int that it equals, for the wire to write its digits."""
    chosen = wire_values.call_range(value_range, spec)

    assert chosen == sent
    assert [type(end) for end in chosen] == [int, int]


def test_any_other_end_of_a_range_goes_as_it_is_given():
    """DATA-66: a float of a view of a floating-point type stays one, as its pixel values write it; so does a float
    within ±(2⁵³ − 1), and any number of a view that declares no type."""
    floats = PixelValueSpec(modality="depth", dtype="float64", default_display_range=(0, 1e19))
    counts = PixelValueSpec(modality="counts", dtype="uint64")

    for chosen in (
        wire_values.call_range(None, floats),
        wire_values.call_range((0, 1e19), floats),
        wire_values.call_range((0, 1e19), None),
    ):
        assert chosen == (0, 1e19) and type(chosen[1]) is float
    within = wire_values.call_range((0.5, float(2**53 - 1)), counts)
    assert within == (0.5, 2**53 - 1) and [type(end) for end in within] == [float, float]


def test_each_image_of_a_list_gets_the_ends_of_its_own_view():
    counts = PixelValueSpec(modality="counts", dtype="uint64")

    assert wire_values.aligned_ranges(None, [_COUNTS, None]) == [(0, _TEN_TO_19), None]
    assert wire_values.aligned_ranges([(0, 1e19), (0, 1e19)], [counts, None]) == [(0, _TEN_TO_19), (0, 1e19)]
    assert type(wire_values.aligned_ranges([(0, 1e19), (0, 1e19)], [counts, None])[1][1]) is float
    # One range for one image, given as a list, keeps its shape.
    assert wire_values.aligned_ranges([0, 1e19], counts) == [0, _TEN_TO_19]
    assert type(wire_values.aligned_ranges([0, 1e19], counts)[1]) is int


@pytest.mark.parametrize(
    ("ranges", "specs", "sent"),
    [
        pytest.param([(5, 9), None, None], [_DECLARED, _DECLARED, None], [(5, 9), _DEFAULT, None], id="aligned-lists"),
        pytest.param(None, [_DECLARED, _UNRANGED, None], [_DEFAULT, None, None], id="defaults-of-each-view"),
        pytest.param([(5, 9), None], None, [(5, 9), None], id="ranges-of-undeclared-views"),
        pytest.param(None, [None, None], None, id="ordinary-images"),
        pytest.param([None, None], [_UNRANGED, None], None, id="no-range-for-any-image"),
        pytest.param([(5, 9)], [_DECLARED, None], [(5, 9)], id="lists-of-two-lengths-as-given"),
        pytest.param((5, 9), [_DECLARED, None], (5, 9), id="one-range-for-a-list-as-given"),
        pytest.param(None, _DECLARED, _DEFAULT, id="one-image"),
        pytest.param([5, 9], _DECLARED, [5, 9], id="one-image-whose-range-is-a-list"),
        pytest.param(None, None, None, id="nothing"),
    ],
)
def test_each_image_gets_its_effective_range_in_the_shape_of_the_call(ranges, specs, sent):
    assert wire_values.aligned_ranges(ranges, specs) == sent


def test_each_image_gets_the_pixel_values_of_its_view_in_the_shape_of_the_call():
    declared = wire_values.wire_pixel_values(_DECLARED)

    assert wire_values.aligned_pixel_values([_DECLARED, None]) == [declared, None]
    assert wire_values.aligned_pixel_values(_DECLARED) == declared
    # A call of ordinary images carries none, as before.
    assert wire_values.aligned_pixel_values([None, None]) is None
    assert wire_values.aligned_pixel_values(None) is None


def test_what_the_server_read_keeps_its_numbers_exact():
    media = [ImageRead.model_validate({"range": [0, str(_UINT64_MAX)], "width": 3, "height": 2}), ImageRead()]

    assert wire_values.media_reads(media) == [MediaRead(range=(0, _UINT64_MAX), width=3, height=2), MediaRead()]
    assert type(wire_values.media_reads(media)[0].range[1]) is int
    assert wire_values.media_reads(None) is None
