# -*- coding: utf-8 -*-
"""测试：把原本无调用方的模块接入实际链路后的行为。

覆盖三处接入点：
- core/exporter.py：多格式导出（此前字段名写错，导出内容为空）
- core/validator.py：审查前的年龄/体重校验
- core/constants.py：严重度排序/配色的单一取值来源
"""

from __future__ import annotations

import json
import unittest

from core.constants import SEVERITY_COLOR, SEVERITY_ORDER, SEVERITY_RANK, color_of, rank
from core.engine import parse_prescription, patient_from_payload, run_review
from core.exporter import export_csv, export_json, export_markdown
from core.data_loader import load_knowledge_base
from core.models import Severity

from .support import ServerFixture, TempWorkspace, make_patient


class TestConstantsWiring(unittest.TestCase):
    def test_rank_matches_model(self):
        for sev in Severity:
            self.assertEqual(rank(sev), Severity.rank(sev), sev)
        self.assertEqual(SEVERITY_RANK[Severity.CONTRA], 4)
        self.assertEqual(SEVERITY_RANK[Severity.INFO], 0)

    def test_order_is_descending(self):
        self.assertEqual(SEVERITY_ORDER[0], Severity.CONTRA)
        self.assertEqual(SEVERITY_ORDER[-1], Severity.INFO)

    def test_color_lookup(self):
        self.assertEqual(color_of(Severity.CONTRA), "#b30000")
        self.assertEqual(SEVERITY_COLOR[Severity.INFO], "#1565c0")

    def test_report_uses_shared_constants(self):
        """报告渲染的配色应与常量一致（防止两处各写一份而漂移）。"""
        from core import report

        self.assertEqual(report._SEV_COLOR, SEVERITY_COLOR)
        self.assertEqual(report._SEV_ORDER, SEVERITY_ORDER)


class TestExporter(unittest.TestCase):
    """此前 exporter 读取了不存在的属性（dimension / patient / highest_severity），
    导致导出内容为空；这里断言输出确实包含真实数据。"""

    @classmethod
    def setUpClass(cls):
        cls.kb = load_knowledge_base()
        cls.patient = patient_from_payload(make_patient(
            renal="中度不全", allergies="青霉素",
            comorbidities="活动性溃疡,使用硝酸酯类药物,肝病"))
        rx = "阿司匹林 100 1\n华法林 5 1\n西地那非 50 1\n辛伐他汀 80 1"
        cls.items = parse_prescription(rx, cls.kb)
        cls.result = run_review(cls.patient, cls.items, cls.kb)

    def test_json_export_has_real_values(self):
        doc = json.loads(export_json(self.result, self.patient))
        self.assertTrue(doc["findings"], "导出不应为空")
        self.assertEqual(doc["highest_severity"], self.result.top_severity().value)
        self.assertNotEqual(doc["highest_severity"], "")
        self.assertEqual(doc["patient"]["name"], self.patient.name)
        self.assertEqual(doc["patient"]["renal"], "中度不全")
        first = doc["findings"][0]
        self.assertTrue(first["category"], "category 不应为空（此前误读 dimension）")
        self.assertTrue(first["title"])
        self.assertIn(first["severity"], [s.value for s in Severity])

    def test_csv_export_has_header_and_rows(self):
        text = export_csv(self.result, self.patient)
        lines = [l for l in text.splitlines() if l.strip()]
        self.assertEqual(lines[0], "severity,category,title,detail,recommendation,drugs")
        self.assertEqual(len(lines) - 1, len(self.result.findings))
        self.assertTrue(any("阿司匹林" in l or "华法林" in l for l in lines[1:]))

    def test_markdown_export_contains_summary(self):
        text = export_markdown(self.result, self.patient)
        self.assertIn("# MedSafe 处方审查报告", text)
        self.assertIn("最高风险等级", text)
        self.assertIn(self.result.top_severity().value, text)
        self.assertIn("建议：", text)

    def test_empty_result_does_not_crash(self):
        from core.models import ReviewResult

        empty = ReviewResult()
        self.assertTrue(json.loads(export_json(empty)))
        self.assertIn("severity,category", export_csv(empty))
        self.assertIn("MedSafe", export_markdown(empty))


