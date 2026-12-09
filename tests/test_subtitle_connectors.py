"""Local connector/ordinal repair (issue 4), independent of TTS timing."""
import tempfile
import unittest
from pathlib import Path

from src.subtitle_alignment import align_segments_with_word_boundaries
from src.subtitle_segmenter import (
    _display_width, _is_standalone_lead_in, _repair_short_lead_ins,
    _lead_in_pair_is_acceptable,
    segment_notes_for_subtitles,
)


class ShortLeadInTests(unittest.TestCase):
    def assert_valid(self, text, segments, width):
        self.assertEqual(
            "".join(c for c in text if c.isalnum()),
            "".join(c for s in segments for c in s["text"] if c.isalnum()),
        )
        previous = 0
        for s in segments:
            a, b = s["source_start_offset"], s["source_end_offset"]
            self.assertGreaterEqual(a, previous)
            self.assertLess(a, b)
            self.assertNotIn("\n", text[a:b])
            self.assertLessEqual(_display_width(s["text"]), width)
            self.assertFalse(s["text"].startswith(tuple("」』）】》〉”’)]}")))
            self.assertFalse(s["text"].endswith(tuple("「『（【《〈“‘([{")))
            previous = b

    def test_direct_merge_when_next_cue_fits(self):
        text = "因此，系統啟動。"
        self.assertEqual(_repair_short_lead_ins(text, [(0, 3), (3, len(text))], 36),
                         [(0, len(text))])

    def test_reflow_known_cache_example(self):
        text = "因此，Cache 的核心價值不是取代 Memory，而是改善資料存取效率。"
        segments = segment_notes_for_subtitles(text)
        self.assertTrue(segments[0]["text"].startswith("因此，Cache"))
        self.assertFalse(any(s["text"] == "因此" for s in segments))
        self.assert_valid(text, segments, 36)

    def test_chinese_ordinals_attach_to_their_item(self):
        for ordinal in ("第一", "第二", "第十二", "第12"):
            text = ordinal + "，不同 IP 之間如何交換資料並協同工作？"
            result = segment_notes_for_subtitles(text)
            self.assertTrue(result[0]["text"].startswith(ordinal + "，"))
            self.assertNotEqual(result[0]["text"], ordinal)
            self.assert_valid(text, result, 36)

    def test_english_lead_ins_and_ordinals_preserve_case(self):
        for lead in ("For example", "Therefore", "However", "First", "Second"):
            text = lead + ", the controller loads the operating system image."
            result = segment_notes_for_subtitles(text, 24)
            self.assertTrue(result[0]["text"].startswith(lead + ","))
            self.assertFalse(any(s["text"] == lead for s in result))
            self.assert_valid(text, result, 24)

    def test_whitespace_and_colon(self):
        text = "  For  example:  data flows."
        cut = text.index(":") + 1
        repaired = _repair_short_lead_ins(text, [(0, cut), (cut, len(text))], 36)
        self.assertEqual(repaired, [(0, len(text))])

    def test_does_not_cross_paragraph_or_remove_last_lead_in(self):
        text = "也就是：\n從 Application 走向 Requirement，再從需求走向功能。"
        result = segment_notes_for_subtitles(text)
        self.assertEqual(result[0]["text"], "也就是")
        self.assert_valid(text, result, 36)
        self.assertEqual(_repair_short_lead_ins(text, [(0, 4), (5, len(text))], 100),
                         [(0, 4), (5, len(text))])

    def test_sentence_ending_is_not_a_clause_lead_in(self):
        for text in ("因此。", "因此？", "First!", "第一。"):
            self.assertFalse(_is_standalone_lead_in(text, 0, len(text)))

    def test_generic_short_word_is_unchanged(self):
        text = "Memory，控制器需要先完成初始化工作。"
        cut = text.index("，") + 1
        spans = [(0, cut), (cut, len(text))]
        self.assertEqual(_repair_short_lead_ins(text, spans, 36), spans)

    def test_no_suffix_or_quoted_label_matching(self):
        for text, start, end in (("不因此，", 1, 4), ("The First,", 4, 10),
                                 ("「因此」，", 0, 5), ("FirstClass,", 0, 11)):
            self.assertFalse(_is_standalone_lead_in(text, start, end))

    def test_protected_phrase_and_technical_literal_survive_reflow(self):
        text = "例如，System Interconnect 與 board.dtb 的內容都需要檢查。"
        result = segment_notes_for_subtitles(text)
        for term in ("System Interconnect", "board.dtb"):
            self.assertTrue(any(term in s["text"] for s in result))
        self.assertFalse(any(s["text"] == "例如" for s in result))
        self.assert_valid(text, result, 36)

    def test_impossible_protected_next_cue_warns_and_preserves_spans(self):
        text = "因此，System Interconnect"
        spans = [(0, 3), (3, len(text))]
        with self.assertLogs("src.subtitle_segmenter", level="WARNING") as logs:
            result = _repair_short_lead_ins(text, spans, 19, ((3, len(text)),))
        self.assertEqual(result, spans)
        self.assertIn("original spans were preserved", logs.output[-1])

    def test_repair_does_not_change_third_cue(self):
        text = "因此，系統啟動。第三段保留。"
        a = text.index("。") + 1
        spans = [(0, 3), (3, a), (a, len(text))]
        result = _repair_short_lead_ins(text, spans, 36)
        self.assertEqual(result[-1], spans[-1])
        self.assertEqual(result[:-1], [(0, a)])

    def test_small_width_keeps_terms_without_forcing_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "terms.txt"
            path.write_text("控制器\n", encoding="utf-8")
            text = "例如，控制器"
            with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
                result = segment_notes_for_subtitles(text, 6, protected_terms_path=path)
            self.assertEqual([s["text"] for s in result], ["例如", "控制器"])
            self.assert_valid(text, result, 6)

    def test_nested_punctuation_is_preserved(self):
        text = "因此，SoC 的設計重點不只是「有哪些功能」，還包括「如何整合」。"
        result = segment_notes_for_subtitles(text)
        self.assert_valid(text, result, 36)
        for mark in "「」":
            self.assertEqual(sum(s["text"].count(mark) for s in result), text.count(mark))

    def test_word_boundary_alignment_after_reflow(self):
        text = "接著，作業系統可以建立自己的記憶體管理環境，並開始載入應用程式。"
        segments = segment_notes_for_subtitles(text)
        # Fine-grained events isolate offset/timing compatibility from TTS.
        events = [{"text": c, "offset_seconds": i * 0.2, "duration_seconds": 0.15}
                  for i, c in enumerate(text) if c.isalnum()]
        aligned, warnings = align_segments_with_word_boundaries(text, segments, events)
        self.assertFalse(warnings)
        self.assertEqual(len(aligned), len(segments))
        self.assertTrue(all(s["end_seconds"] > s["start_seconds"] for s in aligned))
        self.assertTrue(all(a["end_seconds"] <= b["start_seconds"]
                            for a, b in zip(aligned, aligned[1:])))
        self.assert_valid(text, segments, 36)

    def test_confirmed_transition_expressions_attach_forward(self):
        for lead in ("也就是說", "接下來", "總結來說", "比方說", "相反地",
                     "請注意", "簡單來說", "這時候", "這一頁", "下一頁",
                     "對 FAE 而言", "對 FAE 來說"):
            text = lead + "，系統需要先完成所有硬體與軟體的初始化工作。"
            result = segment_notes_for_subtitles(text)
            self.assertFalse(any(s["text"] == lead for s in result), lead)
            self.assert_valid(text, result, 36)

    def test_fae_whitespace_variants_and_case(self):
        for lead in ("對FAE而言", "對FAE 而言", "對 FAE而言", "對 fae 來說"):
            text = lead + "，系統需要先完成所有硬體與軟體的初始化工作。"
            result = segment_notes_for_subtitles(text)
            self.assertGreater(len(result[0]["text"]), len(lead))
            self.assert_valid(text, result, 36)
        self.assertFalse(_is_standalone_lead_in("對 MPU 而言，", 0, len("對 MPU 而言，")))

    def test_six_previous_particle_regressions(self):
        for text in (
            "換句話說，MPU 所支援的不只是「一段程式」。",
            "第二，這個產品最重要的資料處理工作是什麼？",
            "因此，Single-Core 的重點不是「不能多工」。",
            "因此，記憶體系統服務的對象並不只有 CPU。",
            "因此，Data Source 的範圍不只包括啟動程式。",
            "換句話說，Storage 的選擇不是單純比較規格。",
        ):
            result = segment_notes_for_subtitles(text)
            self.assertFalse(any(s["text"].startswith("的") for s in result), result)
            self.assert_valid(text, result, 36)

    def test_particle_guard_does_not_reject_the_word_dique(self):
        text = "因此，先設定，的確可以啟動。"
        cut = text.index("的")
        self.assertTrue(_lead_in_pair_is_acceptable(text, 0, cut, len(text), 36, ()))

    def test_protected_term_is_not_left_as_the_only_reflowed_content(self):
        text = "因此，中間欄位提出 System Interconnect。"
        result = segment_notes_for_subtitles(text)
        self.assertTrue(any("提出 System Interconnect" in s["text"] for s in result))
        self.assertFalse(any(s["text"] == "System Interconnect" for s in result))
        self.assert_valid(text, result, 36)

    def test_no_feasible_particle_cut_preserves_original_pair(self):
        text = "因此，甲的乙"
        spans = [(0, 3), (3, len(text))]
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            self.assertEqual(_repair_short_lead_ins(text, spans, 8), spans)

    def test_protection_list_repairs_observed_words_and_collocations(self):
        for text in (
            "了解 Chiplet 是把複雜系統功能拆分到不同 Die。",
            "而是要面對更加複雜的軟體與資料處理需求。",
            "例如，如果客戶需要執行複雜的作業系統與應用程式。",
            "這個流程顯示 Boot ROM 的責任有明確範圍。",
            "換句話說，前面的 Boot ROM 與 Bootloader。",
        ):
            result = segment_notes_for_subtitles(text)
            for term in ("複雜", "Boot ROM"):
                if term in text:
                    self.assertTrue(any(term in s["text"] for s in result), result)
            self.assertFalse(any(s["text"].startswith("的") for s in result), result)
            self.assert_valid(text, result, 36)

    def test_does_not_repair_unrelated_existing_particle_cut(self):
        text = "系統功能的實際差異"
        cut = text.index("的")
        spans = [(0, cut), (cut, len(text))]
        self.assertEqual(_repair_short_lead_ins(text, spans, 36), spans)

    def test_stranded_coordination_preserves_pair_without_touching_third_cue(self):
        text = "總結來說，Bootloader 是 Early Boot 與 Kernel 啟動之間的關鍵角色。"
        a = text.index("，") + 1
        b = text.index("與") + 1
        spans = [(0, a), (a, b), (b, len(text))]
        with self.assertLogs("src.subtitle_segmenter", level="WARNING"):
            result = _repair_short_lead_ins(text, spans, 36)
        self.assertEqual(result, spans)

    def test_week5_review_word_regressions(self):
        cases = (
            ("例如，手上是否有對應板卡版本的系統映像。", "對應"),
            ("下一頁，我們就沿著剛才記錄執行緒被切走的時間點繼續分析。", "剛才"),
            ("比方說，影像程序剛啟動時還不知道畫格的尺寸。", "啟動"),
            ("晶片規格上有圖形處理器或神經網路處理器，是硬體條件。", "圖形處理器"),
        )
        for text, term in cases:
            with self.subTest(term=term):
                result = segment_notes_for_subtitles(text)
                self.assertTrue(any(term in c["text"] for c in result), result)
                start = text.index(term)
                self.assertFalse(any(start < c["source_end_offset"] < start + len(term)
                                     for c in result))
                self.assert_valid(text, result, 36)


if __name__ == "__main__":
    unittest.main()
