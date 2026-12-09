"""Editable phrase-list behavior and subtitle offset/alignment regressions."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from src.subtitle_alignment import align_segments_with_word_boundaries
from src.subtitle_segmenter import _display_width, segment_notes_for_subtitles
from src.subtitle_terms import load_protected_terms, protected_term_spans


class ProtectedTermsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "terms.txt"

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")
        return self.path

    def segment(self, text, width=36):
        return segment_notes_for_subtitles(text, width, protected_terms_path=self.path)

    def test_bom_comments_blanks_trim_and_duplicates(self):
        self.write("\ufeff # comment\n\n 記憶體 \nSystem Interconnect\n記憶體\n")
        self.assertEqual(set(load_protected_terms(self.path)), {"記憶體", "System Interconnect"})

    def test_reordering_is_deterministic_and_longest_wins(self):
        text = "應用程式與 System Interconnect"
        self.write("System\nInterconnect\nSystem Interconnect\n應用\n應用程式\n")
        first = protected_term_spans(text, load_protected_terms(self.path), 36)
        self.write("應用程式\n應用\nSystem Interconnect\nInterconnect\nSystem\n")
        self.assertEqual(first, protected_term_spans(text, load_protected_terms(self.path), 36))
        self.assertEqual([text[a:b] for a, b in first], ["應用程式", "System Interconnect"])

    def test_partial_overlaps_choose_longer_phrase_without_union(self):
        self.write("\u4f5c\u696d\u7cfb\u7d71\n\u7cfb\u7d71\u67b6\u69cb\u8a2d\u8a08\n")
        text = "\u4f5c\u696d\u7cfb\u7d71\u67b6\u69cb\u8a2d\u8a08"
        spans = protected_term_spans(text, load_protected_terms(self.path), 36)
        self.assertEqual([text[a:b] for a, b in spans], ["\u7cfb\u7d71\u67b6\u69cb\u8a2d\u8a08"])

    def test_latin_boundaries_case_and_adjacent_chinese(self):
        self.write("Data Source\n")
        text = "XData Source; Data Sources; Data SourceX; Data Source; 中文Data Source中文; data source"
        spans = protected_term_spans(text, load_protected_terms(self.path), 36)
        self.assertEqual(len(spans), 2)
        self.assertTrue(all(text[a:b] == "Data Source" for a, b in spans))

    def test_terms_are_literal_not_regular_expressions(self):
        self.write("C++\nboard.dtb\n")
        text = "C++ board.dtb boardXdtb"
        spans = protected_term_spans(text, load_protected_terms(self.path), 36)
        self.assertEqual([text[a:b] for a, b in spans], ["C++", "board.dtb"])

    def test_missing_and_invalid_utf8_fail_clearly(self):
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            load_protected_terms(self.path)
        self.path.write_bytes(b"\xff\xff")
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            load_protected_terms(self.path)

    def test_saved_edits_are_observed_without_restarting(self):
        text = "這些資料會交給 System Interconnect 協同處理並回傳結果。"
        self.write("System\n")
        first = protected_term_spans(text, load_protected_terms(self.path), 36)
        self.write("System Interconnect\n")
        second = protected_term_spans(text, load_protected_terms(self.path), 36)
        self.assertNotEqual(first, second)
        result = self.segment(text, 20)
        self.assertTrue(any("System Interconnect" in seg["text"] for seg in result))

    def test_empty_file_disables_custom_protection(self):
        self.write("")
        self.assertEqual(load_protected_terms(self.path), ())
        text = "這些資料會交給 System Interconnect 協同處理並回傳結果。"
        self.assertTrue(self.segment(text))

    def test_chinese_real_course_regressions_and_original_offsets(self):
        self.write("處理器\n記憶體\n作業系統\n著重\n應用程式\n更進一步\n")
        cases = [
            ("晶片規格上有圖形處理器或神經網路處理器，是硬體條件。", "處理器"),
            ("如果工作只需要在記憶體裡整理已經讀到的資料。", "記憶體"),
            ("現在我們已經看到作業系統在產品運作時做哪些事。", "作業系統"),
            ("Read Training 則著重讀取資料時的取樣條件。", "著重"),
            ("問題又可能是在應用程式本身或特定硬體功能。", "應用程式"),
        ]
        for text, term in cases:
            with self.subTest(term=term):
                segments = self.segment(text, 20)
                self.assertTrue(any(term in seg["text"] for seg in segments))
                for a, b in protected_term_spans(text, load_protected_terms(self.path), 20):
                    self.assertFalse(any(a < seg["source_end_offset"] < b for seg in segments))
                self.assertTrue(all(_display_width(seg["text"]) <= 20 for seg in segments))
                self.assertEqual("".join(c for c in text if c.isalnum()),
                                 "".join(c for seg in segments for c in seg["text"] if c.isalnum()))

    def test_english_phrase_and_quote_repairs_share_protection(self):
        self.write("System Interconnect\n")
        text = "我們先理解「System Interconnect」如何讓不同模組交換資料，再看其他功能。"
        segments = self.segment(text, 24)
        self.assertTrue(any("System Interconnect" in seg["text"] for seg in segments))
        self.assertFalse(any(seg["text"].startswith("」") or seg["text"].endswith("「")
                             for seg in segments))
        self.assertTrue(all(_display_width(seg["text"]) <= 24 for seg in segments))

    def test_char_fallback_does_not_divide_feasible_term(self):
        self.write("甲乙丙丁\n")
        text = "（甲乙丙丁）"
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            segments = self.segment(text, 8)
        self.assertTrue(any("甲乙丙丁" in seg["text"] for seg in segments))
        self.assertTrue(all(_display_width(seg["text"]) <= 8 for seg in segments))
        self.assertEqual("".join(seg["text"] for seg in segments), text)

    def test_oversized_matched_term_warns_and_preserves_content(self):
        self.write("System Interconnect\n")
        with self.assertLogs("src.subtitle_terms", level="WARNING") as messages:
            segments = self.segment("System Interconnect", 10)
        self.assertIn("above limit", messages.output[0])
        self.assertTrue(all(_display_width(seg["text"]) <= 10 for seg in segments))
        self.assertEqual("".join(seg["text"] for seg in segments).replace(" ", ""),
                         "SystemInterconnect")

    def test_unused_oversized_term_does_not_warn(self):
        self.write("AnUnusedVeryLongProtectedTerm\n")
        with patch("src.subtitle_terms._LOGGER.warning") as warning:
            self.segment("正常內容。", 10)
            warning.assert_not_called()

    def test_no_cross_paragraph_matches(self):
        self.write("System Interconnect\n")
        text = "System\nInterconnect"
        self.assertEqual(protected_term_spans(text, load_protected_terms(self.path), 36), ())
        segments = self.segment(text)
        for seg in segments:
            self.assertNotIn("\n", text[seg["source_start_offset"]:seg["source_end_offset"]])

    def test_protected_terminal_punctuation_is_not_stripped(self):
        self.write("e.g.\n")
        segments = self.segment("參考 e.g.", 12)
        self.assertIn("e.g.", "".join(seg["text"] for seg in segments))

    def test_word_boundaries_use_unchanged_source(self):
        self.write("System Interconnect\n")
        text = "先看 System Interconnect 如何運作。"
        segments = self.segment(text, 24)
        words = ["先看", "System", "Interconnect", "如何運作"]
        events = [{"text": word, "offset_seconds": float(i), "duration_seconds": 0.7}
                  for i, word in enumerate(words)]
        aligned, warnings = align_segments_with_word_boundaries(text, segments, events)
        self.assertFalse(warnings)
        self.assertTrue(any("System Interconnect" in seg["text"] for seg in aligned))
        self.assertTrue(all(seg["end_seconds"] > seg["start_seconds"] for seg in aligned))


if __name__ == "__main__":
    unittest.main()
