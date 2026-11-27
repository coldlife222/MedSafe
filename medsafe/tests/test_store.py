# -*- coding: utf-8 -*-
"""单元测试：store.py 写穿编排。

覆盖：原子落盘、热重载、SQLite 镜像、冲突语义、并发写、
读者快照一致性（不存在「半更新知识库」）。
"""

from __future__ import annotations

import json
import threading
import unittest

from core.schema import interaction_id
from db import MedSafeDB
from store import (Conflict, InvalidRecord, KnowledgeStore, NotFound,
                   StoreUnavailable)

from .support import NEW_DRUG, NEW_INTERACTION, TempWorkspace


class TestCrudLifecycle(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.store = KnowledgeStore(data_dir=str(self.ws.path),
                                    db_path=self.ws.db_path)

    def tearDown(self):
        self.store.close()
        self.ws.cleanup()

    def test_create_persists_and_hot_reloads(self):
        rev_before = self.store.revision
        res = self.store.create_drug(NEW_DRUG, actor="t")
        self.assertEqual(res["action"], "created")
        self.assertEqual(self.store.revision, rev_before + 1)
        # 热重载：立即可见、可被别名匹配
        self.assertIsNotNone(self.store.kb.get_drug("test_drug"))
        self.assertEqual(self.store.kb.match_drug("测试别名"), "test_drug")
        # 覆盖层落盘且无临时文件残留
        saved = json.loads((self.ws.path / "user_kb.json").read_text(encoding="utf-8"))
        self.assertIn("test_drug", [d["id"] for d in saved["drugs"]])
        self.assertFalse(list(self.ws.path.glob(".user_kb_*")))
        # SQLite 镜像与审计
        db = MedSafeDB(self.ws.db_path)
        self.assertIsNotNone(db.get_drug("test_drug"))
        self.assertTrue(any(r["record_id"] == "test_drug" for r in db.get_audit_log(10)))
        db.close()

    def test_new_drug_participates_in_review(self):
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.create_interaction(NEW_INTERACTION, actor="t")
        hit = self.store.kb.get_interaction("test_drug", "warfarin")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["severity"], "severe")

    def test_duplicate_create_conflicts(self):
        self.store.create_drug(NEW_DRUG, actor="t")
        with self.assertRaises(Conflict):
            self.store.create_drug(NEW_DRUG, actor="t")
        self.store.create_interaction(NEW_INTERACTION, actor="t")
        with self.assertRaises(Conflict):
            self.store.create_interaction(NEW_INTERACTION, actor="t")

    def test_replace_nonexistent_is_404(self):
        with self.assertRaises(NotFound):
            self.store.replace_drug("nope", {"id": "nope", "name": "x"})

    def test_replace_inherits_unspecified_fields(self):
        """PUT 未提供的字段沿用当前值，避免把已核准字段清空。"""
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.replace_drug("test_drug", {"common_dosage": "20mg 每日1次"}, actor="t")
        d = self.store.kb.get_drug("test_drug")
        self.assertEqual(d["common_dosage"], "20mg 每日1次")
        self.assertEqual(d["indications"], NEW_DRUG["indications"])
        self.assertEqual(d["name"], NEW_DRUG["name"])

    def test_replace_rejects_id_change(self):
        self.store.create_drug(NEW_DRUG, actor="t")
        with self.assertRaises(InvalidRecord):
            self.store.replace_drug("test_drug",
                                    {"id": "other_id", "name": "x"}, actor="t")

    def test_delete_requires_cascade_when_referenced(self):
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.create_interaction(NEW_INTERACTION, actor="t")
        with self.assertRaises(Conflict) as ctx:
            self.store.delete_drug("test_drug", actor="t")
        self.assertTrue(ctx.exception.details[0]["interactions"])
        res = self.store.delete_drug("test_drug", cascade=True, actor="t")
        self.assertEqual(res["action"], "deleted")
        self.assertIsNone(self.store.kb.get_drug("test_drug"))
        self.assertIsNone(self.store.kb.get_interaction("test_drug", "warfarin"))
        db = MedSafeDB(self.ws.db_path)
        self.assertIsNone(db.get_drug("test_drug"))
        db.close()

    def test_delete_nonexistent_is_404(self):
        with self.assertRaises(NotFound):
            self.store.delete_drug("nope", actor="t")
        with self.assertRaises(NotFound):
            self.store.delete_interaction("drug-drug__a__b", actor="t")

    def test_interaction_put_updates_severity_and_guards_key(self):
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.create_interaction(NEW_INTERACTION, actor="t")
        iid = interaction_id("drug-drug", "test_drug", "warfarin")
        self.store.replace_interaction(iid, {"severity": "moderate"}, actor="t")
        self.assertEqual(self.store.get_interaction(iid)["severity"], "moderate")
        with self.assertRaises(InvalidRecord):
            self.store.replace_interaction(iid, {"b": "aspirin"}, actor="t")

    def test_write_to_readonly_dir_raises_unavailable(self):
        self.store._writable = False
        with self.assertRaises(StoreUnavailable):
            self.store.create_drug({"id": "x", "name": "x"}, actor="t")


