"""Layout-budget measurement and automated visual-fault analysis for game screenshots.

Ported and hardened from ``gameqa/measure.py``. Keeps the ``rows``, ``gutters``,
``blobs``, ``budget``, and ``fit`` measurement primitives/CLI while adding
``analyze_capture`` for automated Visual QA checks (hooked geometry faults,
border clipping, blank/frozen frames, and tofu/missing-glyph clusters).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageFont, ImageStat
from util import system
from util.source_text import source_left

FALLBACK_FONTS = [
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    "DejaVuSans.ttf",
]


def load(png: str | Path) -> np.ndarray:
    return np.asarray(Image.open(png).convert("RGB")).astype(np.int16)


def bright_mask(a: np.ndarray, min_bright: int) -> np.ndarray:
    """Light pixels (text) on a dark UI."""
    return a.min(axis=2) > min_bright


def saturated_mask(a: np.ndarray, min_chroma: int, min_val: int) -> np.ndarray:
    """Chromatic fills (active buttons, highlights) regardless of hue."""
    chroma = a.max(axis=2) - a.min(axis=2)
    return (chroma > min_chroma) & (a.max(axis=2) > min_val)


def content_mask(
    a: np.ndarray,
    mode: str,
    min_bright: int,
    min_chroma: int = 60,
    min_val: int = 100,
) -> np.ndarray:
    bright = bright_mask(a, min_bright)
    if mode == "text":
        return bright
    return bright | saturated_mask(a, min_chroma, min_val)


def bands_from_projection(counts: np.ndarray, thresh: int, gap: int) -> list[tuple[int, int]]:
    active = np.nonzero(counts > thresh)[0]
    if not len(active):
        return []
    out, start = [], active[0]
    for prev, cur in zip(active, active[1:]):
        if cur - prev > gap:
            out.append((int(start), int(prev)))
            start = cur
    out.append((int(start), int(active[-1])))
    return out


def bbox(mask: np.ndarray, y0: int, y1: int, x0: int, x1: int):
    sub = mask[y0 : y1 + 1, x0 : x1 + 1]
    ys, xs = np.nonzero(sub)
    if not len(xs):
        return None
    return (x0 + int(xs.min()), x0 + int(xs.max()), y0 + int(ys.min()), y0 + int(ys.max()))


def text_rows(
    mask: np.ndarray, x0: int, x1: int, y0: int, y1: int, min_px: int = 8, gap: int = 6
) -> list[tuple[int, int]]:
    counts = mask[y0:y1, x0:x1].sum(axis=1)
    return [(a + y0, b + y0) for a, b in bands_from_projection(counts, min_px, gap)]


def gutters(
    mask: np.ndarray, y0: int, y1: int, x0: int, x1: int, min_gap: int = 12, thresh: int = 0
) -> list[tuple[int, int]]:
    counts = mask[y0:y1, x0:x1].sum(axis=0)
    empty = counts <= thresh
    idx = np.nonzero(empty)[0]
    if not len(idx):
        return []
    out, start = [], idx[0]
    for prev, cur in zip(idx, idx[1:]):
        if cur - prev > 1:
            out.append((int(start), int(prev)))
            start = cur
    out.append((int(start), int(idx[-1])))
    runs = [(x0 + a, x0 + b) for a, b in out]
    return [r for r in runs if r[1] - r[0] + 1 >= min_gap]


def rect_blobs(
    mask: np.ndarray, min_h: int = 8, min_w: int = 20, gap: int = 4
) -> list[tuple[int, int, int, int]]:
    out = []
    for y0, y1 in text_rows(mask, 0, mask.shape[1], 0, mask.shape[0], min_px=min_w // 2, gap=gap):
        if y1 - y0 + 1 < min_h:
            continue
        counts = mask[y0 : y1 + 1].sum(axis=0)
        for xa, xb in bands_from_projection(counts, (y1 - y0 + 1) // 2, gap):
            if xb - xa + 1 >= min_w:
                out.append((xa, xb, y0, y1))
    return out


def load_font(path: str | None, size: int) -> tuple[Any, str, bool]:
    if path:
        return ImageFont.truetype(str(path), size), Path(path).name, True
    for cand in FALLBACK_FONTS:
        try:
            return ImageFont.truetype(cand, size), f"{Path(cand).name} (proxy)", False
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size), "Pillow default (proxy)", False
    except TypeError:
        return ImageFont.load_default(), "Pillow bitmap default (proxy)", False


def text_width(text: str, font: Any) -> int:
    box = font.getbbox(text)
    return int(box[2] - box[0])


def measure(
    a: np.ndarray,
    min_bright: int = 170,
    x0: int = 0,
    x1: int | None = None,
    y0: int = 0,
    y1: int | None = None,
    mode: str = "content",
) -> dict[str, Any]:
    height, width, _ = a.shape
    x1_val = width if x1 is None else min(x1, width)
    y1_val = height if y1 is None else min(y1, height)
    mask = content_mask(a, mode, min_bright)
    glyphs = bright_mask(a, min_bright)

    rows = [(ya, yb) for ya, yb in text_rows(mask, x0, x1_val, y0, y1_val) if yb - ya >= 4]
    if not rows:
        return {"error": "no rows detected; try a lower --min-bright or narrower --x0/--x1/--y0/--y1"}

    whole = bbox(glyphs, rows[0][0], rows[-1][1], x0, x1_val)
    if not whole:
        return {"error": "rows found but no glyphs; try lower --min-bright"}
    text_left, text_right = whole[0], whole[1]

    gs = gutters(mask, rows[0][0], rows[-1][1] + 1, text_left, text_right + 1, min_gap=16)
    inner = [g for g in gs if g[0] > text_left + 8 and g[1] < text_right - 8]
    separator = max(inner, key=lambda g: g[1] - g[0]) if inner else None
    label_right = separator[0] - 1 if separator else text_right

    extents = []
    for ya, yb in rows:
        full = bbox(glyphs, ya, yb, x0, x1_val)
        lab = bbox(glyphs, ya, yb, text_left, label_right)
        if not full:
            continue
        extents.append(
            {
                "y0": full[2],
                "y1": full[3],
                "x0": full[0],
                "x1": full[1],
                "w": full[1] - full[0] + 1,
                "h": full[3] - full[2] + 1,
                "label_w": (lab[1] - lab[0] + 1) if lab else None,
                "label_h": (lab[3] - lab[2] + 1) if lab else None,
            }
        )

    label_ws = [e["label_w"] for e in extents if e["label_w"]]
    label_hs = [e["label_h"] for e in extents if e["label_h"] and 6 <= e["label_h"] <= 80]
    glyph_h = int(np.median(label_hs)) if label_hs else 0
    gutter_px = (separator[1] + 1 - text_left) if separator else None

    return {
        "rows": extents,
        "row_count": len(extents),
        "text_span": {"x0": text_left, "x1": text_right},
        "separator": separator,
        "label_max_w": max(label_ws) if label_ws else None,
        "label_gutter_px": gutter_px,
        "glyph_h_median": glyph_h,
        "font_size_estimate": round(glyph_h / 0.88) if glyph_h else None,
    }


def fit_pairs(
    png: str | Path,
    pairs: list[dict[str, str]] | dict[str, str],
    *,
    font_path: str | None = None,
    font_size: int | None = None,
    budget: int | None = None,
    min_bright: int = 170,
) -> dict[str, Any]:
    """Measure candidate translations against the measured label gutter budget."""
    a = load(png)
    res = measure(a, min_bright=min_bright)
    if "error" in res and budget is None:
        return {"error": res["error"], "overflow_count": 0, "total": 0, "results": []}
    eff_budget = budget or res.get("label_gutter_px")
    if not eff_budget:
        return {"error": "no label gutter found; pass budget explicitly", "overflow_count": 0, "total": 0, "results": []}
    size = font_size or res.get("font_size_estimate") or 18
    font, font_name, exact = load_font(font_path, size)
    if isinstance(pairs, dict):
        items = [{"source": k, "target": v} for k, v in pairs.items()]
    else:
        items = list(pairs)
    rows = []
    over = 0
    for item in items:
        tgt = str(item.get("target", ""))
        used = text_width(tgt, font)
        overflow = max(0, used - eff_budget)
        if overflow > 0:
            over += 1
        rows.append(
            {
                "source": item.get("source", ""),
                "target": tgt,
                "used": used,
                "budget": eff_budget,
                "overflow": overflow,
            }
        )
    return {
        "budget": eff_budget,
        "font": font_name,
        "font_size": size,
        "exact": exact,
        "overflow_count": over,
        "total": len(items),
        "results": rows,
    }


# ---------------------------------------------------------------------------
# Automated Visual QA Fault Detection
# ---------------------------------------------------------------------------


def dominant_share(image: Image.Image) -> float:
    """The share of a frame its commonest quantized colour covers: 1.0 for
    a flat frame, near 0 for a drawn one."""
    small = image.convert("RGB").resize((160, 90), Image.Resampling.BOX)
    quant = np.asarray(small, dtype=np.uint8) >> 4
    _, counts = np.unique(quant.reshape(-1, 3), axis=0, return_counts=True)
    return int(counts.max()) / (160 * 90)


def is_blank_capture(png: str | Path) -> bool:
    """Whether a captured PNG is nearly one flat colour, by the same share
    `_detect_blank_or_frozen` faults: under 3% of pixels any other colour.
    An unreadable capture is not blank."""
    try:
        with Image.open(png) as image:
            return dominant_share(image) > 0.97
    except OSError, ValueError:
        return False


def _detect_blank_or_frozen(
    build_img: Image.Image, prev_img: Image.Image | None
) -> list[dict[str, Any]]:
    faults: list[dict[str, Any]] = []
    drawn_share = 1.0 - dominant_share(build_img)
    if drawn_share < 0.03:
        faults.append(
            {
                "kind": "layout",
                "severity": "blocking",
                "source": "auto:blank",
                "description": f"Captured frame is nearly blank ({drawn_share:.1%} non-flat pixels).",
                "fix": "game",
            }
        )
    elif prev_img is not None and prev_img.size == build_img.size:
        diff = ImageStat.Stat(
            ImageChops.difference(build_img.convert("L"), prev_img.convert("L"))
        ).mean[0]
        if diff < 0.5:
            faults.append(
                {
                    "kind": "layout",
                    "severity": "minor",
                    "source": "auto:frozen",
                    "description": "Frame is identical to the previous tour step (input may not have advanced).",
                    "fix": "game",
                }
            )
    return faults


def _detect_border_clipping(
    build_arr: np.ndarray, orig_arr: np.ndarray | None
) -> list[dict[str, Any]]:
    """Flag high-contrast glyph strokes touching within 2px of client edges."""
    h, w, _ = build_arr.shape
    if h < 16 or w < 16:
        return []
    b_lum = build_arr.mean(axis=2)
    # High-contrast foreground relative to local 5px border median.
    edge_band = np.concatenate([b_lum[:2, :].ravel(), b_lum[-2:, :].ravel(), b_lum[:, :2].ravel(), b_lum[:, -2:].ravel()])
    bg = float(np.median(edge_band))
    b_fg = np.abs(b_lum - bg) > 85
    edge_hits = int(
        b_fg[:2, :].sum() + b_fg[-2:, :].sum() + b_fg[:, :2].sum() + b_fg[:, -2:].sum()
    )
    if edge_hits < 12:
        return []
    if orig_arr is not None and orig_arr.shape == build_arr.shape:
        o_lum = orig_arr.mean(axis=2)
        o_edge = np.concatenate([o_lum[:2, :].ravel(), o_lum[-2:, :].ravel(), o_lum[:, :2].ravel(), o_lum[:, -2:].ravel()])
        o_bg = float(np.median(o_edge))
        o_fg = np.abs(o_lum - o_bg) > 85
        orig_hits = int(
            o_fg[:2, :].sum() + o_fg[-2:, :].sum() + o_fg[:, :2].sum() + o_fg[:, -2:].sum()
        )
        if orig_hits >= edge_hits * 0.7:
            return []
    return [
        {
            "kind": "overflow",
            "severity": "blocking",
            "source": "auto:border-clip",
            "description": f"High-contrast pixels ({edge_hits}px) touch within 2px of the screen edge.",
            "fix": "text-qa",
        }
    ]


def _detect_tofu_boxes(build_arr: np.ndarray) -> list[dict[str, Any]]:
    """Detect uniform hollow rectangular glyph clusters (``□`` / ``▯``)."""
    lum = build_arr.mean(axis=2)
    mask = lum > 180
    h, w = mask.shape
    ys, xs = np.nonzero(mask)
    if len(xs) < 20 or len(xs) > h * w * 0.4:
        return []
    tofu_count = 0
    for y0, y1 in text_rows(mask, 0, w, 0, h, min_px=4, gap=2):
        rh = y1 - y0 + 1
        if not (8 <= rh <= 24):
            continue
        col_runs = bands_from_projection(mask[y0 : y1 + 1, :].sum(axis=0), 1, 1)
        for x0, x1 in col_runs:
            rw = x1 - x0 + 1
            if not (6 <= rw <= 20):
                continue
            box = mask[y0 : y1 + 1, x0 : x1 + 1]
            top_on = box[0, :].mean() > 0.75
            bot_on = box[-1, :].mean() > 0.75
            left_on = box[:, 0].mean() > 0.75
            right_on = box[:, -1].mean() > 0.75
            interior_empty = (
                box[2:-2, 2:-2].mean() < 0.15 if rh >= 6 and rw >= 6 else False
            )
            if top_on and bot_on and left_on and right_on and interior_empty:
                tofu_count += 1
    if tofu_count >= 2:
        return [
            {
                "kind": "layout",
                "severity": "blocking",
                "source": "auto:tofu",
                "description": f"Detected {tofu_count} hollow rectangle glyph(s) (missing font glyphs / tofu).",
                "fix": "injection",
            }
        ]
    return []


def _check_hook_labels(
    hook_labels: list[dict[str, Any]],
    orig_hook_labels: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    orig_overlaps: set[tuple[str, str]] = set()
    orig_extents: dict[str, tuple[int, int, int, int]] = {}
    if orig_hook_labels:
        orig_rects: list[tuple[str, int, int, int, int]] = []
        for orow in orig_hook_labels:
            obox = str(orow.get("box") or "text")
            ox = int(float(orow.get("x") or 0))
            oy = int(float(orow.get("y") or 0))
            ow = int(float(orow.get("width") or 0))
            oh = int(float(orow.get("height") or 0))
            orig_rects.append((obox, ox, oy, ow, oh))
            prev = orig_extents.get(obox)
            if prev is None:
                orig_extents[obox] = (ox, ox + ow, oy, oy + oh)
            else:
                orig_extents[obox] = (
                    min(prev[0], ox),
                    max(prev[1], ox + ow),
                    min(prev[2], oy),
                    max(prev[3], oy + oh),
                )
        for i in range(len(orig_rects)):
            b1, x1, y1, w1, h1 = orig_rects[i]
            for j in range(i + 1, len(orig_rects)):
                b2, x2, y2, w2, h2 = orig_rects[j]
                if b1 == b2:
                    continue
                ix = max(0, min(x1 + w1, x2 + w2) - max(x1, x2))
                iy = max(0, min(y1 + h1, y2 + h2) - max(y1, y2))
                if ix > 4 and iy > 4:
                    orig_overlaps.add((min(b1, b2), max(b1, b2)))

    faults: list[dict[str, Any]] = []
    rects: list[tuple[str, str, int, int, int, int]] = []
    for row in hook_labels:
        box = str(row.get("box") or "text")
        text = str(row.get("text") or "")
        x = int(float(row.get("x") or 0))
        y = int(float(row.get("y") or 0))
        w = int(float(row.get("width") or 0))
        h = int(float(row.get("height") or 0))
        sw = int(float(row.get("screen_width") or 0))
        sh = int(float(row.get("screen_height") or 0))
        scroll_w = int(float(row.get("scrollWidth") or w))
        truncated = str(row.get("truncated") or "0") in ("1", "true", "True")
        orig_box = orig_extents.get(box)

        if truncated or (w > 0 and scroll_w > w + 2):
            faults.append(
                {
                    "kind": "overflow",
                    "severity": "blocking",
                    "source": "auto:hook-overflow",
                    "description": f"[{box}] Text overflows container ({scroll_w}px > {w}px): {text[:60]}",
                    "fix": "text-qa",
                }
            )
        off_left = x < 0 and (orig_box is None or x < orig_box[0])
        off_right = x + w > sw and (orig_box is None or x + w > orig_box[1])
        if sw > 0 and (off_left or off_right):
            faults.append(
                {
                    "kind": "overflow",
                    "severity": "blocking",
                    "source": "auto:offscreen-x",
                    "description": f"[{box}] Text extends past horizontal screen bounds ({x}..{x + w} vs {sw}px): {text[:60]}",
                    "fix": "text-qa",
                }
            )
        off_top = y < 0 and (orig_box is None or y < orig_box[2])
        off_bot = y + h > sh and (orig_box is None or y + h > orig_box[3])
        if sh > 0 and (off_top or off_bot):
            faults.append(
                {
                    "kind": "overflow",
                    "severity": "blocking",
                    "source": "auto:below-screen",
                    "description": f"[{box}] Text extends past vertical screen bounds ({y}..{y + h} vs {sh}px): {text[:60]}",
                    "fix": "text-qa",
                }
            )
        if text and source_left(text):
            faults.append(
                {
                    "kind": "untranslated",
                    "severity": "blocking",
                    "source": "auto:hook-untranslated",
                    "description": f"[{box}] Untranslated source text at ({x},{y} {w}x{h}px): {text[:60]}",
                    "fix": "text-qa",
                }
            )
        rects.append((box, text, x, y, w, h))

    # Pairwise overlap across distinct boxes.
    for i in range(len(rects)):
        b1, t1, x1, y1, w1, h1 = rects[i]
        for j in range(i + 1, len(rects)):
            b2, t2, x2, y2, w2, h2 = rects[j]
            if b1 == b2:
                continue
            if (min(b1, b2), max(b1, b2)) in orig_overlaps:
                continue
            ix = max(0, min(x1 + w1, x2 + w2) - max(x1, x2))
            iy = max(0, min(y1 + h1, y2 + h2) - max(y1, y2))
            if ix > 4 and iy > 4:
                faults.append(
                    {
                        "kind": "overlap",
                        "severity": "blocking",
                        "source": "auto:hook-overlap",
                        "description": f"Boxes [{b1}] and [{b2}] overlap by {ix}x{iy}px ({t1[:25]} / {t2[:25]}).",
                        "fix": "injection",
                    }
                )
    return faults


def _detect_ocr_untranslated(
    build_png: str | Path,
    *,
    ocr_tsv: str | None = None,
    min_conf: float = 40.0,
) -> list[dict[str, Any]]:
    """Run local Tesseract (if available) or parse *ocr_tsv* for leftover source text."""
    if ocr_tsv is None:
        tesseract = shutil.which("tesseract")
        if not tesseract:
            return []
        try:
            proc = system.run(
                [tesseract, str(build_png), "stdout", "-l", "jpn+eng", "--psm", "6", "tsv"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (OSError, ValueError):
            return []
        if proc.returncode != 0 or not proc.stdout:
            return []
        tsv_text = proc.stdout
    else:
        tsv_text = ocr_tsv

    lines = tsv_text.splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    needed = ("block_num", "par_num", "line_num", "left", "top", "width", "height", "conf", "text")
    if any(col not in header for col in needed):
        return []
    idx = {col: header.index(col) for col in needed}

    grouped: dict[tuple[str, str, str], list[tuple[int, int, int, int, str]]] = {}
    for raw in lines[1:]:
        fields = raw.split("\t")
        if len(fields) != len(header):
            continue
        text = fields[idx["text"]].strip()
        if not text:
            continue
        try:
            conf = float(fields[idx["conf"]])
            x = int(float(fields[idx["left"]]))
            y = int(float(fields[idx["top"]]))
            w = int(float(fields[idx["width"]]))
            h = int(float(fields[idx["height"]]))
        except ValueError:
            continue
        if conf < min_conf or not source_left(text):
            continue
        key = (
            fields[idx["block_num"]],
            fields[idx["par_num"]],
            fields[idx["line_num"]],
        )
        grouped.setdefault(key, []).append((x, y, x + max(0, w), y + max(0, h), text))

    faults: list[dict[str, Any]] = []
    for words in grouped.values():
        x0 = min(item[0] for item in words)
        y0 = min(item[1] for item in words)
        x1 = max(item[2] for item in words)
        y1 = max(item[3] for item in words)
        bw, bh = x1 - x0, y1 - y0
        snippet = "".join(item[4] for item in words)
        faults.append(
            {
                "kind": "untranslated",
                "severity": "blocking",
                "source": "auto:ocr-untranslated",
                "description": f"OCR detected untranslated text at ({x0},{y0} {bw}x{bh}px): {snippet[:60]}",
                "fix": "text-qa",
                "bbox": {"x": x0, "y": y0, "width": bw, "height": bh},
            }
        )
        if len(faults) >= 10:
            break
    return faults


def analyze_capture(
    build_png: str | Path,
    original_png: str | Path | None = None,
    prev_png: str | Path | None = None,
    hook_labels: list[dict[str, Any]] | None = None,
    *,
    orig_hook_labels: list[dict[str, Any]] | None = None,
    ocr: bool = True,
    ocr_tsv: str | None = None,
) -> list[dict[str, Any]]:
    """Run automated pixel + hooked-geometry fault checks on a captured screen."""
    build_img = Image.open(build_png).convert("RGB")
    build_arr = np.asarray(build_img).astype(np.int16)
    orig_arr = (
        np.asarray(Image.open(original_png).convert("RGB")).astype(np.int16)
        if original_png and Path(original_png).is_file()
        else None
    )
    prev_img = (
        Image.open(prev_png).convert("RGB")
        if prev_png and Path(prev_png).is_file()
        else None
    )

    faults: list[dict[str, Any]] = []
    faults.extend(_detect_blank_or_frozen(build_img, prev_img))
    faults.extend(_detect_border_clipping(build_arr, orig_arr))
    faults.extend(_detect_tofu_boxes(build_arr))
    if hook_labels:
        faults.extend(_check_hook_labels(hook_labels, orig_hook_labels=orig_hook_labels))
    if ocr and not any(f["source"] == "auto:blank" for f in faults):
        faults.extend(_detect_ocr_untranslated(build_png, ocr_tsv=ocr_tsv))
    return faults


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=["rows", "gutters", "blobs", "budget", "fit"])
    ap.add_argument("png")
    ap.add_argument("--min-bright", type=int, default=170)
    ap.add_argument("--mask", choices=["content", "text"], default="content")
    ap.add_argument("--x0", type=int, default=0)
    ap.add_argument("--x1", type=int, default=10**9)
    ap.add_argument("--y0", type=int, default=0)
    ap.add_argument("--y1", type=int, default=None)
    ap.add_argument("--min-gap", type=int, default=12)
    ap.add_argument("--font", help="TTF used by the translated build")
    ap.add_argument("--font-size", type=int)
    ap.add_argument("--pairs", help="JSON list of {source, target} for fit")
    ap.add_argument("--budget", type=int)
    args = ap.parse_args(argv)

    a = load(args.png)
    x1 = min(args.x1, a.shape[1])
    if args.command == "fit":
        pairs = json.loads(Path(args.pairs).read_text(encoding="utf-8"))
        out = fit_pairs(
            args.png,
            pairs,
            font_path=args.font,
            font_size=args.font_size,
            budget=args.budget,
            min_bright=args.min_bright,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if "error" not in out else 1

    res = measure(a, args.min_bright, args.x0, x1, args.y0, args.y1, args.mask)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if "error" not in res else 1


if __name__ == "__main__":
    sys.exit(main())
