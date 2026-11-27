# -*- coding: utf-8 -*-
"""集成测试：多药物组合查询、分类筛选、批量导入导出、统计接口。"""

from __future__ import annotations

import json
import unittest

from .support import ServerFixture, TempWorkspace, qp


class TestCombinationQuery(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_get_with_mixed_identifiers(self):
        """同时传 id、中文名、别名与不存在的药名。"""
        path = "/api/v1/interactions/query?drugs=" + qp(
            "aspirin,华法林,辛伐他汀,不存在的药")
        status, obj, _, _ = self.srv.request("GET", path)
        self.assertEqual(status, 200, obj)
        self.assertEqual(len(obj["resolved"]), 3)
        self.assertEqual(len(obj["unresolved"]), 1)
        self.assertEqual(obj["unresolved"][0]["reason"], "not_found")
        self.assertTrue(any(p["a"] == "aspirin" and p["b"] == "warfarin"
                            for p in obj["pairs"]))
        self.assertEqual(obj["max_severity"], "severe")
        self.assertEqual(obj["count"], len(obj["pairs"]))

    def test_post_variant(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/v1/interactions/query",
            {"drugs": ["aspirin", "warfarin"], "include": ["drug-drug"]})
        self.assertEqual(status, 200, obj)
        self.assertTrue(obj["count"] >= 1)

    def test_pairs_sorted_by_severity(self):
        path = "/api/v1/interactions/query?drugs=" + qp(
            "aspirin,warfarin,ibuprofen,simvastatin,digoxin")
        status, obj, _, _ = self.srv.request("GET", path)
        rank = {"contra": 4, "severe": 3, "moderate": 2, "mild": 1, "info": 0}
        values = [rank.get(p["severity"], 0) for p in obj["pairs"]]
        self.assertEqual(values, sorted(values, reverse=True))

    def test_include_food_and_disease(self):
        path = ("/api/v1/interactions/query?drugs=warfarin"
                "&include=drug-drug,drug-food,drug-disease")
        status, obj, _, _ = self.srv.request("GET", path)
        self.assertEqual(status, 200)
        types = {p["type"] for p in obj["pairs"]}
        self.assertTrue(types & {"drug-food", "drug-disease"}, types)

    def test_min_severity_filter(self):
        path = "/api/v1/interactions/query?drugs=aspirin,warfarin&min_severity=contra"
        status, obj, _, _ = self.srv.request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual(obj["count"], 0)

    def test_missing_drugs_is_400(self):
        status, obj, _, _ = self.srv.request("GET", "/api/v1/interactions/query")
        self.assertEqual(status, 400)
        self.assertTrue(any(d["field"] == "drugs" for d in obj["details"]))

    def test_too_many_drugs_is_400(self):
        path = "/api/v1/interactions/query?drugs=" + ",".join(f"d{i}" for i in range(21))
        status, obj, _, _ = self.srv.request("GET", path)
        self.assertEqual(status, 400)

    def test_bad_include_is_400(self):
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/interactions/query?drugs=a,b&include=nonsense")
        self.assertEqual(status, 400)

    def test_unresolved_does_not_fail_request(self):
        """未识别药名只进 unresolved，不让整个请求失败。"""
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/interactions/query?drugs=" + qp("aspirin,完全不存在的药"))
        self.assertEqual(status, 200)
        self.assertEqual(obj["count"], 0)
        self.assertEqual(len(obj["unresolved"]), 1)


class TestCategories(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_category_counts(self):
        status, obj, _, _ = self.srv.request("GET", "/api/v1/categories")
        self.assertEqual(status, 200)
        self.assertTrue(obj["total"] > 0)
        self.assertEqual(sum(c["count"] for c in obj["items"]), 96)
        counts = [c["count"] for c in obj["items"]]
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_with_drugs(self):
        status, obj, _, _ = self.srv.request("GET", "/api/v1/categories?with_drugs=1")
        self.assertTrue(all("drugs" in c and c["drugs"] for c in obj["items"]))


class TestExportImport(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_export_json(self):
        status, obj, headers, _ = self.srv.request("GET", "/api/v1/export")
        self.assertEqual(status, 200)
        self.assertEqual(len(obj["drugs"]), 96)
        self.assertEqual(len(obj["interactions"]), 273)
        self.assertIn("content-disposition", headers)

    def test_export_ndjson(self):
        status, obj, headers, raw = self.srv.request("GET", "/api/v1/export?format=ndjson")
        self.assertEqual(status, 200)
        self.assertIsNone(obj)
        self.assertIn("ndjson", headers["content-type"])
        lines = [l for l in raw.decode("utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), 96 + 273)
        self.assertEqual(json.loads(lines[0])["kind"], "drug")

    def test_export_scope_and_format_validation(self):
        status, _, _, _ = self.srv.request("GET", "/api/v1/export?scope=bogus")
        self.assertEqual(status, 400)
        status, _, _, _ = self.srv.request("GET", "/api/v1/export?format=bogus")
        self.assertEqual(status, 400)

    def test_round_trip_is_idempotent(self):
        _, doc, _, _ = self.srv.request("GET", "/api/v1/export")
        payload = {"drugs": doc["drugs"], "interactions": doc["interactions"],
                   "dry_run": True}
        status, obj, _, _ = self.srv.request("POST", "/api/v1/import", payload)
        self.assertEqual(status, 200, obj)
        self.assertEqual(obj["summary"]["drugs"]["create"], 0)
        self.assertEqual(obj["summary"]["drugs"]["update"], 0)
        self.assertEqual(obj["summary"]["drugs"]["unchanged"], 96)
        self.assertEqual(obj["summary"]["interactions"]["unchanged"], 273)

    def test_import_adds_and_hot_reloads(self):
        payload = {"dry_run": False,
                   "drugs": [{"id": "imported_drug", "name": "导入药",
                              "category": "测试"}],
                   "interactions": [{"type": "drug_drug", "a": "imported_drug",
                                     "b": "warfarin", "severity": "severe",
                                     "mechanism": "m", "recommendation": "r"}]}
        status, obj, _, _ = self.srv.request("POST", "/api/v1/import", payload)
        self.assertEqual(status, 200, obj)
        self.assertEqual(obj["summary"]["drugs"]["create"], 1)
        self.assertEqual(obj["summary"]["interactions"]["create"], 1)
        status, obj, _, _ = self.srv.request("GET", "/api/v1/drugs/imported_drug")
        self.assertEqual(status, 200)

    def test_import_reports_errors_without_failing(self):
        payload = {"dry_run": True,
                   "drugs": [{"id": "bad id", "name": "x"}, {"id": "good1", "name": "好"}],
                   "interactions": [{"type": "drug-drug", "a": "ghost", "b": "ghost2",
                                     "severity": "mild", "mechanism": "m",
                                     "recommendation": "r"}]}
        status, obj, _, _ = self.srv.request("POST", "/api/v1/import", payload)
        self.assertEqual(status, 200, obj)
        self.assertEqual(obj["summary"]["drugs"]["error"], 1)
        self.assertEqual(obj["summary"]["drugs"]["create"], 1)
        self.assertEqual(obj["summary"]["interactions"]["error"], 1)
        self.assertEqual(len(obj["errors"]), 2)

    def test_import_dry_run_default_true(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/v1/import",
            {"drugs": [{"id": "dry1", "name": "干跑"}], "interactions": []})
        self.assertTrue(obj["dry_run"])
        self.assertFalse(obj["applied"])
        status, _, _, _ = self.srv.request("GET", "/api/v1/drugs/dry1")
        self.assertEqual(status, 404)

    def test_import_mode_validation(self):
        status, _, _, _ = self.srv.request(
            "POST", "/api/v1/import", {"mode": "bogus", "dry_run": True})
        self.assertEqual(status, 400)

    def test_import_dry_run_type_validation(self):
        status, _, _, _ = self.srv.request(
            "POST", "/api/v1/import", {"dry_run": "yes", "drugs": []})
        self.assertEqual(status, 400)


class TestStatsAndMeta(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_stats_shape(self):
        status, obj, _, _ = self.srv.request("GET", "/api/v1/stats")
        self.assertEqual(status, 200)
        self.assertEqual(obj["kb"]["drugs"], 96)
        self.assertEqual(obj["kb"]["interactions"], 273)
        self.assertIn("by_mechanism_class", obj["kb"])
        classes = {k for k in obj["kb"]["by_mechanism_class"] if k != "unclassified"}
        self.assertEqual(len(classes), 7)
        self.assertEqual(obj["kb"]["by_mechanism_class"]["unclassified"], 160)

    def test_meta_lists_enums(self):
        status, obj, _, _ = self.srv.request("GET", "/api/v1/meta")
        self.assertEqual(status, 200)
        self.assertEqual(len(obj["mechanism_class"]), 7)
        self.assertIn("drug-drug", obj["type"])
        self.assertIn("contra", obj["severity"])

    def test_routes_self_description(self):
        status, obj, _, _ = self.srv.request("GET", "/api/v1/routes")
        self.assertEqual(status, 200)
        methods = {(r["method"], r["path"]) for r in obj["routes"]}
        self.assertIn(("POST", "/api/v1/drugs"), methods)
        self.assertIn(("DELETE", "/api/v1/drugs/{drug_id}"), methods)
        self.assertIn(("GET", "/api/v1/interactions/query"), methods)
        self.assertIn(("GET", "/api/v1/categories"), methods)
        self.assertIn(("GET", "/api/v1/export"), methods)
        self.assertIn(("POST", "/api/v1/import"), methods)

    def test_health(self):
        status, obj, headers, _ = self.srv.request("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])
        self.assertEqual(obj["status"], "healthy")
        self.assertIn("x-kb-revision", headers)
        self.assertIn("uptime_s", obj)

    def test_revision_increases_on_write(self):
        _, before, _, _ = self.srv.request("GET", "/api/v1/health")
        self.srv.request("POST", "/api/v1/drugs",
                         {"id": "revdrug", "name": "版本药"})
        _, after, _, _ = self.srv.request("GET", "/api/v1/health")
        self.assertEqual(after["revision"], before["revision"] + 1)

    def test_admin_reload_and_resync(self):
        status, obj, _, _ = self.srv.request("POST", "/api/v1/admin/reload")
        self.assertEqual(status, 200)
        self.assertEqual(obj["action"], "reloaded")
        status, obj, _, _ = self.srv.request("POST", "/api/v1/admin/resync")
        self.assertEqual(status, 200)
        self.assertEqual(obj["action"], "resynced")
        counts = obj["result"]["drugs"]
        # 临时库首次镜像为 inserted，重复执行为 unchanged；两者之和恒等于药品数
        self.assertEqual(counts["inserted"] + counts["unchanged"], 96)
        self.assertEqual(counts["updated"], 0)
        self.assertEqual(obj["result"]["removed"]["drugs"], [])
        self.assertEqual(obj["result"]["removed"]["interactions"], [])


if __name__ == "__main__":
    unittest.main()