# -*- coding: utf-8 -*-
"""回归守卫：既有前端依赖的 /api/* 接口必须保持行为与字段不变。

前端 web/index.html 依赖：
- ``/api/kb?mode=all`` 返回的卡片字段名；
- 卡片数量（药品数 + 原始相互作用条数，未被去重压平）；
- ``/api/stats`` 返回的键名。
"""

from __future__ import annotations

import unittest

from .support import ServerFixture, TempWorkspace, qp

DRUG_CARD_KEYS = {"type", "id", "name", "category", "brand", "indications",
                  "common_dosage", "route", "contraindications", "precautions",
                  "source", "updated"}
INTER_CARD_KEYS = {"type", "subtype", "title", "severity", "severity_label",
                   "sev_class", "mechanism", "recommendation", "source", "updated"}
STATS_KEYS = {"kb_drugs", "kb_interactions", "db_drugs", "db_interactions",
              "db_available"}


class TestLegacyRoutes(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_index_page(self):
        status, _, _, raw = self.srv.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"MedSafe", raw)
        status, _, _, raw = self.srv.request("GET", "/index.html")
        self.assertEqual(status, 200)
        self.assertIn(b"MedSafe", raw)

    def test_kb_mode_all_card_shapes(self):
        status, obj, _, _ = self.srv.request("GET", "/api/kb?mode=all")
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])
        drugs = [h for h in obj["hits"] if h["type"] == "drug"]
        inters = [h for h in obj["hits"] if h["type"] == "inter"]
        self.assertEqual(len(drugs), 96)
        # 原始规则未被压平（前端计数依赖）
        self.assertEqual(len(inters), 284)
        self.assertTrue(DRUG_CARD_KEYS <= set(drugs[0]), DRUG_CARD_KEYS - set(drugs[0]))
        self.assertTrue(INTER_CARD_KEYS <= set(inters[0]), INTER_CARD_KEYS - set(inters[0]))

    def test_kb_mode_all_adds_revision_additively(self):
        _, obj, _, _ = self.srv.request("GET", "/api/kb?mode=all")
        self.assertIn("revision", obj)

    def test_inter_card_exposes_mechanism_class(self):
        _, obj, _, _ = self.srv.request("GET", "/api/kb?mode=all")
        inters = [h for h in obj["hits"] if h["type"] == "inter"]
        self.assertIn("mechanism_class", inters[0])
        self.assertIn("mechanism_class_label", inters[0])

    def test_kb_mode_category_and_severity(self):
        status, obj, _, _ = self.srv.request("GET", "/api/kb?mode=category&q=" + qp("他汀"))
        self.assertEqual(status, 200)
        self.assertTrue(obj["hits"])
        status, obj, _, _ = self.srv.request("GET", "/api/kb?mode=severity&q=" + qp("禁忌"))
        self.assertEqual(status, 200)
        self.assertTrue(obj["hits"])
        self.assertTrue(all(h["severity"] == "contra" for h in obj["hits"]))

    def test_kb_mode_name_search(self):
        status, obj, _, _ = self.srv.request("GET", "/api/kb?mode=name&q=" + qp("阿司匹林"))
        self.assertEqual(status, 200)
        self.assertTrue(obj["hits"])

    def test_stats_keys_unchanged(self):
        status, obj, _, _ = self.srv.request("GET", "/api/stats")
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])
        self.assertTrue(STATS_KEYS <= set(obj), STATS_KEYS - set(obj))
        self.assertEqual(obj["kb_drugs"], 96)
        self.assertEqual(obj["kb_interactions"], 273)

    def test_review_endpoint(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/review",
            {"patient": {"name": "测试", "age": "70", "weight_kg": "60"},
             "rx": "阿司匹林 100 1\n华法林 5 1"})
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])
        self.assertTrue(obj["findings"])
        self.assertIn("parsed", obj)
        self.assertIn("schedule_hints", obj)
        self.assertIn("by_category", obj)
        self.assertIn("top", obj)
        self.assertIn("summary", obj)

    def test_review_without_payload_defaults(self):
        status, obj, _, _ = self.srv.request("POST", "/api/review", {})
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])

    def test_report_returns_html(self):
        status, _, headers, raw = self.srv.request(
            "POST", "/api/report",
            {"patient": {"name": "测试"}, "rx": "阿司匹林 100 1"})
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertIn(b"MedSafe", raw)

    def test_new_drugs_flow_into_review(self):
        """新增药物确实进入既有审查链路。"""
        status, obj, _, _ = self.srv.request(
            "POST", "/api/review",
            {"patient": {"name": "端到端", "age": "70", "weight_kg": "60"},
             "rx": "丙戊酸钠 500 2\n美罗培南 1000 3"})
        self.assertEqual(status, 200)
        titles = " ".join(f["title"] for f in obj["findings"])
        self.assertIn("丙戊酸", titles)
        self.assertIn("美罗培南", titles)
        self.assertEqual(obj["top"], "禁忌")

    def test_legacy_404_envelope_has_no_ok_field(self):
        status, obj, _, _ = self.srv.request("GET", "/api/definitely-not-a-route")
        self.assertEqual(status, 404)
        self.assertEqual(obj, {"error": "not found"})

    def test_review_unknown_route_post_404(self):
        status, obj, _, _ = self.srv.request("POST", "/api/nope", {})
        self.assertEqual(status, 404)
        self.assertEqual(obj, {"error": "not found"})


class TestCliEntry(unittest.TestCase):
    """文档中宣传的命令行入口必须真实存在（曾出现 README 写了 --selftest 但未实现）。"""

    def test_selftest_flag_works(self):
        import subprocess
        import sys

        from .support import MEDSAFE

        proc = subprocess.run([sys.executable, "main.py", "--selftest"],
                              cwd=str(MEDSAFE), capture_output=True, timeout=120)
        out = proc.stdout.decode("utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, out + proc.stderr.decode("utf-8", "replace"))
        self.assertIn("运行环境自检", out)
        self.assertIn("知识库加载：成功", out)
        self.assertIn("药品数：96", out)
        self.assertIn("相互作用数：273", out)


class TestProtocolAndConcurrency(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_http_11_keep_alive(self):
        """HTTP/1.1 + Content-Length 才能复用连接（吞吐是 1.0 的数倍）。"""
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        for _ in range(3):
            conn.request("GET", "/api/v1/health")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            resp.read()
            self.assertFalse(resp.will_close, "应保持连接可复用")
        conn.close()

    def test_unknown_method_does_not_hang(self):
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        conn.request("TRACE", "/api/v1/health")
        resp = conn.getresponse()
        self.assertIn(resp.status, (404, 405, 501))
        resp.read()
        conn.close()


if __name__ == "__main__":
    unittest.main()