"""本地知识库加载与药品名称匹配。

负责读取 data/ 下的 JSON，构建可检索的药品索引，并提供
对用户输入原始药名的模糊/别名匹配能力。整个过程不访问网络。
"""

from __future__ import annotations

import json
import os
import sys
from typing import Dict, List, Optional

from .schema import interaction_id, normalize_type


def _default_data_dir() -> str:
    """推断知识库目录。

    源码运行就是 ``medsafe/data``；PyInstaller 冻结后 ``__file__`` 位于临时解压目录，
    直接据此拼路径会让桌面端读内置副本、而 Web 端读写 exe 旁的目录，两边数据不一致。
    因此冻结时优先用 ``AppConfig`` 的目录（exe 旁，可写）；该目录尚未释放时
    退回包内副本，保证首次启动至少能审查。
    """
    if getattr(sys, "frozen", False):
        try:
            from .config import AppConfig

            target = AppConfig().knowledge_base_dir
            if os.path.isdir(target):
                return target
            bundled = os.path.join(getattr(sys, "_MEIPASS", ""), "data")
            if os.path.isdir(bundled):
                return bundled
            return target
        except Exception:  # 配置异常不应让知识库直接不可用
            pass
    return os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")


_DATA_DIR = _default_data_dir()

# 知识库分层加载顺序：基础库（drugs/interactions.json）之后依次叠加下列文件。
# user_kb.json 必须位于最后，它承载本机经 API 维护的增量、覆盖与删除墓碑。
USER_LAYER = "user_kb.json"
DEFAULT_LAYERS = ("extra_drugs.json", "extra_interactions.json", USER_LAYER)


class DrugRecord:
    """包装单条药品记录，提供便捷访问。"""

    def __init__(self, data: dict):
        self.data = data

    def __getattr__(self, item):
        # 直接透传 data 中的字段
        try:
            return self.data[item]
        except KeyError:
            raise AttributeError(item)

    @property
    def id(self) -> str:
        return self.data["id"]

    @property
    def name(self) -> str:
        return self.data["name"]


