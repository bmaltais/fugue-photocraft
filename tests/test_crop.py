import random

from fugue_photocraft.crop import CONTEXT_MARGIN, Box, padded_box


def test_padding_grows_every_side_inside_the_picture():
    assert padded_box(Box(500, 400, 100, 80), 50, 1000, 1000) == Box(450, 350, 200, 180)


def test_a_box_near_an_edge_slides_in_instead_of_shrinking():
    # Fugue keeps the grown length and moves the start: 10 - 50 would be -40, so it starts at 0.
    assert padded_box(Box(10, 10, 100, 100), 50, 1000, 1000) == Box(0, 0, 200, 200)
    assert padded_box(Box(900, 900, 90, 90), 50, 1000, 1000) == Box(810, 810, 190, 190)


def test_a_box_bigger_than_the_picture_is_the_picture():
    assert padded_box(Box(0, 0, 900, 900), 128, 1000, 1000) == Box(0, 0, 1000, 1000)


def test_the_selection_reported_by_photocraft_is_x_y_width_height():
    assert Box.from_bounds([540, 240, 200, 330]) == Box(540, 240, 200, 330)


def test_the_reading_nook_selection_at_the_recorded_size():
    # 1024 px picture, rect 520,240,200,330: the crop the proof hands over
    assert padded_box(Box(520, 240, 200, 330), CONTEXT_MARGIN, 1024, 1024) == Box(264, 0, 712, 842)


def test_the_crop_never_changes_what_fugue_redraws():
    """Fugue pads the selection's bounds by its own padding (64 to 256) inside the picture it is given. In the
    crop it must find the same box, shifted by the crop's origin, as in the whole picture."""
    rng = random.Random(847)
    for _ in range(3000):
        width, height = rng.randint(64, 4500), rng.randint(64, 4500)
        w, h = rng.randint(1, width), rng.randint(1, height)
        sel = Box(rng.randint(0, width - w), rng.randint(0, height - h), w, h)
        pad = rng.choice([16, 64, 100, 165, 200, CONTEXT_MARGIN])
        crop = padded_box(sel, CONTEXT_MARGIN, width, height)
        assert crop.contains(sel)
        inside = Box(sel.x - crop.x, sel.y - crop.y, sel.width, sel.height)
        seen = padded_box(inside, pad, crop.width, crop.height)
        whole = padded_box(sel, pad, width, height)
        assert Box(seen.x + crop.x, seen.y + crop.y, seen.width, seen.height) == whole, (width, height, sel, pad)


def test_a_margin_smaller_than_fugues_padding_would_change_the_box():
    # the case that was measured: a 200 x 330 selection is padded by 165, and a 128 margin cut that short
    sel = Box(520, 240, 200, 330)
    crop = padded_box(sel, 128, 1024, 1024)
    inside = Box(sel.x - crop.x, sel.y - crop.y, sel.width, sel.height)
    seen = padded_box(inside, 165, crop.width, crop.height)
    assert Box(seen.x + crop.x, seen.y + crop.y, seen.width, seen.height) != padded_box(sel, 165, 1024, 1024)
