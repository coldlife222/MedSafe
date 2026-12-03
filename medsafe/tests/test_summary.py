# -*- coding: utf-8 -*-
"""单元测试：患者用药总结表的「合并同类项」逻辑。

覆盖：
  - 多个药品命中同一类注意事项时只输出一条，药品取并集；
  - 给药时机（空腹/随餐）按类别归并；
  - 无规则命中的审查发现按建议文本兜底合并；
  - 药名未识别的系统提示不进总结表；
  - 结果按严重度降序排列，且可直接序列化为 JSON。
"""

from __future__ import annotations

import json
import unittest

from core.data_loader import KnowledgeBase
from core.models import (Finding, Patient, PregnancyStatus, PrescriptionItem,
                         ReviewResult, Severity)
from core.summary import build_summary


def _kb(*drugs) -> KnowledgeBase:
    return KnowledgeBase(list(drugs), [])


def _item(drug_id: str, name: str) -> PrescriptionItem:
    return PrescriptionItem(raw_name=name, drug_id=drug_id, matched_name=name)


METRONIDAZOLE = {
    "id": "metronidazole",
    "name": "甲硝唑",
    "aliases": [],
    "contraindications": "对硝基咪唑类过敏者禁用。",
    "precautions": "用药期间及停药后 3 日内禁酒（双硫仑样反应）。",
    "notes": "",
    "adverse_reactions": "恶心、金属味。",
    "food_relation": "after_food",
}

CEFIXIME = {
    "id": "cefixime",
    "name": "头孢克肟",
    "aliases": [],
    "contraindications": "",
    "precautions": "用药期间忌酒。",
    "notes": "",
    "adverse_reactions": "腹泻、皮疹。",
    "food_relation": "any",
}

PREG_DRUG = {
    "id": "preg_test",
    "name": "孕妇测试药",
    "aliases": [],
    "contraindications": "妊娠期禁用，可致胎儿损害。",
    "precautions": "",
    "notes": "",
    "adverse_reactions": "",
    "food_relation": "any",
}


IBUPROFEN = {    "id": "ibuprofen",
    "name": "布洛芬",
    "aliases": [],
    "contraindications": "",
    "precautions": "",
    "notes": "",
    "adverse_reactions": "胃肠刺激、溃疡出血。",
    "food_relation": "empty",
}


class TestMergeSameKind(unittest.TestCase):
    def test_two_drugs_alcohol_merged_into_one(self):
        kb = _kb(METRONIDAZOLE, CEFIXIME)
        items = [_item("metronidazole", "甲硝唑"), _item("cefixime", "头孢克肟")]
        notes = build_summary(Patient(), items, kb, ReviewResult())

        alcohol = [n for n in notes if n.key == "alcohol"]
        self.assertEqual(len(alcohol), 1, "禁酒提示应合并为一条")
        self.assertEqual(sorted(alcohol[0].drugs), sorted(["甲硝唑", "头孢克肟"]))
        self.assertGreaterEqual(alcohol[0].count, 2)

    def test_food_relation_grouped_by_kind(self):
        kb = _kb(METRONIDAZOLE, IBUPROFEN)
        items = [_item("metronidazole", "甲硝唑"), _item("ibuprofen", "布洛芬")]
        notes = build_summary(Patient(), items, kb, ReviewResult())
        keys = {n.key: n for n in notes}
        self.assertIn("with_food", keys)
        self.assertIn("empty", keys)
        self.assertEqual(keys["empty"].drugs, ["布洛芬"])

    def test_alcohol_merge_keeps_origin_details(self):
        """合并后的条目要保留原始出处，供界面展开查看。"""
        kb = _kb(METRONIDAZOLE, CEFIXIME)
        items = [_item("metronidazole", "甲硝唑"), _item("cefixime", "头孢克肟")]
        notes = build_summary(Patient(), items, kb, ReviewResult())
        alcohol = [n for n in notes if n.key == "alcohol"][0]

        self.assertTrue(alcohol.items, "必须记录合并来源明细")
        self.assertEqual(alcohol.count, len(alcohol.items))
        for part in alcohol.items:
            self.assertIn("drugs", part)
            self.assertIn("source", part)
            self.assertTrue(part["text"])
        sources = {p["source"] for p in alcohol.items}
        self.assertIn("说明书·注意", sources)
        text_blob = " ".join(p["text"] for p in alcohol.items)
        self.assertIn("酒", text_blob)
        # 明细里应能看出这两个药各自贡献了提示
        drug_pool = {d for p in alcohol.items for d in p["drugs"]}
        self.assertEqual(drug_pool, {"甲硝唑", "头孢克肟"})

    def test_no_duplicate_text_rows(self):
        kb = _kb(METRONIDAZOLE, CEFIXIME)
        items = [_item("metronidazole", "甲硝唑"), _item("cefixime", "头孢克肟")]
        notes = build_summary(Patient(), items, kb, ReviewResult())
        texts = [n.text for n in notes]
        self.assertEqual(len(texts), len(set(texts)), "总结表不应出现完全重复的提示")


