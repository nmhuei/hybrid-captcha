"""Hybrid Slider CAPTCHA generation and tolerance verification (ARCHITECTURE.md §4.1)."""

from __future__ import annotations

import base64
import io
import math
import random
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat

from app.config import PresetConfig, QCConfig

_SUPPORTED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
_EDGE_STATES = (-1, 0, 1)


class SliderGenerationError(RuntimeError):
    """Raised when puzzle generation fails QC after initial attempt + max_retries."""

    def __init__(self, message: str, *, reasons: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.reasons = reasons


class _AttemptQCFailed(Exception):
    """Internal signal for a single failed QC attempt."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Puzzle:
    """Generated slider puzzle payload and ground truth."""

    bg_image: str
    piece_image: str
    y: int
    width: int
    height: int
    target_x: int
    piece_width: int = 0
    piece_height: int = 0
    edges: tuple[int, int, int, int] = (0, 0, 0, 0)
    decoy_boxes: tuple[tuple[int, int, int, int], ...] = ()
    source_image: str = ""
    qc_attempts: int = 1


def accepts(x: float, target_x: float, tolerance: float) -> bool:
    """Return True iff finite numeric x is within +/- tolerance of target_x."""
    if isinstance(x, bool) or isinstance(target_x, bool) or isinstance(tolerance, bool):
        return False
    try:
        fx = float(x)
        ft = float(target_x)
        ftol = float(tolerance)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(fx) and math.isfinite(ft) and math.isfinite(ftol)):
        return False
    if ftol < 0:
        return False
    return abs(fx - ft) <= ftol


def _cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 20,
) -> list[tuple[float, float]]:
    """Sample a cubic Bezier segment excluding p0 to avoid duplicate vertices."""
    points: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        mt2 = mt * mt
        t2 = t * t
        x = (mt2 * mt) * p0[0] + 3.0 * mt2 * t * p1[0] + 3.0 * mt * t2 * p2[0] + (t2 * t) * p3[0]
        y = (mt2 * mt) * p0[1] + 3.0 * mt2 * t * p1[1] + 3.0 * mt * t2 * p2[1] + (t2 * t) * p3[1]
        points.append((x, y))
    return points


def _edge_points(
    start: tuple[float, float],
    tangent: tuple[float, float],
    outward: tuple[float, float],
    size: float,
    tab_depth: float,
    direction: int,
    scale: float,
) -> list[tuple[float, float]]:
    """Build polygon vertices along one jigsaw edge using cubic Bezier curves."""
    def to_px(u_norm: float, v_norm: float) -> tuple[float, float]:
        u = u_norm * size
        v = direction * v_norm * tab_depth
        return (
            (start[0] + u * tangent[0] + v * outward[0]) * scale,
            (start[1] + u * tangent[1] + v * outward[1]) * scale,
        )

    if direction == 0:
        return [to_px(1.0, 0.0)]

    pts: list[tuple[float, float]] = [to_px(0.35, 0.0)]
    pts.extend(_cubic_bezier(to_px(0.35, 0.0), to_px(0.42, 0.0), to_px(0.38, 0.35), to_px(0.34, 0.55)))
    pts.extend(_cubic_bezier(to_px(0.34, 0.55), to_px(0.30, 0.85), to_px(0.40, 1.00), to_px(0.50, 1.00)))
    pts.extend(_cubic_bezier(to_px(0.50, 1.00), to_px(0.60, 1.00), to_px(0.70, 0.85), to_px(0.66, 0.55)))
    pts.extend(_cubic_bezier(to_px(0.66, 0.55), to_px(0.62, 0.35), to_px(0.58, 0.0), to_px(0.65, 0.0)))
    pts.append(to_px(1.0, 0.0))
    return pts


def build_jigsaw_mask(
    puzzle_size: int,
    edges: tuple[int, int, int, int],
    *,
    tab_depth: int | None = None,
) -> Image.Image:
    """Create a tight-bounded antialiased grayscale mask for a jigsaw puzzle piece."""
    if len(edges) != 4 or any(e not in _EDGE_STATES for e in edges):
        raise ValueError(f"edges must be a 4-tuple of (-1, 0, 1), got {edges!r}")
    if puzzle_size < 16:
        raise ValueError(f"puzzle_size must be >= 16, got {puzzle_size}")

    size = int(puzzle_size)
    tab = int(tab_depth) if tab_depth is not None else max(8, round(size * 0.24))

    top_pad = tab if edges[0] == 1 else 0
    right_pad = tab if edges[1] == 1 else 0
    bottom_pad = tab if edges[2] == 1 else 0
    left_pad = tab if edges[3] == 1 else 0

    mask_w = left_pad + size + right_pad
    mask_h = top_pad + size + bottom_pad

    supersample = 4
    hi_mask = Image.new("L", (mask_w * supersample, mask_h * supersample), 0)
    draw = ImageDraw.Draw(hi_mask)

    x0, y0 = float(left_pad), float(top_pad)
    x1, y1 = float(left_pad + size), float(top_pad + size)

    polygon: list[tuple[float, float]] = [(x0 * supersample, y0 * supersample)]
    polygon.extend(_edge_points((x0, y0), (1.0, 0.0), (0.0, -1.0), size, tab, edges[0], supersample))
    polygon.extend(_edge_points((x1, y0), (0.0, 1.0), (1.0, 0.0), size, tab, edges[1], supersample))
    polygon.extend(_edge_points((x1, y1), (-1.0, 0.0), (0.0, 1.0), size, tab, edges[2], supersample))
    polygon.extend(_edge_points((x0, y1), (0.0, -1.0), (-1.0, 0.0), size, tab, edges[3], supersample))

    draw.polygon(polygon, fill=255)
    return hi_mask.resize((mask_w, mask_h), Image.Resampling.LANCZOS)


def count_images(directory: Path) -> int:
    """Return how many usable picture files a dataset folder holds (0 if it does not exist)."""
    if not directory.is_dir():
        return 0
    return sum(1 for p in directory.iterdir() if p.is_file() and p.suffix.lower() in _SUPPORTED_IMAGE_SUFFIXES)


def _resolve_image_pool(images: Sequence[Path | str | Image.Image] | Path | str) -> list[Path | str | Image.Image]:
    if isinstance(images, (Path, str)):
        directory = Path(images)
        if not directory.is_dir():
            raise ValueError(f"Image directory does not exist: {directory}")
        pool: list[Path | str | Image.Image] = sorted(
            p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in _SUPPORTED_IMAGE_SUFFIXES
        )
    else:
        pool = list(images)
    if not pool:
        raise ValueError("images must contain at least one image")
    return pool


def _load_and_crop(
    source: Path | str | Image.Image,
    target_w: int,
    target_h: int,
    rng: random.Random,
) -> tuple[Image.Image, str]:
    if isinstance(source, Image.Image):
        img = ImageOps.exif_transpose(source).convert("RGB")
        source_name = getattr(source, "filename", "") or "memory"
    else:
        path = Path(source)
        with Image.open(path) as raw:
            img = ImageOps.exif_transpose(raw).convert("RGB")
        source_name = path.name

    iw, ih = img.size
    if iw < target_w or ih < target_h:
        raise _AttemptQCFailed("image_too_small")

    aspect = target_w / target_h
    if iw / ih >= aspect:
        max_ch = ih
        max_cw = min(iw, int(round(ih * aspect)))
    else:
        max_cw = iw
        max_ch = min(ih, int(round(iw / aspect)))

    if max_cw < target_w or max_ch < target_h:
        raise _AttemptQCFailed("image_too_small")

    min_scale = max(target_w / max_cw, target_h / max_ch, 0.65)
    if min_scale >= 1.0:
        cw, ch = max_cw, max_ch
    else:
        scale = rng.uniform(min_scale, 1.0)
        cw = max(target_w, min(max_cw, int(round(max_cw * scale))))
        ch = max(target_h, min(max_ch, int(round(cw / aspect))))

    crop_x = rng.randint(0, iw - cw)
    crop_y = rng.randint(0, ih - ch)
    cropped = img.crop((crop_x, crop_y, crop_x + cw, crop_y + ch))
    resized = cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)
    return resized, source_name


def _boxes_separated(
    box_a: tuple[int, int, int, int],
    box_b: tuple[int, int, int, int],
    min_sep: int,
) -> bool:
    return (
        box_a[2] + min_sep <= box_b[0]
        or box_b[2] + min_sep <= box_a[0]
        or box_a[3] + min_sep <= box_b[1]
        or box_b[3] + min_sep <= box_a[1]
    )


def _zncc(vals_a: Sequence[int], vals_b: Sequence[int]) -> float:
    n = len(vals_a)
    mean_a = sum(vals_a) / n
    mean_b = sum(vals_b) / n
    da = [v - mean_a for v in vals_a]
    db = [v - mean_b for v in vals_b]
    denom = math.sqrt(sum(x * x for x in da) * sum(y * y for y in db))
    if denom <= 1e-9:
        return 1.0
    return sum(x * y for x, y in zip(da, db)) / denom


def _check_image_and_target_qc(
    base_img: Image.Image,
    target_box: tuple[int, int, int, int],
    mask: Image.Image,
    preset: PresetConfig,
    qc: QCConfig,
) -> None:
    w, h = base_img.size
    margin = qc.border_margin_px
    tx, ty, tx2, ty2 = target_box
    pw = tx2 - tx
    ph = ty2 - ty

    if tx < max(margin, qc.min_target_x_offset_px) or tx2 > w - margin or ty < margin or ty2 > h - margin:
        raise _AttemptQCFailed("target_out_of_bounds")

    gray = base_img.convert("L")
    img_std = ImageStat.Stat(gray).stddev[0]
    if img_std < qc.min_image_std:
        raise _AttemptQCFailed("low_image_std")

    edge_energy = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).mean[0]
    if edge_energy < qc.min_edge_energy:
        raise _AttemptQCFailed("low_edge_energy")

    # Mask thresholded to binary >127 so partial border pixels don't skew target contrast
    binary_mask = mask.point(lambda p: 255 if p >= 128 else 0)
    target_contrast = ImageStat.Stat(gray.crop(target_box), mask=binary_mask).stddev[0]
    if target_contrast < qc.min_target_contrast:
        raise _AttemptQCFailed("low_target_contrast")

    target_flat = [
        c
        for px in base_img.crop(target_box).resize((16, 16), Image.Resampling.BILINEAR).get_flattened_data()
        for c in px
    ]
    min_skip = max(preset.tolerance * 2, pw)
    step = max(8, preset.tolerance)
    for cx in range(margin, w - margin - pw + 1, step):
        if abs(cx - tx) < min_skip:
            continue
        cand_flat = [
            c
            for px in base_img.crop((cx, ty, cx + pw, ty + ph))
            .resize((16, 16), Image.Resampling.BILINEAR)
            .get_flattened_data()
            for c in px
        ]
        mad_sim = 1.0 - sum(abs(a - b) for a, b in zip(target_flat, cand_flat)) / (len(target_flat) * 255.0)
        sim = min(_zncc(target_flat, cand_flat), mad_sim)
        if sim > qc.max_ambiguity_similarity:
            raise _AttemptQCFailed("ambiguous_target")


def _apply_distortions(img: Image.Image, preset: PresetConfig, rng: random.Random) -> Image.Image:
    out = img
    if preset.blur_radius > 0:
        out = out.filter(ImageFilter.GaussianBlur(radius=preset.blur_radius))

    if preset.noise_ratio > 0:
        w, h = out.size
        total = w * h
        noisy_count = max(1, min(total, round(total * preset.noise_ratio)))
        raw = bytearray(out.tobytes())
        for idx in rng.sample(range(total), noisy_count):
            base = idx * 3
            delta = rng.choice((-1, 1)) * rng.randint(18, 55)
            for c in range(3):
                val = raw[base + c] + delta
                raw[base + c] = 0 if val < 0 else (255 if val > 255 else val)
        out = Image.frombytes("RGB", (w, h), bytes(raw))

    return out


def _mask_border(mask: Image.Image) -> Image.Image:
    """Return the outline of a mask, including edges that touch the bounding box."""
    padded = ImageOps.expand(mask, border=2, fill=0)
    eroded = padded.filter(ImageFilter.MinFilter(3)).crop((2, 2, 2 + mask.width, 2 + mask.height))
    return ImageChops.subtract(mask, eroded)


def _punch_gap(bg_rgba: Image.Image, x: int, y: int, mask: Image.Image) -> None:
    mw, mh = mask.size
    overlay = Image.new("RGBA", (mw, mh), (28, 17, 36, 160))
    border = _mask_border(mask)
    border_img = Image.new("RGBA", (mw, mh), (255, 255, 255, 190))

    region = bg_rgba.crop((x, y, x + mw, y + mh))
    region = Image.composite(Image.alpha_composite(region, overlay), region, mask)
    region = Image.composite(Image.alpha_composite(region, border_img), region, border)
    bg_rgba.paste(region, (x, y))


def _cut_piece(work_img: Image.Image, x: int, y: int, mask: Image.Image) -> Image.Image:
    mw, mh = mask.size
    patch = work_img.crop((x, y, x + mw, y + mh)).convert("RGBA")
    border = _mask_border(mask)
    border_img = Image.new("RGBA", (mw, mh), (255, 255, 255, 235))
    patch = Image.composite(Image.alpha_composite(patch, border_img), patch, border)

    # Zero RGB outside the mask so no surrounding scene pixels remain in transparent areas.
    transparent = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
    piece = Image.composite(patch, transparent, mask)
    piece.putalpha(mask)
    return piece


def _encode_png_data_url(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG", pnginfo=None, optimize=False)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _generate_once(
    preset: PresetConfig,
    image_pool: list[Path | str | Image.Image],
    rng: random.Random,
    qc: QCConfig,
) -> Puzzle:
    source = rng.choice(image_pool)
    base_img, source_name = _load_and_crop(source, preset.image_width, preset.image_height, rng)

    edges = tuple(rng.choice(_EDGE_STATES) for _ in range(4))
    mask = build_jigsaw_mask(preset.puzzle_size, edges)
    pw, ph = mask.size

    margin = qc.border_margin_px
    min_x = max(margin, qc.min_target_x_offset_px)
    max_x = preset.image_width - margin - pw
    min_y = margin
    max_y = preset.image_height - margin - ph
    if max_x < min_x or max_y < min_y:
        raise _AttemptQCFailed("target_out_of_bounds")

    target_x = rng.randint(min_x, max_x)
    y = rng.randint(min_y, max_y)
    target_box = (target_x, y, target_x + pw, y + ph)

    _check_image_and_target_qc(base_img, target_box, mask, preset, qc)

    placed_boxes: list[tuple[int, int, int, int]] = [target_box]
    decoys: list[tuple[Image.Image, int, int, tuple[int, int, int, int]]] = []
    for _ in range(preset.decoy_count):
        decoy_edges = tuple(rng.choice(_EDGE_STATES) for _ in range(4))
        if decoy_edges == edges:
            decoy_edges = ((edges[0] + 1) if edges[0] < 1 else -1, edges[1], edges[2], edges[3])
        decoy_mask = build_jigsaw_mask(preset.puzzle_size, decoy_edges)
        dw, dh = decoy_mask.size
        d_max_x = preset.image_width - margin - dw
        d_max_y = preset.image_height - margin - dh
        if d_max_x < margin or d_max_y < margin:
            raise _AttemptQCFailed("decoy_out_of_bounds")

        found_box: tuple[int, int, int, int] | None = None
        for _try in range(40):
            dx = rng.randint(margin, d_max_x)
            dy = rng.randint(margin, d_max_y)
            cand_box = (dx, dy, dx + dw, dy + dh)
            if all(_boxes_separated(cand_box, existing, qc.min_decoy_separation_px) for existing in placed_boxes):
                found_box = cand_box
                break
        if found_box is None:
            raise _AttemptQCFailed("decoy_overlap")
        placed_boxes.append(found_box)
        decoys.append((decoy_mask, found_box[0], found_box[1], found_box))

    work_img = _apply_distortions(base_img, preset, rng)
    piece_img = _cut_piece(work_img, target_x, y, mask)

    bg_rgba = work_img.convert("RGBA")
    _punch_gap(bg_rgba, target_x, y, mask)
    for decoy_mask, dx, dy, _box in decoys:
        _punch_gap(bg_rgba, dx, dy, decoy_mask)
    bg_rgb = bg_rgba.convert("RGB")

    return Puzzle(
        bg_image=_encode_png_data_url(bg_rgb),
        piece_image=_encode_png_data_url(piece_img),
        y=y,
        width=preset.image_width,
        height=preset.image_height,
        target_x=target_x,
        piece_width=pw,
        piece_height=ph,
        edges=edges,
        decoy_boxes=tuple(d[3] for d in decoys),
        source_image=source_name,
        qc_attempts=1,
    )


def generate(
    preset: PresetConfig,
    images: Sequence[Path | str | Image.Image] | Path | str,
    rng: random.Random | None = None,
    *,
    qc: QCConfig | None = None,
) -> Puzzle:
    """Generate a Hybrid Slider puzzle with QC retries (initial + qc.max_retries)."""
    pool = _resolve_image_pool(images)
    active_rng = rng if rng is not None else secrets.SystemRandom()
    active_qc = qc if qc is not None else QCConfig()

    reasons: list[str] = []
    max_attempts = 1 + active_qc.max_retries
    for attempt in range(1, max_attempts + 1):
        try:
            puzzle = _generate_once(preset, pool, active_rng, active_qc)
            if attempt == 1:
                return puzzle
            return Puzzle(
                bg_image=puzzle.bg_image,
                piece_image=puzzle.piece_image,
                y=puzzle.y,
                width=puzzle.width,
                height=puzzle.height,
                target_x=puzzle.target_x,
                piece_width=puzzle.piece_width,
                piece_height=puzzle.piece_height,
                edges=puzzle.edges,
                decoy_boxes=puzzle.decoy_boxes,
                source_image=puzzle.source_image,
                qc_attempts=attempt,
            )
        except _AttemptQCFailed as exc:
            reasons.append(exc.reason)

    raise SliderGenerationError(
        f"Slider puzzle failed QC after {max_attempts} attempts: {', '.join(reasons)}",
        reasons=tuple(reasons),
    )
