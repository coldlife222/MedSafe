# -*- coding: utf-8 -*-
"""单元测试：core/data_loader.py 分层加载。

核心是**回归守卫**：断言「取更严」去重语义不被破坏。
基础库与扩充库存在 11 对药对碰撞，若把合并规则改成「后者覆盖」，
地尔硫䓬+辛伐他汀会从「严重」降级为「中等」，造成审查漏报。
"""

from __future__ import annotations

import json
import unittest

from core.data_loader import (DEFAULT_LAYERS, USER_LAYER, KnowledgeBase,
                              load_documents, load_knowledge_base)
from core.schema import interaction_id

from .support import REAL_DATA, TempWorkspace


class TestRealDataRegression(unittest.TestCase):
    """在真实数据上做回归守卫（只读）。"""

    @classmethod
    def setUpClass(cls):
        cls.kb = load_knowledge_base(str(REAL_DATA))

    def test_counts(self):
        self.assertEqual(self.kb.drug_count(), 96)
        self.assertEqual(self.kb.interaction_count(), 273)
        self.assertEqual(len(self.kb.all_interactions()), 284)

    def test_dedup_keeps_stricter_severity(self):
        """11 对碰撞必须保留更严的一条，不能被后加载的较弱规则覆盖。"""
        it = self.kb.get_interaction("diltiazem", "simvastatin")
        self.assertIsNotNone(it)
        self.assertEqual(it["severity"], "severe")
        it2 = self.kb.get_interaction("aspirin", "rivaroxaban")
        self.assertEqual(it2["severity"], "severe")

    def test_every_pair_matches_manual_dedup(self):
        """把「取更严」规则手工重算一遍，逐对比对。"""
        rank = {"contra": 4, "severe": 3, "moderate": 2, "mild": 1, "info": 0}
        winners = {}
        for r in self.kb.all_interactions():
            key = (r["type"], tuple(sorted((r["a"], r["b"]))))
            cur = winners.get(key)
            if cur is None or rank.get(r["severity"], 0) > rank.get(cur["severity"], 0):
                winners[key] = r
        self.assertEqual(len(winners), self.kb.interaction_count())
        for key, rec in winners.items():
            self.assertEqual(self.kb._inter_index[key]["severity"], rec["severity"], key)

    def test_collision_count(self):
        self.assertEqual(len(self.kb.all_interactions()) - self.kb.interaction_count(), 11)

    def test_all_interactions_is_public(self):
        self.assertIsInstance(self.kb.all_interactions(), list)
        self.assertEqual(len(self.kb.effective_interactions()), 273)


class TestLayering(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace()

    def tearDown(self):
        self.ws.cleanup()

    def _write_layer(self, doc):
        (self.ws.path / USER_LAYER).write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def test_missing_user_layer_has_no_effect(self):
        # 工作区默认复制了含真实 user_kb.json 的数据；这里显式移除该层，
        # 验证「没有覆盖层」时行为与旧版完全一致。
        (self.ws.path / USER_LAYER).unlink()
        drugs, inters, meta = load_documents(str(self.ws.path))
        self.assertEqual(meta["revision"], 0)
        self.assertNotIn(USER_LAYER, meta["layers"])
        self.assertEqual(len(drugs), 76)

    def test_new_drug_and_interaction_take_effect(self):
        self._write_layer({
            "revision": 5,
            "drugs": [{"id": "layered_drug", "name": "分层测试药",
                       "aliases": ["分层别名"], "category": "测试"}],
            "interactions": [{"type": "drug_drug", "a": "layered_drug", "b": "warfarin",
                              "severity": "severe", "mechanism": "m",
                              "recommendation": "r"}],
        })
        kb = load_knowledge_base(str(self.ws.path))
        self.assertIsNotNone(kb.get_drug("layered_drug"))
        self.assertEqual(kb.match_drug("分层别名"), "layered_drug")
        self.assertIsNotNone(kb.get_interaction("layered_drug", "warfarin"))
        _, _, meta = load_documents(str(self.ws.path))
        self.assertEqual(meta["revision"], 5)

    def test_override_replaces_effective_rule(self):
        self._write_layer({
            "drugs": [],
            "interactions": [{"type": "drug-drug", "a": "diltiazem", "b": "simvastatin",
                              "severity": "mild", "mechanism": "覆盖",
                              "recommendation": "覆盖", "_override": True}],
        })
        kb = load_knowledge_base(str(self.ws.path))
        self.assertEqual(kb.get_interaction("diltiazem", "simvastatin")["severity"], "mild")
        dup = [r for r in kb.all_interactions()
               if {r["a"], r["b"]} == {"diltiazem", "simvastatin"}]
        self.assertEqual(len(dup), 1, "覆盖后不应残留重复记录")

    def test_weaker_rule_without_override_cannot_downgrade(self):
        self._write_layer({
            "drugs": [],
            "interactions": [{"type": "drug-drug", "a": "aspirin", "b": "warfarin",
                              "severity": "mild", "mechanism": "弱规则",
                              "recommendation": "x"}],
        })
        kb = load_knowledge_base(str(self.ws.path))
        self.assertEqual(kb.get_interaction("aspirin", "warfarin")["severity"], "severe")

    def test_tombstones(self):
        self._write_layer({
            "drugs": [], "interactions": [],
            "deleted_drugs": ["gabapentin"],
            "deleted_interactions": [interaction_id("drug-drug", "aspirin", "ibuprofen")],
        })
        kb = load_knowledge_base(str(self.ws.path))
        self.assertIsNone(kb.get_drug("gabapentin"))
        self.assertIsNone(kb.get_interaction("aspirin", "ibuprofen"))

    def test_tolerates_missing_base_files(self):
        (self.ws.path / "drugs.json").unlink()
        (self.ws.path / "interactions.json").unlink()
        kb = load_knowledge_base(str(self.ws.path))
        # 仅剩 extra_drugs.json(14) + user_kb.json(20)
        self.assertEqual(kb.drug_count(), 34)

    def test_layer_order_puts_user_layer_last(self):
        self.assertEqual(DEFAULT_LAYERS[-1], USER_LAYER)


class TestKnowledgeBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kb = load_knowledge_base(str(REAL_DATA))

    def test_match_by_name_alias_english_brand(self):
        self.assertEqual(self.kb.match_drug("阿司匹林"), "aspirin")
        self.assertEqual(self.kb.match_drug("拜阿司匹灵"), "aspirin")
        self.assertEqual(self.kb.match_drug("Aspirin"), "aspirin")

    def test_effective_interaction_lookup(self):
        rec = self.kb.effective_interaction("drug-drug", "warfarin", "aspirin")
        self.assertIsNotNone(rec)
        self.assertIsNone(self.kb.effective_interaction("drug-drug", "aspirin", "nope"))

    def test_search_and_category(self):
        self.assertTrue(self.kb.search_drugs("他汀"))
        self.assertTrue(self.kb.search_drugs_by_category("他汀"))
        self.assertFalse(self.kb.search_drugs(""))

    def test_drug_interactions_covers_both_sides(self):
        both = self.kb.get_drug_interactions("warfarin")
        self.assertTrue(any(r["a"] == "warfarin" for r in both))
        self.assertTrue(any(r["b"] == "warfarin" for r in both))


if __name__ == "__main__":
    unittest.main()