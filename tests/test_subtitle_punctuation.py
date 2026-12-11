"""Regressions for dotted technical text and paired punctuation (issues 7/6)."""
import unittest

from src.subtitle_alignment import align_segments_with_word_boundaries
from src.subtitle_segmenter import _display_width, segment_notes_for_subtitles


class TechnicalPunctuationTests(unittest.TestCase):
    def test_real_course_names_remain_whole(self):
        for literal in (".NET", "i.MX", "env.txt", "board.dtb",
                        "image.itb", ".itb", "initramfs.cpio.gz"):
            for width in (12, 20, 36):
                if _display_width(literal) > width:
                    continue  # Oversized literals have a separate preservation test.
                with self.subTest(literal=literal, width=width):
                    text = "前面介紹平台設定與檔案，再檢查 " + literal + " 是否可以正常使用。"
                    segments = segment_notes_for_subtitles(text, width)
                    self.assertEqual(sum(literal in seg["text"] for seg in segments), 1)
                    start = text.index(literal)
                    self.assertTrue(any(seg["source_start_offset"] <= start
                                        and seg["source_end_offset"] >= start + len(literal)
                                        for seg in segments))
                    self.assertTrue(all(_display_width(seg["text"]) <= width for seg in segments))

    def test_repeated_dot_net_does_not_lose_second_leading_dot(self):
        text = "左表還列出 .NET。如果客戶的程式用到 .NET，就要確認目標設備上有它需要的執行環境。"
        result = "".join(s["text"] for s in segment_notes_for_subtitles(text))
        self.assertEqual(result.count(".NET"), 2)

    def test_ordinary_english_sentence_periods_are_still_breaks(self):
        segments = segment_notes_for_subtitles("Alpha. Beta. Gamma.", 8)
        self.assertEqual([seg["text"] for seg in segments], ["Alpha", "Beta", "Gamma"])

    def test_numeric_literals_and_technical_symbols_are_not_corrupted(self):
        text = "設定 3.3V、1,000 元、C++、I/O 與 0x4000_1000。"
        joined = "".join(seg["text"] for seg in segment_notes_for_subtitles(text, 20))
        for literal in ("3.3V", "1,000", "C++", "I/O", "0x4000_1000"):
            self.assertIn(literal, joined)

    def test_oversize_literal_fallback_keeps_all_dots_and_width(self):
        literal = "very.long.identifier"
        segments = segment_notes_for_subtitles(literal, 4)
        self.assertEqual("".join(seg["text"] for seg in segments), literal)
        self.assertTrue(all(_display_width(seg["text"]) <= 4 for seg in segments))

    def test_word_boundary_alignment_keeps_original_offsets(self):
        text = "前文使用 .NET，接著呼叫函式。"
        segments = segment_notes_for_subtitles(text, 12)
        events = [{"text": word, "offset_seconds": float(i), "duration_seconds": 0.5}
                  for i, word in enumerate(("前文使用", ".NET", "接著呼叫函式"))]
        aligned, warnings = align_segments_with_word_boundaries(text, segments, events)
        self.assertFalse(warnings)
        self.assertEqual("".join(c["text"] for c in aligned).count(".NET"), 1)
        self.assertTrue(all(c["end_seconds"] >= c["start_seconds"] for c in aligned))


class PairedPunctuationTests(unittest.TestCase):
    def assert_attached(self, text, width=36):
        segments = segment_notes_for_subtitles(text, width)
        for seg in segments:
            shown = seg["text"]
            self.assertFalse(shown.startswith(tuple("」』）】》〉”’)]}")), shown)
            self.assertFalse(shown.endswith(tuple("「『（【《〈“‘([{")), shown)
            self.assertTrue(any(ch.isalnum() for ch in shown), shown)
            self.assertLessEqual(_display_width(shown), width)
            self.assertLess(seg["source_start_offset"], seg["source_end_offset"])
        self.assertEqual("".join(ch for ch in text if ch.isalnum()),
                         "".join(ch for seg in segments for ch in seg["text"] if ch.isalnum()))
        for mark in "「」『』（）【】《》〈〉“”‘’()[]{}":
            self.assertEqual(sum(seg["text"].count(mark) for seg in segments), text.count(mark))
        return segments

    def test_question_mark_does_not_orphan_closing_quote(self):
        self.assert_attached("先看左邊第一個區塊「為什麼需要 Cache？」。CPU 的運算速度非常快。")

    def test_week5_closing_quotes_remain_with_their_content(self):
        for text in (
            "下一頁，我們就來看 Linux 怎麼用「程序」來管理這些正在執行的程式。",
            "比只寫「畫面沒有設備」更容易讓工程團隊重現。",
            "比只記下「畫面卡了一下」更能描述當時發生了什麼。",
        ):
            self.assert_attached(text)

    def test_opening_quote_does_not_stay_on_previous_subtitle(self):
        self.assert_attached("簡單來說，Data Source 關心「需要的內容從哪裡取得」。", 20)

    def test_nested_and_ascii_brackets(self):
        for text in (
            "我們需要理解「系統（包含核心與應用程式）」如何一起完成工作。",
            "這裡使用函式 (process input data) 來處理輸入內容。",
            "這裡說明【系統資源】以及《設計文件》中的配置方法。",
        ):
            self.assert_attached(text, 20)

    def test_repairs_do_not_cross_paragraphs(self):
        text = "第一段。\n第二段「內容」不同。"
        segments = self.assert_attached(text, 14)
        for seg in segments:
            raw = text[seg["source_start_offset"]:seg["source_end_offset"]]
            self.assertNotIn("\n", raw)

    def test_source_spans_stay_ordered_and_keep_literal_punctuation(self):
        text = "先確認 .NET 的設定，再看「board.dtb 是否存在？」以及其他檔案。"
        segments = self.assert_attached(text, 20)
        previous = 0
        for seg in segments:
            start, end = seg["source_start_offset"], seg["source_end_offset"]
            self.assertGreaterEqual(start, previous)
            self.assertLessEqual(end, len(text))
            previous = end
        joined = "".join(seg["text"] for seg in segments)
        self.assertIn(".NET", joined)
        self.assertIn("board.dtb", joined)


if __name__ == "__main__":
    unittest.main()
