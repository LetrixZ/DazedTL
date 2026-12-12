"""Hermetic tests for Visual QA measure.py on synthetic PNGs."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dazedtl.engine.util.visual_qa import measure
from PIL import Image, ImageDraw


class VisualQaMeasureTests(unittest.TestCase):
    def test_analyze_clean_blank_border_clip_and_tofu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Clean UI frame (dark bg, centered light box, 10px margin).
            clean = root / "clean.png"
            img = Image.new("RGB", (200, 120), (20, 20, 30))
            draw = ImageDraw.Draw(img)
            draw.rectangle((30, 30, 170, 90), fill=(220, 220, 220))
            img.save(clean)
            self.assertEqual(measure.analyze_capture(clean), [])

            # 2. Blank frame -> blocking layout fault.
            blank = root / "blank.png"
            Image.new("RGB", (200, 120), (0, 0, 0)).save(blank)
            blank_faults = measure.analyze_capture(blank)
            self.assertTrue(any(f["source"] == "auto:blank" for f in blank_faults))
            # The same blank share, read directly for a tour's captures.
            self.assertTrue(measure.is_blank_capture(blank))
            self.assertFalse(measure.is_blank_capture(clean))
            self.assertFalse(measure.is_blank_capture(root / "missing.png"))

            # 3. Frozen frame -> minor layout fault when identical to prev.
            frozen_faults = measure.analyze_capture(clean, prev_png=clean)
            self.assertTrue(any(f["source"] == "auto:frozen" for f in frozen_faults))

            # 4. Border-clipped frame vs clean original -> blocking overflow fault.
            clipped = root / "clipped.png"
            cimg = Image.new("RGB", (200, 120), (20, 20, 30))
            cdraw = ImageDraw.Draw(cimg)
            cdraw.rectangle((30, 30, 170, 90), fill=(220, 220, 220))
            cdraw.rectangle((198, 20, 199, 80), fill=(255, 255, 255))
            cimg.save(clipped)
            clip_faults = measure.analyze_capture(clipped, original_png=clean)
            self.assertTrue(any(f["source"] == "auto:border-clip" for f in clip_faults))

            # 5. Tofu boxes -> hollow rectangles detected.
            tofu = root / "tofu.png"
            timg = Image.new("RGB", (200, 120), (10, 10, 10))
            tdraw = ImageDraw.Draw(timg)
            for bx in (40, 60, 80):
                tdraw.rectangle((bx, 40, bx + 10, 52), outline=(255, 255, 255), width=1)
            timg.save(tofu)
            tofu_faults = measure.analyze_capture(tofu)
            self.assertTrue(any(f["source"] == "auto:tofu" for f in tofu_faults))

    def test_hook_labels_detects_overflow_and_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clean = Path(tmp) / "screen.png"
            img = Image.new("RGB", (320, 240), (20, 20, 30))
            ImageDraw.Draw(img).rectangle((40, 40, 200, 100), fill=(220, 220, 220))
            img.save(clean)
            labels = [
                {
                    "box": "title",
                    "text": "Very Long Title",
                    "x": 10,
                    "y": 10,
                    "width": 100,
                    "height": 24,
                    "scrollWidth": 150,
                    "screen_width": 320,
                    "screen_height": 240,
                },
                {
                    "box": "subtitle",
                    "text": "Sub",
                    "x": 50,
                    "y": 15,
                    "width": 100,
                    "height": 24,
                    "scrollWidth": 40,
                    "screen_width": 320,
                    "screen_height": 240,
                },
            ]
            faults = measure.analyze_capture(clean, hook_labels=labels)
            sources = {f["source"] for f in faults}
            self.assertIn("auto:hook-overflow", sources)
            self.assertIn("auto:hook-overlap", sources)

            # Original comparison suppresses pre-existing overlap & offscreen,
            # while still flagging translation-introduced truncation/overflow.
            build_labels = [
                *labels,
                {
                    "box": "clipped",
                    "text": "Clipped",
                    "x": 10,
                    "y": 90,
                    "width": 50,
                    "height": 20,
                    "scrollWidth": 40,
                    "truncated": "1",
                    "screen_width": 320,
                    "screen_height": 240,
                },
                {
                    "box": "existing_edge",
                    "text": "Edge",
                    "x": 280,
                    "y": 90,
                    "width": 60,
                    "height": 20,
                    "scrollWidth": 40,
                    "screen_width": 320,
                    "screen_height": 240,
                },
            ]
            orig_labels = [
                {**labels[0], "scrollWidth": 80},
                labels[1],
                {
                    "box": "existing_edge",
                    "text": "元の文字",
                    "x": 280,
                    "y": 90,
                    "width": 60,
                    "height": 20,
                    "scrollWidth": 40,
                    "screen_width": 320,
                    "screen_height": 240,
                },
            ]
            diff_faults = measure.analyze_capture(
                clean, hook_labels=build_labels, orig_hook_labels=orig_labels, ocr=False
            )
            diff_sources = [f["source"] for f in diff_faults]
            self.assertEqual(
                diff_sources.count("auto:hook-overflow"), 2
            )  # title + clipped
            self.assertNotIn("auto:hook-overlap", diff_sources)
            self.assertNotIn("auto:offscreen-x", diff_sources)

    def test_fit_pairs_budget_math(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "settings.png"
            img = Image.new("RGB", (400, 120), (15, 15, 20))
            draw = ImageDraw.Draw(img)
            # Left label column (x=20..120) and right widget column (x=180..320)
            draw.rectangle((20, 20, 120, 35), fill=(240, 240, 240))
            draw.rectangle((180, 20, 320, 35), fill=(240, 240, 240))
            draw.rectangle((20, 50, 110, 65), fill=(240, 240, 240))
            draw.rectangle((180, 50, 320, 65), fill=(240, 240, 240))
            img.save(png)

            res = measure.fit_pairs(
                png,
                [
                    {"source": "音量", "target": "Vol"},
                    {
                        "source": "設定",
                        "target": "A very long settings label that overflows",
                    },
                ],
            )
            self.assertEqual(res["total"], 2)
            self.assertGreaterEqual(res["overflow_count"], 1)

    def test_hook_labels_and_ocr_detect_untranslated_source_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean = root / "clean.png"
            img = Image.new("RGB", (320, 240), (20, 20, 30))
            ImageDraw.Draw(img).rectangle((40, 40, 200, 100), fill=(220, 220, 220))
            img.save(clean)

            blank = root / "blank.png"
            Image.new("RGB", (320, 240), (0, 0, 0)).save(blank)

            # Hooked label containing Japanese text -> auto:hook-untranslated.
            hooked = measure.analyze_capture(
                clean,
                ocr=False,
                hook_labels=[
                    {
                        "box": "dialog",
                        "text": "こんにちは",
                        "x": 10,
                        "y": 10,
                        "width": 100,
                        "height": 24,
                        "screen_width": 320,
                        "screen_height": 240,
                    },
                    {
                        "box": "ok",
                        "text": "Continue",
                        "x": 10,
                        "y": 50,
                        "width": 100,
                        "height": 24,
                        "screen_width": 320,
                        "screen_height": 240,
                    },
                ],
            )
            self.assertEqual(
                [f["source"] for f in hooked],
                ["auto:hook-untranslated"],
            )

            # Synthetic Tesseract TSV -> grouped line bbox, ignores low conf and English.
            tsv = (
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
                "5\t1\t1\t1\t1\t1\t10\t20\t30\t18\t85.0\t魔\n"
                "5\t1\t1\t1\t1\t2\t42\t20\t30\t18\t90.0\t法\n"
                "5\t1\t1\t1\t2\t1\t10\t50\t40\t18\t15.0\t低\n"
                "5\t1\t1\t1\t3\t1\t10\t80\t80\t18\t95.0\tSettings\n"
            )
            ocr_faults = measure.analyze_capture(clean, ocr_tsv=tsv)
            ocr_hits = [f for f in ocr_faults if f["source"] == "auto:ocr-untranslated"]
            self.assertEqual(len(ocr_hits), 1)
            self.assertEqual(
                ocr_hits[0]["bbox"],
                {"x": 10, "y": 20, "width": 62, "height": 18},
            )
            self.assertIn("魔法", ocr_hits[0]["description"])

            # Blank frames skip OCR even when ocr_tsv is supplied.
            blank_faults = measure.analyze_capture(blank, ocr_tsv=tsv)
            self.assertFalse(
                any(f["source"] == "auto:ocr-untranslated" for f in blank_faults)
            )

            # Missing tesseract binary degrades cleanly to [].
            with patch.object(shutil, "which", return_value=None):
                self.assertEqual(measure._detect_ocr_untranslated(clean), [])


if __name__ == "__main__":
    unittest.main()