class TestPatientFromPayload(unittest.TestCase):
    def test_enum_and_list_parsing(self):
        p = patient_from_payload({"name": "张三", "age": "70", "weight_kg": "60",
                                  "renal": "中度不全", "allergies": "青霉素, 磺胺",
                                  "comorbidities": ["肝病", "糖尿病"]})
        self.assertEqual(p.name, "张三")
        self.assertEqual(p.age, 70)
        self.assertEqual(p.renal.value, "中度不全")
        self.assertEqual(p.allergies, ["青霉素", "磺胺"])
        self.assertEqual(p.comorbidities, ["肝病", "糖尿病"])

    def test_blank_values_become_none(self):
        p = patient_from_payload({"name": "", "age": "", "weight_kg": ""})
        self.assertEqual(p.name, "匿名")
        self.assertIsNone(p.age)
        self.assertIsNone(p.weight_kg)

    def test_garbage_values_do_not_raise(self):
        p = patient_from_payload({"age": "abc", "weight_kg": "?"})
        self.assertIsNone(p.age)
        self.assertIsNone(p.weight_kg)

    def test_none_payload(self):
        self.assertEqual(patient_from_payload(None).name, "匿名")


class TestValidatorWiring(unittest.TestCase):
    """审查前的患者参数校验：填了非法值要报错，留空仍放行。"""

    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_valid_input_passes(self):
        s, o, _, _ = self.srv.request("POST", "/api/review",
                                     {"patient": make_patient(age="70", weight_kg="60"),
                                      "rx": "阿司匹林 100 1"})
        self.assertEqual(s, 200)
        self.assertTrue(o["ok"])

    def test_blank_input_still_passes(self):
        """界面允许不填年龄/体重，不能被校验阻断。"""
        s, o, _, _ = self.srv.request("POST", "/api/review",
                                     {"patient": {"name": "x", "age": "", "weight_kg": ""},
                                      "rx": "阿司匹林 100 1"})
        self.assertEqual(s, 200, o)
        self.assertTrue(o["ok"])

    def test_out_of_range_age_rejected(self):
        s, o, _, _ = self.srv.request("POST", "/api/review",
                                     {"patient": make_patient(age="200"), "rx": "阿司匹林 100 1"})
        self.assertFalse(o["ok"])
        self.assertTrue(any("年龄" in d["message"] for d in o["details"]), o)

    def test_non_numeric_age_rejected(self):
        s, o, _, _ = self.srv.request("POST", "/api/review",
                                     {"patient": make_patient(age="abc"), "rx": "阿司匹林 100 1"})
        self.assertFalse(o["ok"], o)

    def test_out_of_range_weight_rejected(self):
        s, o, _, _ = self.srv.request("POST", "/api/review",
                                     {"patient": make_patient(weight_kg="500"), "rx": "阿司匹林 100 1"})
        self.assertFalse(o["ok"])
        self.assertTrue(any("体重" in d["message"] for d in o["details"]), o)

    def test_report_endpoint_also_validates(self):
        s, o, _, _ = self.srv.request("POST", "/api/report",
                                     {"patient": make_patient(age="abc"), "rx": "阿司匹林 100 1"})
        self.assertEqual(s, 400, o)


class TestReviewExportEndpoint(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)
        self.body = {"patient": make_patient(renal="中度不全", allergies="青霉素"),
                     "rx": "阿司匹林 100 1\n华法林 5 1\n西地那非 50 1"}

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_csv_export(self):
        s, o, h, raw = self.srv.request("POST", "/api/v1/review/export?format=csv", self.body)
        self.assertEqual(s, 200, raw[:200])
        self.assertIn("text/csv", h["content-type"])
        self.assertIn("attachment", h.get("content-disposition", ""))
        text = raw.decode("utf-8-sig")
        self.assertIn("severity,category,title", text)
        self.assertIn("华法林", text)

    def test_markdown_export(self):
        s, o, h, raw = self.srv.request("POST", "/api/v1/review/export?format=markdown", self.body)
        self.assertEqual(s, 200)
        self.assertIn("markdown", h["content-type"])
        self.assertIn("# MedSafe 处方审查报告", raw.decode("utf-8"))

    def test_json_export(self):
        s, o, _, _ = self.srv.request("POST", "/api/v1/review/export?format=json", self.body)
        self.assertEqual(s, 200)
        self.assertTrue(o["ok"])
        self.assertTrue(o["findings"])
        self.assertTrue(o["highest_severity"])

    def test_default_format_is_json(self):
        s, o, _, _ = self.srv.request("POST", "/api/v1/review/export", self.body)
        self.assertEqual(s, 200)
        self.assertTrue(o["ok"])

    def test_bad_format_rejected(self):
        s, o, _, _ = self.srv.request("POST", "/api/v1/review/export?format=xml", self.body)
        self.assertEqual(s, 400)
        self.assertTrue(any(d["field"] == "format" for d in o["details"]))

    def test_missing_body_rejected(self):
        s, _, _, _ = self.srv.request("POST", "/api/v1/review/export", None)
        self.assertEqual(s, 400)

    def test_route_is_listed(self):
        s, o, _, _ = self.srv.request("GET", "/api/v1/routes")
        self.assertIn(("POST", "/api/v1/review/export"),
                      {(r["method"], r["path"]) for r in o["routes"]})


if __name__ == "__main__":
    unittest.main()