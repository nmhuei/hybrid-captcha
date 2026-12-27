"""Tests for the Hybrid Slider puzzle engine (T03)."""

from __future__ import annotations

import base64
import io
import itertools
import math
import random
import secrets
import struct
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageStat, PngImagePlugin

from app.config import BASE_DIR, QCConfig, load_settings
from app.engines import slider
from app.engines.slider import (
    Puzzle,
    SliderGenerationError,
    accepts,
    build_jigsaw_mask,
    generate,
)


class _ScriptedRandom(random.Random):
    """Deterministic RNG that returns scripted choices from image pools in order."""

    def __init__(self, scripted_images: list[Image.Image], seed: int = 7) -> None:
        super().__init__(seed)
        self._scripted_images = list(scripted_images)
        self._idx = 0

    def choice(self, seq):
        if seq and all(isinstance(item, (Image.Image, Path, str)) for item in seq):
            item = self._scripted_images[min(self._idx, len(self._scripted_images) - 1)]
            self._idx += 1
            return item
        return super().choice(seq)


def _decode_data_url_png(data_url: str) -> tuple[Image.Image, bytes]:
    assert data_url.startswith("data:image/png;base64,")
    raw = base64.b64decode(data_url.split(",", 1)[1])
    img = Image.open(io.BytesIO(raw))
    img.load()
    return img, raw