class TestTombstoneRevival(unittest.TestCase):
    """删除墓碑不得让 id 永久不可用（回归：曾导致创建成功却读不回、返回 500）。"""

    def setUp(self):
        self.ws = TempWorkspace()
        self.store = KnowledgeStore(data_dir=str(self.ws.path),
                                    db_path=self.ws.db_path)

    def tearDown(self):
        self.store.close()
        self.ws.cleanup()

    def test_recreate_after_delete_succeeds(self):
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.delete_drug("test_drug", cascade=True, actor="t")
        self.assertIsNone(self.store.kb.get_drug("test_drug"))

        # 用同一 id 重新创建：必须成功，且墓碑被撤销
        res = self.store.create_drug(NEW_DRUG, actor="t")
        self.assertEqual(res["action"], "created")
        self.assertIsNotNone(res["drug"])
        self.assertIsNotNone(self.store.kb.get_drug("test_drug"))
        saved = json.loads((self.ws.path / "user_kb.json").read_text(encoding="utf-8"))
        self.assertNotIn("test_drug", saved["deleted_drugs"])

    def test_recreate_interaction_after_delete_succeeds(self):
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.create_interaction(NEW_INTERACTION, actor="t")
        iid = interaction_id("drug-drug", "test_drug", "warfarin")
        self.store.delete_interaction(iid, actor="t")
        self.assertIsNone(self.store.get_interaction(iid))

        res = self.store.create_interaction(NEW_INTERACTION, actor="t")
        self.assertEqual(res["action"], "created")
        self.assertIsNotNone(res["interaction"])
        saved = json.loads((self.ws.path / "user_kb.json").read_text(encoding="utf-8"))
        self.assertNotIn(iid, saved["deleted_interactions"])

    def test_cascade_delete_then_recreate_both(self):
        """级联删除药品与规则后，两者都能重新建立。"""
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.create_interaction(NEW_INTERACTION, actor="t")
        self.store.delete_drug("test_drug", cascade=True, actor="t")
        self.assertIsNone(self.store.kb.get_drug("test_drug"))
        self.assertIsNone(self.store.kb.get_interaction("test_drug", "warfarin"))

        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.create_interaction(NEW_INTERACTION, actor="t")
        self.assertIsNotNone(self.store.kb.get_drug("test_drug"))
        self.assertIsNotNone(self.store.kb.get_interaction("test_drug", "warfarin"))
        saved = json.loads((self.ws.path / "user_kb.json").read_text(encoding="utf-8"))
        self.assertNotIn("test_drug", saved["deleted_drugs"])
        self.assertNotIn(interaction_id("drug-drug", "test_drug", "warfarin"),
                         saved["deleted_interactions"])

    def test_import_revives_tombstoned_id(self):
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.delete_drug("test_drug", cascade=True, actor="t")
        res = self.store.import_records(drugs=[NEW_DRUG], interactions=[],
                                        dry_run=False, actor="t")
        self.assertEqual(res["summary"]["drugs"]["create"], 1)
        self.assertIsNotNone(self.store.kb.get_drug("test_drug"))

    def test_tombstone_suppresses_overlay_record(self):
        """删除语义：覆盖层记录保留在文件中，但被墓碑遮蔽，不出现在知识库里。

        这样数据文件重载后不会「复活」已删除的条目，且删除可审计。
        """
        self.store.create_drug(NEW_DRUG, actor="t")
        self.store.delete_drug("test_drug", cascade=True, actor="t")
        saved = json.loads((self.ws.path / "user_kb.json").read_text(encoding="utf-8"))
        # 记录仍在文件中（便于审计），但被墓碑标记为删除
        self.assertIn("test_drug", [d["id"] for d in saved["drugs"]])
        self.assertIn("test_drug", saved["deleted_drugs"])
        # 知识库中不可见，且重新加载后依然不可见
        self.assertIsNone(self.store.kb.get_drug("test_drug"))
        self.store.reload(force=True)
        self.assertIsNone(self.store.kb.get_drug("test_drug"))


