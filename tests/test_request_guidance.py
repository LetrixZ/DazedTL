"""Per-request glossary/voice filtering and deterministic pre-QA lint hints."""

import tempfile
import unittest
from pathlib import Path

from dazedtl.translation import claims, request_guidance


class RequestGuidanceTests(unittest.TestCase):
    def test_matched_guidance_filters_terms_and_active_speakers(self):
        """Catches full-glossary noise or word-boundary misses like パン in パンツ."""
        glossary = (
            "## Characters\n"
            "ミナ (Mina) - Female - Polite, speaks formally.\n"
            "カイ (Kai) - Male - Gruff.\n\n"
            "## Terms\n"
            "パン (Bread)\n"
            "魔法石 (Mana Stone)\n"
            "回復薬 (Healing Potion)\n"
        )
        matched = request_guidance.matched_guidance(
            glossary,
            {"u1": "パンツを買った。", "u2": "魔法石を使う。"},
            {"u1": "ミナ", "u2": None},
        )
        self.assertEqual(
            matched.get("speakers"),
            ["ミナ (Mina) - Female - Polite, speaks formally."],
        )
        self.assertEqual(matched.get("terms"), ["魔法石 (Mana Stone)"])

        self.assertEqual(request_guidance.matched_guidance("", {"u1": "魔法石"}), {})
        self.assertEqual(
            request_guidance.matched_guidance(glossary, {"u1": "こんにちは"}), {}
        )

    def test_lint_batch_flags_missing_glossary_term_and_pronoun_slip(self):
        """Catches deterministic lint hints failing to surface on accept."""
        glossary = (
            "## Characters\nミナ (Mina) - Female\n\n## Terms\n魔法石 (Mana Stone)\n"
        )
        bad = request_guidance.lint_batch(
            glossary,
            "batch-1",
            "req-sha",
            {"u1": "魔法石を拾った。", "u2": "ミナが笑った。"},
            {"u1": "Picked up the magic rock.", "u2": "Mina smiled, and he waved."},
        )
        rules = {h["rule"] for h in bad}
        self.assertIn("glossary", rules)
        self.assertIn("gender-pronoun", rules)

        clean = request_guidance.lint_batch(
            glossary,
            "batch-1",
            "req-sha",
            {"u1": "魔法石を拾った。", "u2": "ミナが笑った。"},
            {"u1": "Picked up the Mana Stone.", "u2": "Mina smiled, and she waved."},
        )
        self.assertEqual(clean, [])

    def test_claims_printed_attaches_matched_glossary_only_when_relevant(self):
        """Catches _printed dropping matched_glossary or emitting empty dicts."""
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp)
            job = {"id": "run-1", "states": {"b1": {}, "b2": {}}}
            plan = {
                "source": str(game),
                "requests": [
                    {
                        "id": "b1",
                        "sources": {"u1": "魔法石だ。"},
                        "fingerprint": "fp1",
                        "constraints": {},
                        "context": {
                            "glossary": "## Terms\n魔法石 (Mana Stone)\n剣 (Sword)\n",
                            "speakers": {"u1": None},
                        },
                    },
                    {
                        "id": "b2",
                        "sources": {"u2": "おはよう。"},
                        "fingerprint": "fp2",
                        "constraints": {},
                        "context": {
                            "glossary": "## Terms\n魔法石 (Mana Stone)\n",
                            "speakers": {"u2": None},
                        },
                    },
                ],
            }
            printed_match = claims._printed(job, plan, "b1", "helper", "worker-1")
            self.assertEqual(
                printed_match["request"]["matched_glossary"],
                {"terms": ["魔法石 (Mana Stone)"]},
            )
            printed_none = claims._printed(job, plan, "b2", "helper", "worker-1")
            self.assertNotIn("matched_glossary", printed_none["request"])


if __name__ == "__main__":
    unittest.main()