def _parse_png_chunks(raw_png: bytes) -> list[tuple[bytes, bytes]]:
    assert raw_png[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    chunks: list[tuple[bytes, bytes]] = []
    while pos < len(raw_png):
        length = struct.unpack(">I", raw_png[pos : pos + 4])[0]
        chunk_type = raw_png[pos + 4 : pos + 8]
        data = raw_png[pos + 8 : pos + 8 + length]
        chunks.append((chunk_type, data))
        pos += 12 + length
    return chunks


def _make_textured_image(width: int = 720, height: int = 400, seed: int = 11) -> Image.Image:
    """Create a rich non-repeating landscape-like synthetic test image."""
    rng = random.Random(seed)
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        r = int(40 + (y / height) * 140)
        g = int(70 + ((y * 2) % height) / height * 110)
        b = int(120 + ((width - y) % height) / height * 90)
        draw.line([(0, y), (width, y)], fill=(r, g, b))
    for i in range(90):
        x0 = rng.randint(0, width - 40)
        y0 = rng.randint(0, height - 40)
        x1 = x0 + rng.randint(15, 65)
        y1 = y0 + rng.randint(15, 65)
        color = (rng.randint(10, 245), rng.randint(10, 245), rng.randint(10, 245))
        if i % 2 == 0:
            draw.rectangle([x0, y0, x1, y1], fill=color, outline=(255, 255, 255))
        else:
            draw.ellipse([x0, y0, x1, y1], fill=color, outline=(10, 10, 10))
    return img


def _make_flat_image(width: int = 400, height: int = 240, color: tuple[int, int, int] = (128, 128, 128)) -> Image.Image:
    return Image.new("RGB", (width, height), color)


def _make_repeating_stripes_image(width: int = 400, height: int = 240) -> Image.Image:
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    for x in range(0, width, 16):
        color = (220, 220, 220) if (x // 16) % 2 == 0 else (30, 30, 30)
        draw.rectangle([x, 0, x + 15, height], fill=color)
    return img


@pytest.fixture
def presets():
    return load_settings(load_env=False).presets


@pytest.fixture
def textured_pool() -> list[Image.Image]:
    return [_make_textured_image(720, 400, seed=s) for s in (11, 23, 37)]


def test_edges():
    assert [accepts(x, 120, 5) for x in (114, 115, 125, 126)] == [False, True, True, False]


@pytest.mark.parametrize(
    ("preset_name", "expected_tol"),
    [("Easy", 8), ("Medium", 5), ("Hard", 3)],
)
def test_tolerance_boundaries_all_presets(presets, preset_name: str, expected_tol: int):
    preset = presets[preset_name]
    assert preset.tolerance == expected_tol
    target_x = 180
    eps = preset.tolerance

    assert accepts(target_x, target_x, eps) is True
    assert accepts(target_x - eps, target_x, eps) is True
    assert accepts(target_x + eps, target_x, eps) is True
    assert accepts(target_x - eps + 0.25, target_x, eps) is True
    assert accepts(target_x + eps - 0.25, target_x, eps) is True

    assert accepts(target_x - eps - 0.01, target_x, eps) is False
    assert accepts(target_x + eps + 0.01, target_x, eps) is False
    assert accepts(target_x - eps - 1, target_x, eps) is False
    assert accepts(target_x + eps + 1, target_x, eps) is False

    assert accepts(math.nan, target_x, eps) is False
    assert accepts(math.inf, target_x, eps) is False
    assert accepts(True, 1, 5) is False


@pytest.mark.parametrize("preset_name", ["Easy", "Medium", "Hard"])
def test_generate_all_presets_geometry_and_shared_mask(presets, textured_pool, preset_name: str):
    preset = presets[preset_name]
    qc = QCConfig()
    rng = random.Random(2026)

    puzzle = generate(preset, textured_pool, rng, qc=qc)
    assert isinstance(puzzle, Puzzle)
    assert puzzle.width == 360
    assert puzzle.height == 200

    bg_img, _ = _decode_data_url_png(puzzle.bg_image)
    piece_img, _ = _decode_data_url_png(puzzle.piece_image)

    assert bg_img.mode == "RGB"
    assert bg_img.size == (360, 200)
    assert piece_img.mode == "RGBA"
    pw, ph = piece_img.size
    assert pw == puzzle.piece_width >= preset.puzzle_size
    assert ph == puzzle.piece_height >= preset.puzzle_size

    # Boundary guarantees
    assert puzzle.target_x >= max(qc.border_margin_px, qc.min_target_x_offset_px)
    assert puzzle.target_x + pw <= 360 - qc.border_margin_px
    assert puzzle.y >= qc.border_margin_px
    assert puzzle.y + ph <= 200 - qc.border_margin_px

    # Piece PNG has transparent outer pixels (when tabs/blanks exist) and opaque interior
    alpha = piece_img.getchannel("A")
    a_min, a_max = alpha.getextrema()
    assert a_max == 255
    if puzzle.edges != (0, 0, 0, 0):
        assert a_min == 0

    # Decoy count and separation guarantees
    assert len(puzzle.decoy_boxes) == preset.decoy_count
    target_box = (puzzle.target_x, puzzle.y, puzzle.target_x + pw, puzzle.y + ph)
    all_boxes = [target_box, *puzzle.decoy_boxes]
    for box in all_boxes:
        assert box[0] >= qc.border_margin_px
        assert box[1] >= qc.border_margin_px
        assert box[2] <= 360 - qc.border_margin_px
        assert box[3] <= 200 - qc.border_margin_px
    for i in range(len(all_boxes)):
        for j in range(i + 1, len(all_boxes)):
            b1, b2 = all_boxes[i], all_boxes[j]
            separated = (
                b1[2] + qc.min_decoy_separation_px <= b2[0]
                or b2[2] + qc.min_decoy_separation_px <= b1[0]
                or b1[3] + qc.min_decoy_separation_px <= b2[1]
                or b2[3] + qc.min_decoy_separation_px <= b1[1]
            )
            assert separated

    # Shared mask verification: punched target region in bg differs visibly from piece pixels
    bg_patch = bg_img.crop(target_box)
    piece_rgb = piece_img.convert("RGB")
    diff = ImageChops.difference(bg_patch, piece_rgb)
    mean_diff = sum(ImageStat.Stat(diff, mask=alpha).mean) / 3.0
    assert mean_diff > 15.0


def test_all_81_jigsaw_edge_combinations():
    all_combos = list(itertools.product((-1, 0, 1), repeat=4))
    assert len(all_combos) == 81
    for edges in all_combos:
        mask = build_jigsaw_mask(44, edges)
        assert mask.mode == "L"
        assert mask.getbbox() == (0, 0, mask.width, mask.height)
        # Center of the piece must always be fully opaque
        assert mask.getpixel((mask.width // 2, mask.height // 2)) == 255


@pytest.mark.parametrize("size", [(450, 600), (1200, 400), (720, 400)])
def test_crop_aspect_ratio_9_to_5_various_inputs(presets, size: tuple[int, int]):
    img = _make_textured_image(size[0], size[1], seed=99)
    puzzle = generate(presets["Easy"], [img], random.Random(10))
    bg_img, _ = _decode_data_url_png(puzzle.bg_image)
    assert bg_img.size == (360, 200)


def test_distortions_vary_by_preset(presets, textured_pool):
    img = textured_pool[0]
    p_easy = generate(presets["Easy"], [img], random.Random(55))
    p_med = generate(presets["Medium"], [img], random.Random(55))
    p_hard = generate(presets["Hard"], [img], random.Random(55))

    assert len(p_easy.decoy_boxes) == 0
    assert len(p_med.decoy_boxes) == 1
    assert len(p_hard.decoy_boxes) == 2

    # Same seed gives same target geometry until decoy generation diverges, and blur/noise alter pixels
    bg_easy, _ = _decode_data_url_png(p_easy.bg_image)
    bg_med, _ = _decode_data_url_png(p_med.bg_image)
    bg_hard, _ = _decode_data_url_png(p_hard.bg_image)
    assert ImageStat.Stat(ImageChops.difference(bg_easy, bg_med)).mean[0] > 0.5
    assert ImageStat.Stat(ImageChops.difference(bg_easy, bg_hard)).mean[0] > 1.0


def test_default_rng_uses_system_random(monkeypatch, presets, textured_pool):
    used = {"called": False}
    real_cls = secrets.SystemRandom

    def fake_system_random():
        used["called"] = True
        return real_cls()

    monkeypatch.setattr(slider.secrets, "SystemRandom", fake_system_random)
    puzzle = generate(presets["Easy"], textured_pool)
    assert used["called"] is True
    assert puzzle.width == 360


def test_qc_three_failures_then_pass_on_fourth(presets):
    bad_small = _make_textured_image(200, 120, seed=1)
    bad_flat = _make_flat_image(400, 240)
    bad_stripes = _make_repeating_stripes_image(400, 240)
    good = _make_textured_image(720, 400, seed=42)

    rng = _ScriptedRandom([bad_small, bad_flat, bad_stripes, good], seed=19)
    puzzle = generate(presets["Medium"], [bad_small, bad_flat, bad_stripes, good], rng)
    assert puzzle.qc_attempts == 4
    assert puzzle.width == 360


def test_qc_four_failures_raises_error(presets):
    bad_small = _make_textured_image(200, 120, seed=1)
    bad_flat = _make_flat_image(400, 240)
    bad_stripes = _make_repeating_stripes_image(400, 240)
    bad_dark = _make_flat_image(400, 240, color=(10, 10, 10))

    pool = [bad_small, bad_flat, bad_stripes, bad_dark]
    rng = _ScriptedRandom(pool, seed=19)
    with pytest.raises(SliderGenerationError) as exc_info:
        generate(presets["Hard"], pool, rng)

    assert len(exc_info.value.reasons) == 4
    assert exc_info.value.reasons[0] == "image_too_small"
    assert exc_info.value.reasons[1] == "low_image_std"
    assert exc_info.value.reasons[2] == "ambiguous_target"
    assert exc_info.value.reasons[3] == "low_image_std"


def test_qc_rejects_low_edge_energy_and_low_target_contrast(presets):
    # Smooth gradient has high global std (> 12) but very low local edge energy (< 8)
    grad = Image.new("RGB", (400, 240))
    draw = ImageDraw.Draw(grad)
    for y in range(240):
        v = int(y * 255 / 239)
        draw.line([(0, y), (399, y)], fill=(v, v, v))

    with pytest.raises(SliderGenerationError) as edge_exc:
        generate(presets["Easy"], [grad], random.Random(1), qc=QCConfig(max_retries=0))
    assert edge_exc.value.reasons == ("low_edge_energy",)

    # High-contrast border frame with a flat interior triggers low_target_contrast
    framed = Image.new("RGB", (360, 200), (128, 128, 128))
    fdraw = ImageDraw.Draw(framed)
    for y in range(0, 200, 4):
        color = (255, 255, 255) if (y // 4) % 2 == 0 else (0, 0, 0)
        fdraw.line([(0, y), (60, y)], fill=color)
        fdraw.line([(354, y), (359, y)], fill=color)
    with pytest.raises(SliderGenerationError) as contrast_exc:
        generate(presets["Easy"], [framed], random.Random(1), qc=QCConfig(max_retries=0))
    assert contrast_exc.value.reasons == ("low_target_contrast",)


def test_qc_rejects_impossible_bounds_and_decoy_overlap(presets, textured_pool):
    impossible_qc = QCConfig(max_retries=1, min_target_x_offset_px=340)
    with pytest.raises(SliderGenerationError) as exc_info:
        generate(presets["Easy"], textured_pool, random.Random(3), qc=impossible_qc)
    assert exc_info.value.reasons == ("target_out_of_bounds", "target_out_of_bounds")

    crowded_qc = QCConfig(max_retries=1, min_decoy_separation_px=400)
    with pytest.raises(SliderGenerationError) as overlap_exc:
        generate(presets["Hard"], textured_pool, random.Random(3), qc=crowded_qc)
    assert overlap_exc.value.reasons == ("decoy_overlap", "decoy_overlap")


def test_no_target_metadata_leak(tmp_path: Path, presets):
    src = _make_textured_image(720, 400, seed=77)
    src_path = tmp_path / "with_meta.png"
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Comment", "target_x=123 secret-source-comment")
    meta.add_text("Author", "test-fixture")
    src.save(src_path, format="PNG", pnginfo=meta)

    puzzle = generate(presets["Medium"], [src_path], random.Random(8))
    forbidden_chunks = {b"tEXt", b"zTXt", b"iTXt", b"eXIf"}

    for data_url in (puzzle.bg_image, puzzle.piece_image):
        img, raw_png = _decode_data_url_png(data_url)
        assert img.info == {}
        assert len(img.getexif()) == 0
        chunk_types = {ctype for ctype, _ in _parse_png_chunks(raw_png)}
        assert chunk_types.isdisjoint(forbidden_chunks)
        assert b"secret-source-comment" not in raw_png
        assert b"target_x" not in raw_png


def test_dataset_images_generate_across_all_presets(presets):
    dataset_dir = BASE_DIR / "dataset"
    sample_images = sorted(dataset_dir.glob("*.jpg"))[:15]
    assert len(sample_images) == 15

    rng = random.Random(31415)
    valid_qc_reasons = {
        "low_image_std",
        "low_edge_energy",
        "low_target_contrast",
        "ambiguous_target",
        "decoy_overlap",
    }
    for preset in presets.values():
        passed = 0
        for img_path in sample_images:
            try:
                puzzle = generate(preset, [img_path], rng)
            except SliderGenerationError as exc:
                assert len(exc.reasons) == 4
                assert set(exc.reasons).issubset(valid_qc_reasons)
                continue
            passed += 1
            assert puzzle.width == 360
            assert puzzle.height == 200
            assert accepts(puzzle.target_x, puzzle.target_x, preset.tolerance)
            assert not accepts(puzzle.target_x + preset.tolerance + 1, puzzle.target_x, preset.tolerance)
            assert not accepts(puzzle.target_x - preset.tolerance - 1, puzzle.target_x, preset.tolerance)
        assert passed >= 12

    # Generating from the full dataset directory always succeeds reliably
    for preset in presets.values():
        puzzle = generate(preset, dataset_dir, rng)
        assert puzzle.width == 360
        assert puzzle.height == 200
