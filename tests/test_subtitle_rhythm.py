"""Finite, playback-reviewed rhythm repairs without duration rules."""
import unittest
from src.subtitle_segmenter import (
    segment_notes_for_subtitles, _repair_reviewed_rhythm_boundaries,
    _display_width,
)
from src.subtitle_alignment import align_segments_with_word_boundaries


class ReviewedRhythmTests(unittest.TestCase):
    def test_four_reviewed_constructions_and_source_alignment(self):
        for text, expected in (
            ("以及硬體、應用需求和軟體生態如何影響選型。",
             ["以及硬體、應用需求和軟體生態", "如何影響選型"]),
            ("Android 與一般 Linux 系統雖然都以 Linux 核心為基礎。",
             ["Android 與一般 Linux 系統", "雖然都以 Linux 核心為基礎"]),
            ("把請求、回覆和畫面結果放在同一段時間核對。",
             ["把請求、回覆和畫面結果", "放在同一段時間核對"]),
            ("幾個可以執行的工作會靠分時輪流使用核心。",
             ["幾個可以執行的工作會靠分時", "輪流使用核心"]),
        ):
            with self.subTest(text=text):
                segments = segment_notes_for_subtitles(text)
                self.assertEqual([s["text"] for s in segments], expected)
                self.assertTrue(all(_display_width(s["text"]) <= 36 for s in segments))
                self.assertEqual("".join(text[s["source_start_offset"]:s["source_end_offset"]]
                                         for s in segments), text)
                events = [{"text": c, "offset_seconds": i * .2, "duration_seconds": .15}
                          for i, c in enumerate(text) if c.isalnum()]
                aligned, warnings = align_segments_with_word_boundaries(text, segments, events)
                self.assertFalse(warnings)
                self.assertTrue(all(s["end_seconds"] > s["start_seconds"] for s in aligned))
                self.assertTrue(all(a["end_seconds"] <= b["start_seconds"]
                                    for a, b in zip(aligned, aligned[1:])))

    def test_paragraph_and_sentence_boundaries_are_preserved(self):
        for delimiter in ("\n", "。", "；"):
            text = "Android 與一般 Linux" + delimiter + "系統雖然都以核心為基礎"
            cut = text.index(delimiter) + len(delimiter)
            spans = [(0, cut), (cut, len(text))]
            self.assertEqual(_repair_reviewed_rhythm_boundaries(text, spans, 36), spans)

    def test_width_conflict_warns_and_preserves_pair(self):
        text = "Android 與一般 Linux 系統雖然都以 Linux 核心為基礎"
        cut = text.index("系統")
        spans = [(0, cut), (cut, len(text))]
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            self.assertEqual(_repair_reviewed_rhythm_boundaries(text, spans, 24), spans)

    def test_crossing_protected_phrase_preserves_pair(self):
        text = "幾個可以執行的工作會靠分時輪流使用核心"
        cut = text.index("會靠")
        spans = [(0, cut), (cut, len(text))]
        protected = ((text.index("分時"), text.index("使用")),)
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            self.assertEqual(_repair_reviewed_rhythm_boundaries(
                text, spans, 36, protected), spans)

    def test_unreviewed_lists_and_predicates_are_not_generalized(self):
        for left, right in (
            ("以及硬體、", "應用需求和軟體生態決定選型"),
            ("把請求、", "回覆和畫面結果記錄下來"),
            ("把請求，", "回覆和畫面結果放在同一段時間核對"),
            ("把請求、", "回覆放在同一段時間核對"),
            ("RTOS", "系統雖然都以核心為基礎"),
            ("幾個等待中的工作", "會靠分時輪流使用核心"),
        ):
            text = left + right
            spans = [(0, len(left)), (len(left), len(text))]
            with self.subTest(text=text):
                self.assertEqual(_repair_reviewed_rhythm_boundaries(text, spans, 36), spans)

    def test_only_two_cues_are_touched_and_repair_is_idempotent(self):
        text = "前文。把請求、回覆和畫面結果放在同一段時間核對。後文"
        cut = text.index("回覆")
        end = text.index("後文")
        spans = [(0, 3), (3, cut), (cut, end), (end, len(text))]
        result = _repair_reviewed_rhythm_boundaries(text, spans, 36)
        self.assertEqual(result[0], spans[0])
        self.assertEqual(result[-1], spans[-1])
        self.assertEqual(result[1][1], text.index("放在"))
        self.assertEqual(_repair_reviewed_rhythm_boundaries(text, result, 36), result)


if __name__ == "__main__":
    unittest.main()