class KnowledgeBase:
    """本地药品与相互作用知识库。"""

    def __init__(self, drugs: List[dict], interactions: List[dict]):
        self._drugs: Dict[str, dict] = {d["id"]: d for d in drugs}
        self._interactions = interactions
        self._index: Dict[str, str] = {}
        for d in drugs:
            self._index[d["name"].strip().lower()] = d["id"]
            for alias in d.get("aliases", []):
                self._index[str(alias).strip().lower()] = d["id"]
            en = d.get("english")
            if en:
                self._index[str(en).strip().lower()] = d["id"]
            for brand in d.get("brand_names", []) or []:
                self._index[str(brand).strip().lower()] = d["id"]
        # 规范相互作用类型字段为连字符写法（drug-drug / drug-food / drug-disease），
        # 与 get_interaction 及 DB 层保持一致，避免「下划线/连字符」不一致导致
        # 药物-药物相互作用在审查中完全查不到的致命回归。
        for it in interactions:
            it["type"] = str(it.get("type") or "drug-drug").replace("_", "-")
        # 相互作用索引：key 为 (类型, 排序后的(a,b))。
        # 同一对药物出现多条规则时，保留严重度更重(更谨慎)的一条，
        # 避免「严重」被后加载的「中等」覆盖导致审查漏报。
        self._inter_index: Dict[tuple, dict] = {}
        for it in interactions:
            key = (it.get("type"), tuple(sorted((it.get("a"), it.get("b")))))
            existing = self._inter_index.get(key)
            if existing is None or self._sev_rank(it) > self._sev_rank(existing):
                self._inter_index[key] = it

    def get_drug(self, drug_id: str) -> Optional[dict]:
        return self._drugs.get(drug_id)

    @staticmethod
    def _sev_rank(it: dict) -> int:
        _R = {"contra": 4, "severe": 3, "moderate": 2, "mild": 1, "info": 0}
        return _R.get(str(it.get("severity", "")).lower(), 0)

    def all_drugs(self) -> List[dict]:
        return list(self._drugs.values())

    def drug_count(self) -> int:
        return len(self._drugs)

    def match_drug(self, raw_name: str) -> Optional[str]:
        """将用户输入的药名解析为知识库药品 id。"""
        if not raw_name:
            return None
        key = raw_name.strip().lower()
        # 精确匹配（含别名/英文名）
        if key in self._index:
            return self._index[key]
        # 包含匹配：用户输入可能是 "阿莫西林 0.5g" 之类
        for token, did in self._index.items():
            if token and (token in key or key in token):
                return did
        return None

    def get_interaction(self, id_a: str, id_b: str) -> Optional[dict]:
        return self._inter_index.get(("drug-drug", tuple(sorted((id_a, id_b)))))

    def interaction_count(self) -> int:
        return len(self._inter_index)

    # ---------------- 检索/查询（要求3：按药名/类别/相互作用等级检索） ----------------
    def search_drugs(self, keyword: str) -> List[dict]:
        """按名称/别名/商品名/英文名/类别模糊检索药品。"""
        kw = (keyword or "").strip().lower()
        if not kw:
            return []
        out = []
        for d in self._drugs.values():
            hay = " ".join(
                [
                    d.get("name", ""),
                    d.get("english", ""),
                    d.get("category", ""),
                    " ".join(d.get("aliases", []) or []),
                    " ".join(d.get("brand_names", []) or []),
                ]
            ).lower()
            if kw in hay:
                out.append(d)
        return out

    def search_drugs_by_category(self, category_keyword: str) -> List[dict]:
        """按药理类别（子串）检索药品。"""
        cat = (category_keyword or "").strip().lower()
        if not cat:
            return []
        return [d for d in self._drugs.values() if cat in d.get("category", "").lower()]

    def get_interactions_by_severity(self, severity: str) -> List[dict]:
        """按相互作用等级检索规则（severity 取 contra/severe/moderate/mild）。"""
        return [it for it in self._interactions if it.get("severity") == severity]

    def get_interactions_by_type(self, itype: str) -> List[dict]:
        """按相互作用类型检索（drug_drug / drug_food / drug_disease，支持下划线写法）。"""
        norm = str(itype or "").replace("_", "-")
        return [it for it in self._interactions if it.get("type") == norm]

    def all_interactions(self) -> List[dict]:
        """返回全部原始相互作用规则（含同一药对的多条规则，未去重）。

        ``/api/kb?mode=all`` 展示的卡片数依赖本方法，改动会影响前端计数。
        """
        return list(self._interactions)

    def effective_interactions(self) -> List[dict]:
        """返回「取更严」去重后实际参与审查的规则（每对药对仅一条）。"""
        return list(self._inter_index.values())

    def effective_interaction(self, itype: str, a: str, b: str) -> Optional[dict]:
        """按 (类型, 药对) 取生效规则（经「取更严」去重后的那一条）。"""
        key = (normalize_type(itype), tuple(sorted((str(a), str(b)))))
        return self._inter_index.get(key)

    def get_drug_interactions(self, drug_id: str) -> List[dict]:
        """返回该药参与的全部药物-药物相互作用规则（两侧都能命中）。"""
        return [
            it
            for it in self._interactions
            if it.get("type") == "drug-drug"
            and (it.get("a") == drug_id or it.get("b") == drug_id)
        ]

    def get_drug_food_interactions(self, drug_id: str) -> List[dict]:
        """返回该药的药物-食物相互作用规则。"""
        return [
            it
            for it in self._interactions
            if it.get("type") == "drug-food" and it.get("a") == drug_id
        ]

    def get_drug_disease_interactions(self, drug_id: str) -> List[dict]:
        """返回该药的药物-疾病相互作用规则。"""
        return [
            it
            for it in self._interactions
            if it.get("type") == "drug-disease" and it.get("a") == drug_id
        ]