class TestPostOnExistingPair(unittest.TestCase):
    def test_conflict(self):
        ws = TempWorkspace()
        store = KnowledgeStore(data_dir=str(ws.path), db_path=ws.db_path)
        try:
            with self.assertRaises(Conflict):
                store.create_interaction(
                    {"type": "drug-drug", "a": "aspirin", "b": "warfarin",
                     "severity": "mild", "mechanism": "弱",
                     "recommendation": "x"}, actor="t")
            self.assertEqual(store.kb.get_interaction("aspirin", "warfarin")["severity"],
                             "severe")
        finally:
            store.close()
            ws.cleanup()


class TestQueries(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.store = KnowledgeStore(data_dir=str(self.ws.path),
                                    db_path=self.ws.db_path)

    def tearDown(self):
        self.store.close()
        self.ws.cleanup()

    def test_list_drugs_filter_and_paging(self):
        res = self.store.list_drugs(keyword="他汀")
        self.assertTrue(res["total"] >= 3)
        res = self.store.list_drugs(category="抗凝")
        self.assertTrue(all("抗凝" in d["category"] for d in res["items"]))
        page = self.store.list_drugs(limit=5, offset=0)
        self.assertEqual(len(page["items"]), 5)
        self.assertEqual(page["total"], 96)

    def test_list_interactions_filters(self):
        self.assertEqual(
            self.store.list_interactions(mechanism_class="unclassified")["total"], 160)
        self.assertTrue(self.store.list_interactions(severity="contra")["total"] > 0)
        self.assertTrue(self.store.list_interactions(itype="drug_drug")["total"] > 0)

    def test_multi_drug_query(self):
        res = self.store.query_combinations(
            ["aspirin", "warfarin", "辛伐他汀", "不存在的药"])
        self.assertEqual(len(res["resolved"]), 3)
        self.assertEqual(len(res["unresolved"]), 1)
        self.assertEqual(res["unresolved"][0]["reason"], "not_found")
        self.assertTrue(any(p["a"] == "aspirin" and p["b"] == "warfarin"
                            for p in res["pairs"]))
        self.assertEqual(res["max_severity"], "severe")

    def test_multi_drug_query_min_severity(self):
        res = self.store.query_combinations(["aspirin", "warfarin"],
                                            min_severity="contra")
        self.assertEqual(res["count"], 0)

    def test_multi_drug_query_single_drug_warns(self):
        res = self.store.query_combinations(["aspirin"])
        self.assertTrue(res["warnings"])

    def test_multi_drug_query_includes_food_and_disease(self):
        res = self.store.query_combinations(
            ["warfarin"], include=("drug-drug", "drug-food", "drug-disease"))
        types = {p["type"] for p in res["pairs"]}
        self.assertTrue(types & {"drug-food", "drug-disease"}, types)

    def test_categories(self):
        res = self.store.categories()
        self.assertEqual(sum(c["count"] for c in res["items"]), 96)
        with_drugs = self.store.categories(with_drugs=True)
        self.assertTrue(all("drugs" in c for c in with_drugs["items"]))


class TestImportExport(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.store = KnowledgeStore(data_dir=str(self.ws.path),
                                    db_path=self.ws.db_path)

    def tearDown(self):
        self.store.close()
        self.ws.cleanup()

    def test_export_import_is_idempotent(self):
        doc = self.store.export_all("effective")
        self.assertEqual(len(doc["drugs"]), 96)
        self.assertEqual(len(doc["interactions"]), 273)
        dry = self.store.import_records(drugs=doc["drugs"],
                                        interactions=doc["interactions"], dry_run=True)
        self.assertEqual(dry["summary"]["drugs"]["create"], 0)
        self.assertEqual(dry["summary"]["drugs"]["update"], 0)
        self.assertEqual(dry["summary"]["drugs"]["unchanged"], 96)
        self.assertEqual(dry["summary"]["interactions"]["unchanged"], 273)

    def test_dry_run_does_not_write(self):
        """dry_run 不得改变知识库状态，也不得新增覆盖层记录。"""
        rev = self.store.revision
        before = json.loads((self.ws.path / "user_kb.json").read_text(encoding="utf-8"))
        doc = self.store.export_all("effective")
        self.store.import_records(drugs=doc["drugs"], interactions=doc["interactions"],
                                  dry_run=True)
        self.assertEqual(self.store.revision, rev)
        after = json.loads((self.ws.path / "user_kb.json").read_text(encoding="utf-8"))
        self.assertEqual(before, after)
        self.assertFalse(list(self.ws.path.glob(".user_kb_*")))

    def test_batch_can_add_drug_and_its_interaction_together(self):
        """同一批次内新增药品 + 引用该药品的相互作用必须一起成功。"""
        res = self.store.import_records(
            drugs=[{"id": "batch_drug", "name": "批量药", "category": "测试"}],
            interactions=[{"type": "drug-drug", "a": "batch_drug", "b": "warfarin",
                           "severity": "severe", "mechanism": "m", "recommendation": "r"}],
            dry_run=False, actor="t")
        self.assertEqual(res["summary"]["drugs"]["create"], 1)
        self.assertEqual(res["summary"]["interactions"]["create"], 1)
        self.assertEqual(res["summary"]["interactions"]["error"], 0)
        self.assertIsNotNone(self.store.kb.get_interaction("batch_drug", "warfarin"))

    def test_invalid_records_reported_not_fatal(self):
        res = self.store.import_records(
            drugs=[{"id": "bad id", "name": "x"}, {"id": "ok1", "name": "好的"}],
            interactions=[], dry_run=True)
        self.assertEqual(res["summary"]["drugs"]["error"], 1)
        self.assertEqual(res["summary"]["drugs"]["create"], 1)
        self.assertTrue(res["errors"])

    def test_duplicate_within_batch_rejected(self):
        res = self.store.import_records(
            drugs=[{"id": "dup1", "name": "a"}, {"id": "dup1", "name": "b"}],
            interactions=[], dry_run=True)
        self.assertEqual(res["summary"]["drugs"]["error"], 1)
        self.assertEqual(res["summary"]["drugs"]["create"], 1)

    def test_invalid_mode(self):
        with self.assertRaises(InvalidRecord):
            self.store.import_records(mode="nonsense", dry_run=True)

    def test_resync_removes_rows_absent_from_json(self):
        db = MedSafeDB(self.ws.db_path)
        db.upsert_drug({"id": "stale_drug", "name": "过时药"}, actor="t")
        db.close()
        result = self.store.resync_db(actor="t")
        self.assertIn("stale_drug", result["removed"]["drugs"])
        db = MedSafeDB(self.ws.db_path)
        self.assertIsNone(db.get_drug("stale_drug"))
        self.assertEqual(db.count_drugs(), 96)
        db.close()

    def test_purge_orphans(self):
        db = MedSafeDB(self.ws.db_path)
        db.upsert_interaction({"type": "drug-drug", "a": "ghost", "b": "ghost2",
                               "severity": "mild", "mechanism": "m",
                               "recommendation": "r"}, actor="t")
        db.close()
        res = self.store.purge_orphans()
        self.assertEqual(res["removed"], 1)


class TestConcurrency(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()
        self.store = KnowledgeStore(data_dir=str(self.ws.path),
                                    db_path=self.ws.db_path)

    def tearDown(self):
        self.store.close()
        self.ws.cleanup()

    def test_concurrent_writes_lose_nothing(self):
        n = 16
        errors = []

        def worker(i):
            try:
                self.store.create_drug(
                    {"id": f"conc_{i}", "name": f"并发{i}", "category": "测试"}, actor=f"t{i}")
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertFalse(errors, errors[:3])
        for i in range(n):
            self.assertIsNotNone(self.store.kb.get_drug(f"conc_{i}"))
        saved = json.loads((self.ws.path / "user_kb.json").read_text(encoding="utf-8"))
        self.assertEqual(sum(1 for d in saved["drugs"] if d["id"].startswith("conc_")), n)
        self.assertEqual(self.store.revision, saved["revision"])

    def test_readers_never_see_partial_state(self):
        """读者取快照期间，药品数不得下降、既有药不得消失。"""
        stop = threading.Event()
        bad = []

        def reader():
            while not stop.is_set():
                kb = self.store.kb
                try:
                    if kb.drug_count() < 96:
                        bad.append(f"count={kb.drug_count()}")
                    for did in ("aspirin", "warfarin", "simvastatin"):
                        if kb.get_drug(did) is None:
                            bad.append(f"missing {did}")
                except Exception as exc:  # noqa: BLE001
                    bad.append(repr(exc))

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        for i in range(30):
            self.store.create_drug({"id": f"rt_{i}", "name": f"读并发{i}"}, actor="rt")
        stop.set()
        t.join(5)
        self.assertFalse(bad, bad[:3])


if __name__ == "__main__":
    unittest.main()