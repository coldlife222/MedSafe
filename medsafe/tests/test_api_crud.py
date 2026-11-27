# -*- coding: utf-8 -*-
"""集成测试：药品与相互作用 CRUD 的完整 HTTP 往返与错误语义。"""

from __future__ import annotations

import unittest

from core.schema import interaction_id

from .support import NEW_DRUG, ServerFixture, TempWorkspace, qp


class TestDrugCrud(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_full_lifecycle(self):
        # 创建
        status, obj, headers, _ = self.srv.request("POST", "/api/v1/drugs", NEW_DRUG)
        self.assertEqual(status, 201, obj)
        self.assertEqual(obj["action"], "created")
        self.assertTrue(headers["location"].endswith("/api/v1/drugs/test_drug"))

        # 读取
        status, obj, _, _ = self.srv.request("GET", "/api/v1/drugs/test_drug")
        self.assertEqual(status, 200)
        self.assertEqual(obj["drug"]["name"], "测试药")
        self.assertIn("interactions", obj)

        # 更新（部分字段，其余沿用）
        status, obj, _, _ = self.srv.request(
            "PUT", "/api/v1/drugs/test_drug", {"common_dosage": "20mg 每日1次"})
        self.assertEqual(status, 200, obj)
        self.assertEqual(obj["action"], "updated")
        self.assertIn("common_dosage", obj["changed"])
        status, obj, _, _ = self.srv.request("GET", "/api/v1/drugs/test_drug")
        self.assertEqual(obj["drug"]["common_dosage"], "20mg 每日1次")
        self.assertEqual(obj["drug"]["indications"], NEW_DRUG["indications"])

        # 删除
        status, obj, _, _ = self.srv.request("DELETE", "/api/v1/drugs/test_drug")
        self.assertEqual(status, 200, obj)
        self.assertEqual(obj["action"], "deleted")
        status, _, _, _ = self.srv.request("GET", "/api/v1/drugs/test_drug")
        self.assertEqual(status, 404)

    def test_create_duplicate_conflicts(self):
        self.srv.request("POST", "/api/v1/drugs", NEW_DRUG)
        status, obj, _, _ = self.srv.request("POST", "/api/v1/drugs", NEW_DRUG)
        self.assertEqual(status, 409)
        self.assertFalse(obj["ok"])
        self.assertTrue(obj["details"])

    def test_missing_resource_is_404(self):
        for method, body in (("GET", None), ("PUT", {"id": "nope", "name": "x"}),
                             ("DELETE", None)):
            status, obj, _, _ = self.srv.request(
                method, "/api/v1/drugs/nope", body)
            self.assertEqual(status, 404, (method, obj))

    def test_method_not_allowed_has_allow_header(self):
        status, obj, headers, _ = self.srv.request("PATCH", "/api/v1/drugs/test_drug", {})
        self.assertEqual(status, 405, obj)
        self.assertIn("allow", headers)
        self.assertIn("PUT", headers["allow"])

    def test_delete_referenced_requires_cascade(self):
        self.srv.request("POST", "/api/v1/drugs", NEW_DRUG)
        self.srv.request("POST", "/api/v1/interactions",
                         {"type": "drug_drug", "a": "test_drug", "b": "warfarin",
                          "severity": "severe", "mechanism": "m", "recommendation": "r"})
        status, obj, _, _ = self.srv.request("DELETE", "/api/v1/drugs/test_drug")
        self.assertEqual(status, 409)
        self.assertTrue(obj["details"][0]["interactions"])
        status, obj, _, _ = self.srv.request("DELETE", "/api/v1/drugs/test_drug?cascade=1")
        self.assertEqual(status, 200)
        self.assertTrue(obj["cascaded_interactions"])

    def test_list_filter_and_paging(self):
        status, obj, _, _ = self.srv.request("GET", "/api/v1/drugs?limit=5")
        self.assertEqual(status, 200)
        self.assertEqual(len(obj["items"]), 5)
        self.assertEqual(obj["total"], 96)
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/drugs?q=" + qp("他汀"))
        self.assertTrue(obj["total"] >= 3)
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/drugs?category=" + qp("抗凝"))
        self.assertTrue(all("抗凝" in d["category"] for d in obj["items"]))

    def test_paging_bounds_rejected(self):
        status, _, _, _ = self.srv.request("GET", "/api/v1/drugs?limit=-1")
        self.assertEqual(status, 400)
        status, _, _, _ = self.srv.request("GET", "/api/v1/drugs?limit=9999")
        self.assertEqual(status, 400)


class TestInteractionCrud(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)
        self.srv.request("POST", "/api/v1/drugs", NEW_DRUG)
        self.iid = interaction_id("drug-drug", "test_drug", "warfarin")

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def _create(self):
        return self.srv.request(
            "POST", "/api/v1/interactions",
            {"type": "drug_drug", "a": "test_drug", "b": "warfarin",
             "severity": "severe", "mechanism_class": "metabolism",
             "mechanism": "机制", "recommendation": "建议"})

    def test_create_and_read(self):
        status, obj, headers, _ = self._create()
        self.assertEqual(status, 201, obj)
        self.assertEqual(obj["interaction"]["interaction_id"], self.iid)
        self.assertEqual(obj["interaction"]["mechanism_class_label"], "代谢影响")
        self.assertTrue(headers["location"].endswith(self.iid))

        status, obj, _, _ = self.srv.request("GET", f"/api/v1/interactions/{self.iid}")
        self.assertEqual(status, 200)
        self.assertEqual(obj["interaction"]["severity"], "severe")

    def test_type_is_normalized(self):
        self._create()
        status, obj, _, _ = self.srv.request("GET", f"/api/v1/interactions/{self.iid}")
        self.assertEqual(obj["interaction"]["type"], "drug-drug")

    def test_put_partial_update(self):
        self._create()
        status, obj, _, _ = self.srv.request(
            "PUT", f"/api/v1/interactions/{self.iid}", {"severity": "moderate"})
        self.assertEqual(status, 200, obj)
        status, obj, _, _ = self.srv.request("GET", f"/api/v1/interactions/{self.iid}")
        self.assertEqual(obj["interaction"]["severity"], "moderate")
        self.assertEqual(obj["interaction"]["mechanism"], "机制")

    def test_put_cannot_change_key(self):
        self._create()
        status, obj, _, _ = self.srv.request(
            "PUT", f"/api/v1/interactions/{self.iid}",
            {"severity": "mild", "b": "aspirin"})
        self.assertEqual(status, 400, obj)

    def test_delete(self):
        self._create()
        status, obj, _, _ = self.srv.request("DELETE", f"/api/v1/interactions/{self.iid}")
        self.assertEqual(status, 200, obj)
        status, _, _, _ = self.srv.request("GET", f"/api/v1/interactions/{self.iid}")
        self.assertEqual(status, 404)

    def test_url_encoded_chinese_id(self):
        """食物/疾病类主键含中文段，必须能经百分号编码访问。"""
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/interactions?type=drug-food&limit=1")
        self.assertEqual(status, 200)
        self.assertTrue(obj["items"], "应存在药物-食物规则")
        cn_id = obj["items"][0]["interaction_id"]
        status, obj2, _, _ = self.srv.request(
            "GET", "/api/v1/interactions/" + qp(cn_id))
        self.assertEqual(status, 200, (cn_id, obj2))

    def test_filters(self):
        self._create()
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/interactions?mechanism_class=metabolism")
        self.assertTrue(all(x["mechanism_class"] == "metabolism" for x in obj["items"]))
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/interactions?severity=contra")
        self.assertTrue(all(x["severity"] == "contra" for x in obj["items"]))
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/interactions?type=drug-food")
        self.assertTrue(all(x["type"] == "drug-food" for x in obj["items"]))
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/interactions?drug_id=warfarin&limit=200")
        self.assertTrue(obj["total"] > 5)
        status, obj, _, _ = self.srv.request(
            "GET", "/api/v1/interactions?mechanism_class=unclassified")
        self.assertEqual(obj["total"], 160)


class TestErrorSemantics(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_invalid_json(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/v1/drugs", "{bad json",
            headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertEqual(obj["error"], "invalid json")

    def test_unsupported_media_type(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/v1/drugs", "<html/>", headers={"Content-Type": "text/html"})
        self.assertEqual(status, 415)

    def test_body_too_large(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/v1/drugs", "x" * (2 * 1024 * 1024 + 10),
            headers={"Content-Type": "application/json"})
        self.assertEqual(status, 413)

    def test_validation_errors_carry_details(self):
        status, obj, _, _ = self.srv.request("POST", "/api/v1/drugs", {"name": "无id"})
        self.assertEqual(status, 400)
        self.assertTrue(obj["details"])
        self.assertTrue(any(d["field"] == "id" for d in obj["details"]))

    def test_unknown_fields_rejected(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/v1/drugs", {"id": "uf1", "name": "x", "brand_name": ["typo"]})
        self.assertEqual(status, 400)
        self.assertTrue(any(d["code"] == "unknown" for d in obj["details"]))

    def test_two_corruption_traps_over_http(self):
        status, _, _, _ = self.srv.request(
            "POST", "/api/v1/drugs", {"id": "trap1", "name": "x", "aliases": "字符串"})
        self.assertEqual(status, 400, "aliases 传字符串必须被拒绝")
        status, _, _, _ = self.srv.request(
            "POST", "/api/v1/drugs", {"id": "trap2", "name": "x", "renal_adjust": "false"})
        self.assertEqual(status, 400, "renal_adjust 传字符串必须被拒绝")

    def test_unknown_routes(self):
        status, obj, _, _ = self.srv.request("GET", "/api/v1/nope")
        self.assertEqual(status, 404)
        self.assertFalse(obj["ok"])
        # 旧前缀仍保持原有信封（不带 ok 字段）
        status, obj, _, _ = self.srv.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        self.assertEqual(obj, {"error": "not found"})

    def test_not_found_drug_in_interaction(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/v1/interactions",
            {"type": "drug-drug", "a": "aspirin", "b": "no_such_drug",
             "severity": "severe", "mechanism": "m", "recommendation": "r"})
        self.assertEqual(status, 400)
        self.assertTrue(any(d["code"] == "not_found" for d in obj["details"]))


class TestOriginGuard(unittest.TestCase):
    """本机无鉴权写接口的来源防护。"""

    def setUp(self):
        self.ws = TempWorkspace()
        self.srv = ServerFixture(self.ws)

    def tearDown(self):
        self.srv.close()
        self.ws.cleanup()

    def test_cross_origin_rejected(self):
        status, obj, _, _ = self.srv.request(
            "POST", "/api/v1/drugs", {"id": "evil", "name": "evil"},
            headers={"Origin": "http://evil.example.com"})
        self.assertEqual(status, 403, obj)

    def test_foreign_host_rejected(self):
        status, _, _, _ = self.srv.request(
            "GET", "/api/v1/health", headers={"Host": "attacker.example.com"})
        self.assertEqual(status, 403)

    def test_same_origin_allowed(self):
        origin = f"http://127.0.0.1:{self.srv.port}"
        status, _, _, _ = self.srv.request("GET", "/api/v1/health",
                                           headers={"Origin": origin})
        self.assertEqual(status, 200)

    def test_no_cors_wildcard_header(self):
        status, _, headers, _ = self.srv.request(
            "GET", "/api/v1/health", headers={"Origin": f"http://127.0.0.1:{self.srv.port}"})
        self.assertNotIn("access-control-allow-origin", headers)


if __name__ == "__main__":
    unittest.main()