class TestFindingsMerge(unittest.TestCase):
    def test_same_recommendation_collapsed(self):
        """两条「减量」类建议归并到同一条剂量提示里。"""
        result = ReviewResult()
        result.add(Finding(Severity.MODERATE, "剂量", "A 超量", "单次超限",
                           "减量至说明书推荐剂量", ["甲硝唑"]))
        result.add(Finding(Severity.MODERATE, "剂量", "B 超量", "日剂量超限",
                           "减量至说明书推荐剂量", ["布洛芬"]))
        notes = build_summary(Patient(), [], _kb(), result)
        matched = [n for n in notes if n.key == "dose"]
        self.assertEqual(len(matched), 1)
        self.assertEqual(sorted(matched[0].drugs), sorted(["甲硝唑", "布洛芬"]))
        self.assertGreaterEqual(matched[0].count, 2)

    def test_unknown_drug_notice_excluded(self):
        result = ReviewResult()
        result.add(Finding(Severity.INFO, "禁忌·过敏·妊娠", "药品「阿巴阿巴」未在知识库识别",
                           "未能匹配", "请核对药名", ["阿巴阿巴"]))
        notes = build_summary(Patient(), [], _kb(), result)
        self.assertEqual(notes, [])

    def test_pregnancy_note_skipped_for_non_pregnant(self):
        """非妊娠患者不应收到妊娠类提示（说明书几乎每种药都有这一段）。"""
        kb = _kb(PREG_DRUG)
        items = [_item("preg_test", "孕妇测试药")]
        notes = build_summary(Patient(pregnancy=PregnancyStatus.NONE), items, kb, ReviewResult())
        self.assertNotIn("pregnancy", [n.key for n in notes])

    def test_pregnancy_note_kept_for_pregnant(self):
        kb = _kb(PREG_DRUG)
        items = [_item("preg_test", "孕妇测试药")]
        notes = build_summary(Patient(pregnancy=PregnancyStatus.PREGNANT), items, kb, ReviewResult())
        self.assertIn("pregnancy", [n.key for n in notes])

    def test_severity_sorted_desc(self):
        result = ReviewResult()
        result.add(Finding(Severity.MILD, "给药时机", "时机", "说明", "错开 1 小时", ["A"]))
        result.add(Finding(Severity.CONTRA, "禁忌·过敏·妊娠", "过敏", "说明",
                           "立即停药并更换非同类药物", ["B"]))
        notes = build_summary(Patient(), [], _kb(), result)
        self.assertEqual(notes[0].severity, Severity.CONTRA)


class TestSerialization(unittest.TestCase):
    def test_to_dict_json_safe(self):
        kb = _kb(METRONIDAZOLE, CEFIXIME)
        items = [_item("metronidazole", "甲硝唑"), _item("cefixime", "头孢克肟")]
        notes = build_summary(Patient(), items, kb, ReviewResult())
        payload = [n.to_dict() for n in notes]
        text = json.dumps(payload, ensure_ascii=False)
        self.assertIn("alcohol", text)
        alcohol = [row for row in payload if row["key"] == "alcohol"][0]
        self.assertEqual(alcohol["severity"], Severity.SEVERE.value)

    def test_empty_prescription_returns_empty(self):
        notes = build_summary(Patient(), [], _kb(), ReviewResult())
        self.assertEqual(notes, [])


if __name__ == "__main__":
    unittest.main()
