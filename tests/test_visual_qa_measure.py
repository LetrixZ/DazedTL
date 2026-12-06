"""Hermetic tests for Visual QA measure.py on synthetic PNGs."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
