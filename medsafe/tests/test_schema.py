# -*- coding: utf-8 -*-
"""单元测试：core/schema.py 校验与规范化。

重点覆盖两个会导致「静默数据污染」的陷阱：
- 列表字段若接受字符串，会被逐字符迭代，把药名索引污染成单字 token；
- 布尔字段若接受字符串，``bool("false") is True`` 会造成语义反转。
"""

from __future__ import annotations

import unittest

from core.schema import (MECHANISM_CLASSES, coerce_bool, interaction_id,
                         mechanism_class_label, normalize_drug,
                         normalize_interaction, normalize_paging, normalize_type)


class TestDrugValidation(unittest.TestCase):
    def test_required_fields(self):
        _, errs, _ = normalize_drug({"name": "无id药"})
        self.assertTrue(any(e["code"] == "required" and e["field"] == "id" for e in errs))
        _, errs, _ = normalize_drug({"id": "someid"})
        self.assertTrue(any(e["code"] == "required" and e["field"] == "name" for e in errs))

    def test_id_pattern(self):
        for bad in ("BadID", "带中文", "a" * 65, "有空格", "_leading", "-leading"):
            _, errs, _ = normalize_drug({"id": bad, "name": "x"})
            self.assertTrue(any(e["field"] == "id" for e in errs), bad)
        for good in ("ok_id-1", "1abc", "a"):
            rec, errs, _ = normalize_drug({"id": good, "name": "x"})
            self.assertFalse(errs, good)
            self.assertEqual(rec["id"], good)

    def test_aliases_rejects_string_not_iterates_chars(self):
        """传字符串必须被拒绝，而不是被逐字符写入索引。"""
        rec, errs, _ = normalize_drug(
            {"id": "t1", "name": "测试药", "aliases": "阿司匹林"})
        self.assertTrue(any(e["field"] == "aliases" for e in errs))
        self.assertNotIn("aliases", rec)

    def test_list_fields_reject_non_list(self):
        for field in ("aliases", "brand_names", "contraindicated_conditions"):
            _, errs, _ = normalize_drug({"id": "t2", "name": "x", field: "字符串"})
            self.assertTrue(any(e["field"] == field for e in errs), field)

    def test_list_items_must_be_nonempty_strings(self):
        _, errs, _ = normalize_drug({"id": "t3", "name": "x", "aliases": [123]})
        self.assertTrue(any("aliases[0]" == e["field"] for e in errs))
        _, errs, _ = normalize_drug({"id": "t4", "name": "x", "aliases": ["  "]})
        self.assertTrue(any("empty" == e["code"] for e in errs))

    def test_bool_rejects_string_prevents_inversion(self):
        """renal_adjust="false" 必须报错，否则会被存成 1 造成语义反转。"""
        rec, errs, _ = normalize_drug({"id": "t5", "name": "x", "renal_adjust": "false"})
        self.assertTrue(any(e["field"] == "renal_adjust" for e in errs))
        self.assertNotIn("renal_adjust", rec)

    def test_bool_accepts_real_bools_and_ints(self):
        self.assertIs(normalize_drug({"id": "a1", "name": "x", "renal_adjust": False})[0]
                      ["renal_adjust"], False)
        self.assertIs(normalize_drug({"id": "a2", "name": "x", "renal_adjust": True})[0]
                      ["renal_adjust"], True)
        self.assertIs(normalize_drug({"id": "a3", "name": "x", "hepatic_adjust": 1})[0]
                      ["hepatic_adjust"], True)
        self.assertIs(normalize_drug({"id": "a4", "name": "x", "hepatic_adjust": 0})[0]
                      ["hepatic_adjust"], False)

    def test_coerce_bool_helper(self):
        errs = []
        self.assertIsNone(coerce_bool(2, "f", errs))
        self.assertEqual(len(errs), 1)
        errs2 = []
        self.assertIsNone(coerce_bool("false", "f", errs2))
        self.assertEqual(len(errs2), 1)

    def test_unknown_field_rejected(self):
        _, errs, _ = normalize_drug({"id": "t6", "name": "x", "brand_name": ["typo"]})
        self.assertTrue(any(e["code"] == "unknown" for e in errs))

    def test_internal_field_rejected(self):
        _, errs, _ = normalize_drug({"id": "t7", "name": "x", "content_hash": "abc"})
        self.assertTrue(any(e["code"] == "readonly" for e in errs))

    def test_numbers(self):
        _, errs, _ = normalize_drug({"id": "t8", "name": "x", "max_daily_mg": -1})
        self.assertTrue(any(e["code"] == "range" for e in errs))
        _, errs, _ = normalize_drug({"id": "t9", "name": "x", "max_daily_mg": "100"})
        self.assertTrue(any(e["code"] == "type" for e in errs))
        rec, errs, _ = normalize_drug({"id": "t10", "name": "x", "max_daily_mg": 100})
        self.assertFalse(errs)
        self.assertEqual(rec["max_daily_mg"], 100)

    def test_null_optional_fields_allowed(self):
        """既有数据中 allergy_class 常为 null，必须按「未提供」容忍。"""
        rec, errs, _ = normalize_drug(
            {"id": "t11", "name": "x", "allergy_class": None, "max_daily_mg": None,
             "aliases": None})
        self.assertFalse(errs)
        self.assertNotIn("allergy_class", rec)
        self.assertNotIn("aliases", rec)

    def test_date_format(self):
        _, errs, _ = normalize_drug({"id": "t12", "name": "x", "updated": "2026-13-99"})
        self.assertTrue(any(e["field"] == "updated" for e in errs))
        rec, errs, _ = normalize_drug({"id": "t13", "name": "x", "updated": "2026-09-19"})
        self.assertFalse(errs)
        self.assertEqual(rec["updated"], "2026-09-19")

    def test_semantic_warnings_do_not_block(self):
        rec, errs, warns = normalize_drug(
            {"id": "t14", "name": "x", "max_single_mg": 500, "max_daily_mg": 100})
        self.assertFalse(errs)
        self.assertTrue(any("max_daily_mg" in w for w in warns))
        _, errs, warns = normalize_drug({"id": "t15", "name": "x"})
        self.assertFalse(errs)
        self.assertTrue(any("category" in w for w in warns))
        self.assertTrue(any("source" in w for w in warns))