def _read_json(path: str) -> Optional[dict]:
    """读取 JSON 文件；不存在或内容非法时返回 None（容忍缺层）。"""
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def load_documents(data_dir: str = _DATA_DIR,
                   layer_files=DEFAULT_LAYERS, preloaded: Optional[dict] = None) -> tuple:
    """分层加载知识库文档。

    加载顺序：

    1. 基础库 ``drugs.json`` / ``interactions.json``；
    2. 依次叠加 ``layer_files`` 中的覆盖层文件，其中 ``user_kb.json``
       承载本机经 API 维护的增量、覆盖（``_override``）与删除墓碑。

    覆盖与删除作用于**原始记录列表**，因此不会改变既有「取更严」去重语义：
    未标记 ``_override`` 的新增规则仍与既有规则一同参与取严比较。

    Args:
        data_dir: 知识库目录。
        layer_files: 叠加的层文件名（按顺序）。
        preloaded: 可选的 ``{文件名: 已解析文档}`` 缓存。基础库与 extra 层
            在运行期不会变化，热重载时复用缓存可省去重复的磁盘读与 JSON
            解析（约 2ms/次），仅 ``user_kb.json`` 需要重新读取。

    Returns:
        ``(drugs, interactions, meta)``；meta 含 revision / layers /
        墓碑列表，供持久化层与统计接口使用。
    """
    def _doc(name: str) -> Optional[dict]:
        if preloaded is not None and name in preloaded and name != USER_LAYER:
            return preloaded[name]
        return _read_json(os.path.join(data_dir, name))

    drugs_doc = _doc("drugs.json") or {}
    inter_doc = _doc("interactions.json") or {}

    drugs: List[dict] = list(drugs_doc.get("drugs", []))
    interactions: List[dict] = list(inter_doc.get("interactions", []))

    meta = {
        "revision": 0,
        "layers": [],
        "overrides": 0,
        "deleted_drugs": [],
        "deleted_interactions": [],
    }

    for name in layer_files:
        doc = _doc(name)
        if doc is None:
            continue
        meta["layers"].append(name)
        is_user_layer = name == USER_LAYER
        if is_user_layer:
            meta["revision"] = int(doc.get("revision") or 0)
            meta["deleted_drugs"] = [str(x) for x in (doc.get("deleted_drugs") or [])]
            meta["deleted_interactions"] = [
                str(x) for x in (doc.get("deleted_interactions") or [])
            ]

        for d in doc.get("drugs", []) or []:
            if is_user_layer and d.get("_override"):
                # 覆盖：先摘掉同 id 的既有记录，再追加，保证用户版本唯一存在
                meta["overrides"] += 1
                did = d.get("id")
                drugs = [x for x in drugs if x.get("id") != did]
            drugs.append(d)

        for it in doc.get("interactions", []) or []:
            if is_user_layer and it.get("_override"):
                meta["overrides"] += 1
                key = (normalize_type(it.get("type")), tuple(sorted(
                    (str(it.get("a")), str(it.get("b"))))))
                interactions = [
                    x for x in interactions
                    if (normalize_type(x.get("type")),
                        tuple(sorted((str(x.get("a")), str(x.get("b")))))) != key
                ]
            interactions.append(it)

    # 应用墓碑：删除被显式标记删除的药品与相互作用
    if meta["deleted_drugs"]:
        dead = set(meta["deleted_drugs"])
        drugs = [d for d in drugs if d.get("id") not in dead]
    if meta["deleted_interactions"]:
        dead_i = set(meta["deleted_interactions"])
        interactions = [
            it for it in interactions
            if interaction_id(it.get("type"), it.get("a"), it.get("b")) not in dead_i
        ]

    return drugs, interactions, meta


def load_knowledge_base(data_dir: str = _DATA_DIR,
                        layer_files=DEFAULT_LAYERS) -> KnowledgeBase:
    """从 data 目录加载药品与相互作用库。

    依次加载：drugs.json / interactions.json（基础库），
    extra_drugs.json / extra_interactions.json（自主采集扩充库），
    以及 user_kb.json（本机 API 维护层）。

    保证引擎使用的知识库与数据库（由 ETL 导入同一批文件）保持一致，
    避免「扩充数据只进了数据库、审查引擎读不到」的致命漂移。
    """
    drugs, interactions, _meta = load_documents(data_dir, layer_files)
    return KnowledgeBase(drugs, interactions)
