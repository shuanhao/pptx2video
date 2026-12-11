"""Issue 2: finite collocations and a particle following a protected term."""
import unittest

from src.subtitle_alignment import align_segments_with_word_boundaries
from src.subtitle_segmenter import (
    _display_width, _repair_term_particle_boundaries, _subtitle_text_for_span,
    _repair_repeated_quantity_boundaries,
    segment_notes_for_subtitles,
)


class LimitedGrammarTests(unittest.TestCase):
    def test_confirmed_collocations_preserve_their_meaning_unit(self):
        for text, phrase in (
            ("本系列課程主要對象為非 MPU 與 SoC FAE。", "非 MPU"),
            ("再依平台設計尋找或載入下一階段的啟動程式。", "尋找或載入"),
            ("對 FAE 來說，可以用同一筆量測值或同一筆命令。", "同一筆"),
        ):
            with self.subTest(phrase=phrase):
                result = segment_notes_for_subtitles(text)
                self.assertTrue(any(phrase in c["text"] for c in result), result)
                self.assertEqual("".join(c for c in text if c.isalnum()),
                                 "".join(c for s in result for c in s["text"] if c.isalnum()))
                self.assertTrue(all(_display_width(s["text"]) <= 36 for s in result))
        result = segment_notes_for_subtitles("再依平台設計尋找或載入下一階段的啟動程式。")
        self.assertEqual([c["text"] for c in result],
                         ["再依平台設計尋找或載入", "下一階段的啟動程式"])

    def test_reviewed_quantity_pair_keeps_the_action_with_first_object(self):
        text = "對 FAE 來說，可以用同一筆量測值或同一筆命令。"
        segments = segment_notes_for_subtitles(text)
        self.assertEqual([s["text"] for s in segments],
                         ["對 FAE 來說，可以用同一筆量測值", "或同一筆命令"])
        self.assertEqual(segments[0]["source_end_offset"], text.index("或"))
        self.assertEqual(segments[1]["source_start_offset"], text.index("或"))
        self.assertTrue(all(_display_width(s["text"]) <= 36 for s in segments))
        self.assertEqual("".join(text[s["source_start_offset"]:s["source_end_offset"]]
                                 for s in segments), text)
        events = [{"text": c, "offset_seconds": i * .2, "duration_seconds": .15}
                  for i, c in enumerate(text) if c.isalnum()]
        aligned, warnings = align_segments_with_word_boundaries(text, segments, events)
        self.assertFalse(warnings)
        self.assertTrue(all(c["end_seconds"] > c["start_seconds"] for c in aligned))
        self.assertTrue(all(a["end_seconds"] <= b["start_seconds"]
                            for a, b in zip(aligned, aligned[1:])))

    def test_quantity_repair_does_not_generalize_unreviewed_patterns(self):
        for text in ("可以看同一筆量測值或同一筆命令",
                     "可以用同一組量測值或同一組命令",
                     "可以用同一筆量測值與同一筆命令",
                     "可以用同一筆量測值或另一筆命令",
                     "可以用同一筆量測值，或同一筆命令"):
            cut = 3
            spans = [(0, cut), (cut, len(text))]
            with self.subTest(text=text):
                self.assertEqual(_repair_repeated_quantity_boundaries(
                    text, spans, 36), spans)

    def test_quantity_repair_preserves_paragraph_boundary(self):
        text = "可以用\n同一筆量測值或同一筆命令"
        spans = [(0, 3), (4, len(text))]
        self.assertEqual(_repair_repeated_quantity_boundaries(text, spans, 36), spans)

    def test_quantity_repair_width_conflict_preserves_pair(self):
        text = "對 FAE 來說，可以用同一筆量測值或同一筆命令"
        cut = text.index("同一筆")
        spans = [(0, cut), (cut, len(text))]
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            self.assertEqual(_repair_repeated_quantity_boundaries(
                text, spans, 30), spans)

    def test_quantity_repair_respects_protection_crossing_new_cut(self):
        text = "可以用同一筆量測值或同一筆命令"
        spans = [(0, 3), (3, len(text))]
        cut = text.index("或")
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            self.assertEqual(_repair_repeated_quantity_boundaries(
                text, spans, 36, ((cut - 3, len(text)),)), spans)

    def test_particle_attaches_after_protected_term(self):
        text = "提出 System Interconnect 的三個主要挑戰。"
        cut = text.index("的")
        term_start = text.index("System")
        term_end = term_start + len("System Interconnect")
        result = _repair_term_particle_boundaries(
            text, [(0, cut), (cut, len(text))], 36, ((term_start, term_end),))
        self.assertEqual(result, [(0, cut + 1), (cut + 1, len(text))])
        self.assertEqual([_subtitle_text_for_span(text, a, b) for a, b in result],
                         ["提出 System Interconnect 的", "三個主要挑戰"])

    def test_unprotected_noun_is_not_a_general_particle_rule(self):
        text = "系統功能的實際差異"
        cut = text.index("的")
        spans = [(0, cut), (cut, len(text))]
        self.assertEqual(_repair_term_particle_boundaries(text, spans, 36), spans)

    def test_dique_is_a_whole_word_not_a_particle(self):
        text = "System Interconnect 的確可以使用。"
        cut = text.index("的")
        spans = [(0, cut), (cut, len(text))]
        self.assertEqual(_repair_term_particle_boundaries(
            text, spans, 36, ((0, len("System Interconnect")),)), spans)

    def test_paragraph_boundary_is_preserved(self):
        text = "System Interconnect\n的三個主要挑戰。"
        cut = text.index("\n")
        spans = [(0, cut), (cut + 1, len(text))]
        self.assertEqual(_repair_term_particle_boundaries(
            text, spans, 36, ((0, cut),)), spans)

    def test_width_conflict_preserves_both_cues_and_warns(self):
        text = "System Interconnect 的三個主要挑戰。"
        cut = text.index("的")
        spans = [(0, cut), (cut, len(text))]
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            result = _repair_term_particle_boundaries(
                text, spans, 19, ((0, len("System Interconnect")),))
        self.assertEqual(result, spans)

    def test_particle_inside_another_protected_phrase_is_not_moved(self):
        text = "System Interconnect 的三個主要挑戰。"
        cut = text.index("的")
        spans = [(0, cut), (cut, len(text))]
        protection = ((0, len("System Interconnect")), (cut, len(text) - 1))
        self.assertEqual(_repair_term_particle_boundaries(
            text, spans, 36, protection), spans)

    def test_only_particle_cue_is_not_deleted(self):
        text = "System Interconnect 的"
        cut = text.index("的")
        spans = [(0, cut), (cut, len(text))]
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            result = _repair_term_particle_boundaries(
                text, spans, 36, ((0, len("System Interconnect")),))
        self.assertEqual(result, spans)

    def test_source_offsets_include_whitespace_without_rewriting_text(self):
        text = "  System Interconnect  的三個主要挑戰。"
        cut = text.index("的")
        term_start = text.index("System")
        term_end = term_start + len("System Interconnect")
        result = _repair_term_particle_boundaries(
            text, [(0, cut), (cut, len(text))], 36, ((term_start, term_end),))
        self.assertEqual(result, [(0, cut + 1), (cut + 1, len(text))])
        self.assertEqual("".join(text[a:b] for a, b in result), text)

    def test_word_boundary_alignment_remains_valid(self):
        text = "提出 System Interconnect 的三個主要挑戰。"
        segments = segment_notes_for_subtitles(text)
        self.assertFalse(any(c["text"].startswith("的") for c in segments))
        events = [{"text": c, "offset_seconds": i * 0.2, "duration_seconds": 0.15}
                  for i, c in enumerate(text) if c.isalnum()]
        aligned, warnings = align_segments_with_word_boundaries(text, segments, events)
        self.assertFalse(warnings)
        self.assertTrue(all(c["end_seconds"] > c["start_seconds"] for c in aligned))
        self.assertTrue(all(a["end_seconds"] <= b["start_seconds"]
                            for a, b in zip(aligned, aligned[1:])))


if __name__ == "__main__":
    unittest.main()
