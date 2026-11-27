# -*- coding: utf-8 -*-
"""单元测试：db.py 持久化层。

重点：
- 旧数据库缺 mechanism_class 列时必须能幂等补列（否则首次写入即崩）；
- 内容哈希与主键规范化必须稳定，否则每次写入都会被判为「变更」并灌爆审计表。
"""

from __future__ import annotations

import sqlite3
import unittest

from db import DEFAULT_DB_PATH, MedSafeDB, _hash_dict, _make_interaction_id
from core.schema import interaction_id

from .support import TempWorkspace


class TestMigration(unittest.TestCase):
    """模拟「已有数据库缺列」的升级场景。"""

    def setUp(self):
        self.ws = TempWorkspace()
        self.db_path = str(self.ws.path / "legacy.db")
        # 手工造一张 v1 结构的 interactions 表（无 mechanism_class）
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "CREATE TABLE interactions ("
            "interaction_id TEXT PRIMARY KEY, type TEXT NOT NULL, subject_a TEXT NOT NULL,"
            "subject_b TEXT, severity TEXT, mechanism TEXT, recommendation TEXT, source TEXT,"
            "collected_at TEXT NOT NULL, updated_at TEXT NOT NULL, content_hash TEXT)")
        conn.execute(
            "INSERT INTO interactions VALUES "
            "('drug-drug__a__b','drug-drug','a','b','severe','旧机制','旧建议','src','t','t','h')")
        conn.commit()
        conn.close()

    def tearDown(self):
        self.ws.cleanup()

    def test_column_added_idempotently(self):
        db = MedSafeDB(self.db_path)
        cols = {r[1] for r in db.conn.execute("PRAGMA table_info(interactions)")}
        self.assertIn("mechanism_class", cols)
        # 旧行保留且该列为 NULL
        row = db.conn.execute(
            "SELECT mechanism_class FROM interactions WHERE interaction_id='drug-drug__a__b'"
        ).fetchone()
        self.assertIsNone(row["mechanism_class"])
        db.close()
        # 再次打开不应报错（幂等）
        db2 = MedSafeDB(self.db_path)
        cols2 = {r[1] for r in db2.conn.execute("PRAGMA table_info(interactions)")}
        self.assertIn("mechanism_class", cols2)
        db2.close()

    def test_upsert_with_new_column_works_after_migration(self):
        db = MedSafeDB(self.db_path)
        rec = {"type": "drug-drug", "a": "x", "b": "y", "severity": "moderate",
               "mechanism_class": "synergy", "mechanism": "m", "recommendation": "r"}
        self.assertIn(db.upsert_interaction(rec, actor="t"), ("inserted", "updated"))
        row = db.conn.execute(
            "SELECT mechanism_class FROM interactions WHERE interaction_id=?",
            (_make_interaction_id(rec),)).fetchone()
        self.assertEqual(row["mechanism_class"], "synergy")
        db.close()


class TestHashStability(unittest.TestCase):
    """哈希必须基于 loader 规范化后的写法，否则每次都判为变更。"""

    def setUp(self):
        self.ws = TempWorkspace()
        self.db = MedSafeDB(self.ws.db_path)

    def tearDown(self):
        self.db.close()
        self.ws.cleanup()

    def test_hash_is_order_insensitive_for_keys(self):
        a = {"type": "drug-drug", "a": "x", "b": "y", "severity": "severe"}
        b = {"severity": "severe", "b": "y", "a": "x", "type": "drug-drug"}
        self.assertEqual(_hash_dict(a), _hash_dict(b))

    def test_underscore_and_hyphen_type_share_one_row(self):
        base = {"a": "p", "b": "q", "severity": "severe", "mechanism": "m",
                "recommendation": "r"}
        r1 = self.db.upsert_interaction({**base, "type": "drug_drug"}, actor="t")
        self.assertEqual(r1, "inserted")
        # 同样内容用连字符写法再写一次：主键相同，且除 type 规范化后内容一致
        r2 = self.db.upsert_interaction({**base, "type": "drug-drug"}, actor="t")
        self.assertIn(r2, ("unchanged", "updated"))
        n = self.db.conn.execute(
            "SELECT COUNT(*) c FROM interactions WHERE interaction_id=?",
            (interaction_id("drug-drug", "p", "q"),)).fetchone()["c"]
        self.assertEqual(n, 1)

    def test_repeat_upsert_with_identical_payload_is_unchanged(self):
        rec = {"type": "drug-drug", "a": "m", "b": "n", "severity": "severe",
               "mechanism_class": "synergy", "mechanism": "m", "recommendation": "r"}
        self.assertEqual(self.db.upsert_interaction(rec, actor="t"), "inserted")
        self.assertEqual(self.db.upsert_interaction(rec, actor="t"), "unchanged")

    def test_drug_upsert_states(self):
        d = {"id": "zdr", "name": "Z药", "category": "测试", "source": "t"}
        self.assertEqual(self.db.upsert_drug(d, actor="t"), "inserted")
        self.assertEqual(self.db.upsert_drug(d, actor="t"), "unchanged")
        d2 = dict(d, name="Z药改名")
        self.assertEqual(self.db.upsert_drug(d2, actor="t"), "updated")