class TestInteractionValidation(unittest.TestCase):
    def setUp(self):
        from core.data_loader import load_knowledge_base

        self.kb = load_knowledge_base()

    def test_type_normalization(self):
        rec, errs, _ = normalize_interaction(
            {"type": "drug_drug", "a": "aspirin", "b": "warfarin",
             "severity": "severe", "mechanism": "m", "recommendation": "r"}, self.kb)
        self.assertFalse(errs)
        self.assertEqual(rec["type"], "drug-drug")

    def test_unknown_drug_rejected(self):
        _, errs, _ = normalize_interaction(
            {"type": "drug-drug", "a": "aspirin", "b": "no_such_drug",
             "severity": "severe", "mechanism": "m", "recommendation": "r"}, self.kb)
        self.assertTrue(any(e["code"] == "not_found" for e in errs))

    def test_food_side_allows_free_label(self):
        _, errs, _ = normalize_interaction(
            {"type": "drug-food", "a": "warfarin", "b": "维生素K",
             "severity": "moderate", "mechanism": "m", "recommendation": "r"}, self.kb)
        self.assertFalse(errs)

    def test_severity_enum(self):
        _, errs, _ = normalize_interaction(
            {"type": "drug-drug", "a": "aspirin", "b": "warfarin", "severity": "致命",
             "mechanism": "m", "recommendation": "r"}, self.kb)
        self.assertTrue(any(e["field"] == "severity" for e in errs))

    def test_mechanism_class_enum_and_optional(self):
        _, errs, _ = normalize_interaction(
            {"type": "drug-drug", "a": "aspirin", "b": "warfarin", "severity": "severe",
             "mechanism": "m", "recommendation": "r", "mechanism_class": "乱填"}, self.kb)
        self.assertTrue(any(e["field"] == "mechanism_class" for e in errs))

        rec, errs, warns = normalize_interaction(
            {"type": "drug-drug", "a": "aspirin", "b": "warfarin", "severity": "severe",
             "mechanism": "m", "recommendation": "r"}, self.kb)
        self.assertFalse(errs)
        self.assertNotIn("mechanism_class", rec)
        self.assertTrue(any("未分类" in w for w in warns))

    def test_all_seven_classes_accepted(self):
        for cls in MECHANISM_CLASSES:
            _, errs, _ = normalize_interaction(
                {"type": "drug-drug", "a": "aspirin", "b": "warfarin", "severity": "severe",
                 "mechanism": "m", "recommendation": "r", "mechanism_class": cls}, self.kb)
            self.assertFalse(errs, cls)

    def test_required_fields(self):
        _, errs, _ = normalize_interaction({"type": "drug-drug"}, self.kb)
        codes = {e["field"] for e in errs if e["code"] == "required"}
        self.assertTrue({"a", "b", "severity", "mechanism", "recommendation"} <= codes, codes)


class TestHelpers(unittest.TestCase):
    def test_interaction_id_is_order_insensitive_for_drug_pairs(self):
        self.assertEqual(interaction_id("drug-drug", "warfarin", "aspirin"),
                         interaction_id("drug-drug", "aspirin", "warfarin"))
        self.assertEqual(interaction_id("drug_drug", "aspirin", "warfarin"),
                         "drug-drug__aspirin__warfarin")

    def test_interaction_id_keeps_order_for_food_and_disease(self):
        self.assertEqual(interaction_id("drug-food", "warfarin", "维生素K"),
                         "drug-food__warfarin__维生素K")

    def test_normalize_type(self):
        self.assertEqual(normalize_type("drug_food"), "drug-food")
        self.assertEqual(normalize_type("drug-food"), "drug-food")

    def test_mechanism_class_label(self):
        self.assertEqual(mechanism_class_label("synergy"), "协同作用")
        self.assertEqual(mechanism_class_label(None), "未分类")
        self.assertEqual(mechanism_class_label("unknown_value"), "未分类")

    def test_paging_validation(self):
        _, _, errs = normalize_paging("-1", "0")
        self.assertTrue(any(e["field"] == "limit" for e in errs))
        _, _, errs = normalize_paging("9999", "0")
        self.assertTrue(any(e["field"] == "limit" for e in errs))
        _, _, errs = normalize_paging("10", "-5")
        self.assertTrue(any(e["field"] == "offset" for e in errs))
        limit, offset, errs = normalize_paging(None, None)
        self.assertEqual((limit, offset), (50, 0))
        self.assertFalse(errs)


if __name__ == "__main__":
    unittest.main()