class TestAuditAndDelete(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.db = MedSafeDB(self.ws.db_path)

    def tearDown(self):
        self.db.close()
        self.ws.cleanup()

    def test_audit_log_records_writes(self):
        self.db.upsert_drug({"id": "ad1", "name": "审计药", "source": "t"}, actor="tester")
        rows = self.db.get_audit_log(10)
        self.assertTrue(any(r["record_id"] == "ad1" and r["operation"] == "INSERT"
                            for r in rows))
        self.assertTrue(any(r["actor"] == "tester" for r in rows))

    def test_delete_methods_and_audit(self):
        self.db.upsert_drug({"id": "ad2", "name": "待删药", "source": "t"}, actor="t")
        self.assertTrue(self.db.delete_drug("ad2", actor="t"))
        self.assertIsNone(self.db.get_drug("ad2"))
        self.assertFalse(self.db.delete_drug("ad2", actor="t"))
        ops = {r["operation"] for r in self.db.get_audit_log(20)}
        self.assertIn("DELETE", ops)

    def test_delete_interaction(self):
        rec = {"type": "drug-drug", "a": "d1", "b": "d2", "severity": "mild",
               "mechanism": "m", "recommendation": "r"}
        iid = _make_interaction_id(rec)
        self.db.upsert_interaction(rec, actor="t")
        self.assertTrue(self.db.delete_interaction(iid, actor="t"))
        self.assertFalse(self.db.delete_interaction(iid, actor="t"))

    def test_interactions_referencing(self):
        rec = {"type": "drug-drug", "a": "r1", "b": "r2", "severity": "mild",
               "mechanism": "m", "recommendation": "r"}
        iid = _make_interaction_id(rec)
        self.db.upsert_interaction(rec, actor="t")
        self.assertIn(iid, self.db.interactions_referencing("r1"))
        self.assertIn(iid, self.db.interactions_referencing("r2"))
        food = {"type": "drug-food", "a": "r1", "b": "乳制品", "severity": "mild",
                "mechanism": "m", "recommendation": "r"}
        self.db.upsert_interaction(food, actor="t")
        self.assertIn(_make_interaction_id(food), self.db.interactions_referencing("r1"))

    def test_orphan_detection(self):
        rec = {"type": "drug-drug", "a": "ghost1", "b": "ghost2", "severity": "mild",
               "mechanism": "m", "recommendation": "r"}
        self.db.upsert_interaction(rec, actor="t")
        self.assertIn(_make_interaction_id(rec), self.db.orphan_interactions())


class TestReadQueries(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.db = MedSafeDB(self.ws.db_path)

    def tearDown(self):
        self.db.close()
        self.ws.cleanup()

    def test_mechanism_class_queries(self):
        self.db.upsert_interaction(
            {"type": "drug-drug", "a": "mc1", "b": "mc2", "severity": "severe",
             "mechanism_class": "absorption", "mechanism": "m", "recommendation": "r"},
            actor="t")
        rows = self.db.get_interactions_by_mechanism_class("absorption")
        self.assertEqual(len(rows), 1)
        bd = self.db.mechanism_class_breakdown()
        self.assertEqual(bd.get("absorption"), 1)

    def test_counts_and_breakdown(self):
        self.db.upsert_drug({"id": "cd1", "name": "计数药", "category": "类A"}, actor="t")
        self.assertEqual(self.db.count_drugs(), 1)
        self.assertIn(("类A", 1), [(r["category"], r["c"])
                                   for r in self.db.drug_breakdown_by_category()])


class TestRealDatabaseReadOnly(unittest.TestCase):
    """只读检查真实数据库，确认迁移已生效且无悬空行。"""

    @classmethod
    def setUpClass(cls):
        import os
        if not os.path.exists(DEFAULT_DB_PATH):
            raise unittest.SkipTest("真实数据库不存在")
        cls.db = MedSafeDB(DEFAULT_DB_PATH)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_mechanism_class_column_present(self):
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(interactions)")}
        self.assertIn("mechanism_class", cols)

    def test_no_orphan_interactions(self):
        self.assertEqual(self.db.orphan_interactions(), [])

    def test_counts_match_knowledge_base(self):
        self.assertEqual(self.db.count_drugs(), 96)
        self.assertEqual(self.db.count_interactions(), 273)


if __name__ == "__main__":
    unittest.main()