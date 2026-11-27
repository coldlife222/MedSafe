# -*- coding: utf-8 -*-
"""知识库写穿编排层。

把「本机经 API 维护的知识库改动」一致地落到三个位置：

1. **JSON 主本**——写入 ``data/user_kb.json``（覆盖层），采用临时文件 +
   ``os.replace`` 原子替换；
2. **SQLite 镜像**——经 ``MedSafeDB.upsert_*`` / ``delete_*`` 落库，
   保留内容哈希与 ``audit_log`` 审计链；
3. **内存知识库**——整体换掉 ``KnowledgeBase`` 引用，使新数据立刻参与审查。

并发模型：写入由单把可重入锁串行化；读取无需加锁——请求取一次
``store.kb`` 快照后整段使用，因此不存在「药名用旧版匹配、规则用新版审查」
的半更新状态。

仅依赖标准库。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from core.config import AppConfig
from core.data_loader import (DEFAULT_LAYERS, USER_LAYER, KnowledgeBase,
                              _read_json, load_documents)
from core.schema import (interaction_id, normalize_drug, normalize_interaction,
                         normalize_paging, normalize_type)

OVERLAY_DESCRIPTION = "本机经 API 维护的知识库增量、覆盖与删除墓碑"


# ---------------------------------------------------------------------- #
# 异常
# ---------------------------------------------------------------------- #
class StoreError(Exception):
    """写穿过程中的通用错误。"""


class InvalidRecord(StoreError):
    """记录未通过校验 → HTTP 400。"""

    def __init__(self, message: str, details: Optional[List[dict]] = None):
        super().__init__(message)
        self.details = details or []


class NotFound(StoreError):
    """资源不存在 → HTTP 404。"""


class Conflict(StoreError):
    """与既有状态冲突（主键重复 / 存在引用） → HTTP 409。"""

    def __init__(self, message: str, details: Optional[List[dict]] = None):
        super().__init__(message)
        self.details = details or []


class StoreUnavailable(StoreError):
    """数据目录不可写 → HTTP 503。"""


# ---------------------------------------------------------------------- #
# 文件级原子写（Windows 需要重试退避）
# ---------------------------------------------------------------------- #
def _retry(fn, attempts: int = 8, delay: float = 0.03):
    """对文件操作做指数退避重试。

    Windows 上 ``os.replace`` 与并发 ``open()`` 之间存在共享冲突，
    双方都可能抛 ``PermissionError``；实测纯原子写方案下必现偶发失败，
    因此读写两侧都要带重试。
    """
    last = None
    for i in range(attempts):
        try:
            return fn()
        except (PermissionError, OSError) as exc:  # ERROR_ACCESS_DENIED / 共享冲突
            last = exc
            time.sleep(delay * (i + 1))
    raise last  # type: ignore[misc]


def _read_json_retry(path: str) -> Optional[dict]:
    if not os.path.exists(path):
        return None
    try:
        return _retry(lambda: _load(path))
    except (json.JSONDecodeError, OSError):
        return None


def _load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _atomic_write_json(path: str, doc: dict) -> None:
    """临时文件 + os.replace 原子替换，避免读者看到半截文件。"""
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".user_kb_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _comparable(record: Optional[dict]) -> str:
    """内容比较用的规范化表示。

    剔除覆盖标记与时间戳等易变字段，并把值为 ``None`` 的字段视同缺失
    ——既有知识库中 ``allergy_class`` 等字段常为 ``null``，校验层按
    「未提供」处理后会省略该键，若不在此处对齐，「导出→导入」永远无法
    判定为 unchanged，导入幂等性就不成立。
    """
    if not record:
        return ""
    skip = {"_override", "collected_at", "updated_at", "content_hash"}
    return json.dumps({k: v for k, v in record.items() if k not in skip and v is not None},
                      ensure_ascii=False, sort_keys=True, default=str)


class _BatchKBView:
    """把同批次内新增的药品并入查询视图。

    批量导入常在同一个请求里既要新增药品、又要新增引用这些药品的相互作用。
    若相互作用仍按导入前的快照校验，引用同批次新药必然被判为「药品不存在」，
    因此这里叠一层只看 ``get_drug`` 的适配视图。
    """

    def __init__(self, kb, batch_drugs: Dict[str, dict]):
        self._kb = kb
        self._batch = batch_drugs

    def get_drug(self, drug_id: str) -> Optional[dict]:
        return self._batch.get(drug_id) or self._kb.get_drug(drug_id)


# ---------------------------------------------------------------------- #
# 写穿存储
# ---------------------------------------------------------------------- #
class KnowledgeStore:
    """知识库写穿编排：JSON 主本 → SQLite 镜像 → 内存快照热重载。"""

    def __init__(self, data_dir: Optional[str] = None,
                 db_path: Optional[str] = None,
                 layer_files=DEFAULT_LAYERS):
        cfg = AppConfig.load()
        # 冻结打包下必须用 AppConfig（指向 exe 旁目录），不能用 data_loader._DATA_DIR
        # ——后者指向临时解压目录，写入会在退出时随临时目录丢失。
        self._data_dir = data_dir or cfg.knowledge_base_dir
        self._db_path = db_path or cfg.db_path
        self._layer_files = tuple(layer_files)
        self._overlay_path = os.path.join(self._data_dir, USER_LAYER)
        self._lock = threading.RLock()
        self._kb: KnowledgeBase = None  # type: ignore[assignment]
        self._meta: dict = {}
        self._writable: Optional[bool] = None
        self._layer_cache: Optional[dict] = None
        self._mirror_db = None
        self._db_ready = False
        self.started_at = time.time()
        self.reload()

    # ---------------- 只读快照 ----------------
    @property
    def kb(self) -> KnowledgeBase:
        """当前知识库快照。请求应只取一次并整段复用。"""
        return self._kb

    @property
    def revision(self) -> int:
        return int(self._meta.get("revision") or 0)

    @property
    def data_dir(self) -> str:
        return self._data_dir

    def reload(self, force: bool = False) -> KnowledgeBase:
        """重新加载并原子换掉内存快照。

        Args:
            force: 为 True 时重新读取全部层文件（用于 ``/admin/reload``，
                以便拾取外部对手改的 JSON）；为 False 时复用基础层缓存，
                只重读会变的覆盖层——写穿路径每次都要重载，这项优化把
                约 2ms 的重复磁盘读与 JSON 解析省掉。
        """
        if force or self._layer_cache is None:
            self._layer_cache = {}
            for name in ("drugs.json", "interactions.json") + tuple(self._layer_files):
                if name == USER_LAYER:
                    continue  # 覆盖层每次都要重读，不进缓存
                doc = _read_json(os.path.join(self._data_dir, name))
                if doc is not None:
                    self._layer_cache[name] = doc
        drugs, interactions, meta = load_documents(
            self._data_dir, self._layer_files, preloaded=self._layer_cache)
        self._kb = KnowledgeBase(drugs, interactions)
        self._meta = meta
        return self._kb

    def stats(self) -> dict:
        return {
            "revision": self.revision,
            "kb": {
                "drugs": self._kb.drug_count(),
                "interactions": self._kb.interaction_count(),
                "raw_interactions": len(self._kb.all_interactions()),
            },
            "data_dir": self._data_dir,
            "layers": self._meta.get("layers", []),
            "writable": self.is_writable(),
            "overrides": self._meta.get("overrides", 0),
            "deleted": {
                "drugs": len(self._meta.get("deleted_drugs", [])),
                "interactions": len(self._meta.get("deleted_interactions", [])),
            },
        }

    def is_writable(self) -> bool:
        """检测数据目录可写性（结果缓存）。不可写时写接口应返回 503。"""
        if self._writable is None:
            try:
                os.makedirs(self._data_dir, exist_ok=True)
                probe = os.path.join(self._data_dir, ".write_probe")
                with open(probe, "w", encoding="utf-8") as fh:
                    fh.write("")
                os.unlink(probe)
                self._writable = True
            except OSError:
                self._writable = False
        return bool(self._writable)

    # ---------------- 覆盖层读写 ----------------
    def _read_overlay(self) -> dict:
        doc = _read_json_retry(self._overlay_path)
        if not isinstance(doc, dict):
            doc = {
                "version": "1.0",
                "description": OVERLAY_DESCRIPTION,
                "revision": 0,
                "updated": date.today().isoformat(),
                "drugs": [],
                "interactions": [],
                "deleted_drugs": [],
                "deleted_interactions": [],
                "audit": [],
            }
        for key in ("drugs", "interactions", "deleted_drugs",
                    "deleted_interactions", "audit"):
            if not isinstance(doc.get(key), list):
                doc[key] = []
        return doc

    def _require_writable(self) -> None:
        if not self.is_writable():
            raise StoreUnavailable(f"知识库目录不可写，写接口已禁用：{self._data_dir}")

    def _commit(self, mutate, actor: str, touched_drugs, touched_keys) -> dict:
        """在单把锁内完成：改覆盖层 → 原子落盘 → 热重载 → 镜像 SQLite。"""
        with self._lock:
            self._require_writable()
            doc = self._read_overlay()
            mutate(doc)
            doc["revision"] = int(doc.get("revision") or 0) + 1
            doc["updated"] = date.today().isoformat()
            _retry(lambda: _atomic_write_json(self._overlay_path, doc))
            # 必须先热重载再镜像：镜像要写的是「取更严」后的生效版本，
            # 若在重载前执行，新记录在旧快照里查不到，会被误判为删除。
            self.reload()
            db_result = self._mirror(touched_drugs, touched_keys, actor)
            return {"revision": self.revision, "db": db_result}

    def _open_db(self):
        """返回镜像数据库连接（惰性建立，全生命周期复用）。

        写路径由 ``self._lock`` 串行化，因此这里可以安全地持有一条长连接：
        sqlite3 默认禁止跨线程使用连接，故显式 ``check_same_thread=False``
        并保证**所有**使用点都持锁（_commit / resync_db / purge_orphans）。
        复用连接省去每次约 1.4ms 的构造与建表开销。
        """
        from db import MedSafeDB

        if self._mirror_db is None:
            self._mirror_db = MedSafeDB(self._db_path, initialize=not self._db_ready,
                                        check_same_thread=False)
            self._db_ready = True
        return self._mirror_db

    def close(self):
        """关闭镜像连接（测试与进程退出时调用）。"""
        if self._mirror_db is not None:
            try:
                self._mirror_db.close()
            finally:
                self._mirror_db = None

    # ---------------- SQLite 镜像 ----------------
    def _mirror(self, drug_ids, inter_keys, actor: str) -> dict:
        """只镜像本次受影响的记录（KB 的生效版本），保持 DB 与 KB 一致。"""
        out = {"drugs": [], "interactions": []}
        db = self._open_db()
        for did in drug_ids:
            rec = self._kb.get_drug(did)
            if rec is None:
                db.delete_drug(did, actor=actor)
                out["drugs"].append({"id": did, "action": "deleted"})
            else:
                action = db.upsert_drug(rec, actor=actor)
                out["drugs"].append({"id": did, "action": action})
        for key in inter_keys:
            iid = self._key_to_id(key)
            rec = self._effective_for_key(key)
            if rec is None:
                db.delete_interaction(iid, actor=actor)
                out["interactions"].append({"id": iid, "action": "deleted"})
            else:
                action = db.upsert_interaction(rec, actor=actor)
                out["interactions"].append({"id": iid, "action": action})
        return out

    def resync_db(self, actor: str = "api") -> dict:
        """以 JSON 主本为准全量镜像到 SQLite，并清除 JSON 中已不存在的孤儿行。"""
        counts = {"drugs": {"inserted": 0, "updated": 0, "unchanged": 0},
                  "interactions": {"inserted": 0, "updated": 0, "unchanged": 0},
                  "removed": {"drugs": [], "interactions": []}}
        with self._lock:
            db = self._open_db()
            alive_drugs, alive_keys = set(), set()
            for d in self._kb.all_drugs():
                alive_drugs.add(d["id"])
                counts["drugs"][db.upsert_drug(d, actor=actor)] += 1
            for it in self._kb.effective_interactions():
                key = (normalize_type(it.get("type")),
                       tuple(sorted((str(it.get("a")), str(it.get("b"))))))
                alive_keys.add(key)
                counts["interactions"][db.upsert_interaction(it, actor=actor)] += 1

            for row in db.all_drugs():
                if row["drug_id"] not in alive_drugs:
                    db.delete_drug(row["drug_id"], actor=actor)
                    counts["removed"]["drugs"].append(row["drug_id"])
            for row in db.all_interactions():
                key = (normalize_type(row["type"]),
                       tuple(sorted((str(row["subject_a"]), str(row["subject_b"])))))
                if key not in alive_keys:
                    db.delete_interaction(row["interaction_id"], actor=actor)
                    counts["removed"]["interactions"].append(row["interaction_id"])
        return counts

    def purge_orphans(self, actor: str = "cleanup") -> dict:
        """清除指向不存在药品的悬空相互作用行（数据清理用）。"""
        with self._lock:
            db = self._open_db()
            orphans = db.orphan_interactions()
            for iid in orphans:
                db.delete_interaction(iid, actor=actor)
            return {"removed": len(orphans), "ids": orphans}

    # ---------------- 药品 CRUD ----------------
    def list_drugs(self, keyword: Optional[str] = None, category: Optional[str] = None,
                   limit: int = 50, offset: int = 0) -> dict:
        items = self._kb.all_drugs()
        if keyword:
            kw = keyword.strip().lower()
            items = [d for d in items if kw in self._drug_haystack(d)]
        if category:
            cat = category.strip().lower()
            items = [d for d in items if cat in str(d.get("category") or "").lower()]
        items = sorted(items, key=lambda d: (str(d.get("name") or ""), str(d.get("id") or "")))
        total = len(items)
        return {"total": total, "limit": limit, "offset": offset,
                "items": items[offset:offset + limit]}

    @staticmethod
    def _drug_haystack(drug: dict) -> str:
        return " ".join([
            str(drug.get("name") or ""), str(drug.get("english") or ""),
            str(drug.get("category") or ""), str(drug.get("class_detail") or ""),
            " ".join(drug.get("aliases") or []),
            " ".join(drug.get("brand_names") or []),
        ]).lower()

    def get_drug(self, drug_id: str) -> Optional[dict]:
        return self._kb.get_drug(drug_id)

    def drug_interactions(self, drug_id: str) -> List[dict]:
        """该药参与的全部相互作用（药物-药物两侧都算）。"""
        out = []
        for it in self._kb.all_interactions():
            if it.get("type") == "drug-drug":
                hit = drug_id in (it.get("a"), it.get("b"))
            else:
                hit = it.get("a") == drug_id
            if hit:
                out.append(it)
        return out

    def _references(self, drug_id: str) -> List[str]:
        return sorted({interaction_id(it.get("type"), it.get("a"), it.get("b"))
                       for it in self.drug_interactions(drug_id)})

    def create_drug(self, payload: dict, actor: str = "api") -> dict:
        record, errors, warnings = normalize_drug(payload)
        if errors:
            raise InvalidRecord("validation failed", errors)
        if self._kb.get_drug(record["id"]) is not None:
            raise Conflict(f"药品 id 已存在：{record['id']}",
                           [{"field": "id", "code": "duplicate"}])
        record.setdefault("updated", date.today().isoformat())

        def mutate(doc):
            # 复活：若该 id 曾被删除（留有墓碑），重新创建即视为撤销删除。
            # 否则墓碑会在重载时立刻把新记录再次抹掉，使该 id 永久不可用。
            if record["id"] in doc["deleted_drugs"]:
                doc["deleted_drugs"] = [x for x in doc["deleted_drugs"]
                                        if x != record["id"]]
            doc["drugs"].append(record)
            doc["audit"].append({"ts": date.today().isoformat(), "actor": actor,
                                 "op": "create_drug", "target": record["id"]})

        res = self._commit(mutate, actor, [record["id"]], [])
        drug = self.kb.get_drug(record["id"])
        if drug is None:
            # 兜底：写入成功却读不回来说明被墓碑或其他机制遮蔽，必须显式报错，
            # 不能让上层拿到 None 后再抛难以定位的 TypeError。
            raise StoreError(f"写入后未能读回药品 {record['id']}")
        return {"action": "created", "drug": drug, "warnings": warnings, **res}

    def replace_drug(self, drug_id: str, payload: dict, actor: str = "api") -> dict:
        if self._kb.get_drug(drug_id) is None:
            raise NotFound(f"药品不存在：{drug_id}")
        if isinstance(payload, dict) and payload.get("id") not in (None, drug_id):
            raise InvalidRecord("主键不可变", [
                {"field": "id", "code": "immutable",
                 "message": "路径中的 id 与请求体不一致；改名请 DELETE 后重新 POST"}])
        before = self._kb.get_drug(drug_id)
        # 未提供的字段沿用当前值：全量替换若把 mechanism/indications 等
        # 已核准字段清空，对医疗知识库而言是危险的数据丢失。
        data = {**before, **(payload or {}), "id": drug_id}
        record, errors, warnings = normalize_drug(data)
        if errors:
            raise InvalidRecord("validation failed", errors)
        record["_override"] = True
        record.setdefault("updated", date.today().isoformat())
        changed = [k for k in record if str(record[k]) != str(before.get(k))]

        def mutate(doc):
            doc["drugs"].append(record)
            doc["audit"].append({"ts": date.today().isoformat(), "actor": actor,
                                 "op": "replace_drug", "target": drug_id})

        res = self._commit(mutate, actor, [drug_id], [])
        return {"action": "updated", "drug": self._kb.get_drug(drug_id),
                "changed": sorted(changed), "warnings": warnings, **res}

    def delete_drug(self, drug_id: str, cascade: bool = False,
                    actor: str = "api") -> dict:
        if self._kb.get_drug(drug_id) is None:
            raise NotFound(f"药品不存在：{drug_id}")
        refs = self._references(drug_id)
        if refs and not cascade:
            raise Conflict("药品仍被相互作用引用", [{
                "field": "drug_id", "code": "referenced", "interactions": refs,
                "hint": f"如需同时删除上述 {len(refs)} 条规则，请加 ?cascade=1"}])
        affected_keys = [(normalize_type(it.get("type")),
                          tuple(sorted((str(it.get("a")), str(it.get("b"))))))
                         for it in self.drug_interactions(drug_id)]

        def mutate(doc):
            if drug_id not in doc["deleted_drugs"]:
                doc["deleted_drugs"].append(drug_id)
            if cascade:
                for iid in refs:
                    if iid not in doc["deleted_interactions"]:
                        doc["deleted_interactions"].append(iid)
            doc["audit"].append({"ts": date.today().isoformat(), "actor": actor,
                                 "op": "delete_drug", "target": drug_id,
                                 "cascaded": refs if cascade else []})

        res = self._commit(mutate, actor, [drug_id], affected_keys if cascade else [])
        return {"action": "deleted", "id": drug_id,
                "cascaded_interactions": refs if cascade else [], **res}

    # ---------------- 相互作用 CRUD ----------------
    def list_interactions(self, itype: Optional[str] = None,
                          severity: Optional[str] = None,
                          mechanism_class: Optional[str] = None,
                          drug_id: Optional[str] = None,
                          limit: int = 50, offset: int = 0) -> dict:
        items = self._kb.effective_interactions()
        if itype:
            norm = normalize_type(itype)
            items = [it for it in items if it.get("type") == norm]
        if severity:
            items = [it for it in items if it.get("severity") == severity]
        if mechanism_class:
            if mechanism_class == "unclassified":
                items = [it for it in items if not it.get("mechanism_class")]
            else:
                items = [it for it in items if it.get("mechanism_class") == mechanism_class]
        if drug_id:
            items = [it for it in items
                     if it.get("a") == drug_id or it.get("b") == drug_id]
        items = sorted(items, key=lambda it: (
            str(it.get("type") or ""), str(it.get("a") or ""), str(it.get("b") or "")))
        total = len(items)
        return {"total": total, "limit": limit, "offset": offset,
                "items": items[offset:offset + limit]}

    def get_interaction(self, iid: str) -> Optional[dict]:
        for it in self._kb.effective_interactions():
            if interaction_id(it.get("type"), it.get("a"), it.get("b")) == iid:
                return it
        return None

    def create_interaction(self, payload: dict, actor: str = "api") -> dict:
        record, errors, warnings = normalize_interaction(payload, self._kb)
        if errors:
            raise InvalidRecord("validation failed", errors)
        key = self._make_key(record)
        iid = self._key_to_id(key)
        if self._effective_for_key(key) is not None:
            raise Conflict(f"该药对的相互作用已存在：{iid}",
                           [{"field": "a", "code": "duplicate", "interaction_id": iid}])
        record.setdefault("updated", date.today().isoformat())

        def mutate(doc):
            # 复活：撤销同一主键的删除墓碑（理由同 create_drug）
            if iid in doc["deleted_interactions"]:
                doc["deleted_interactions"] = [x for x in doc["deleted_interactions"]
                                               if x != iid]
            doc["interactions"].append(record)
            doc["audit"].append({"ts": date.today().isoformat(), "actor": actor,
                                 "op": "create_interaction", "target": iid})

        res = self._commit(mutate, actor, [], [key])
        created = self._effective_for_key(key)
        if created is None:
            raise StoreError(f"写入后未能读回相互作用 {iid}")
        return {"action": "created", "interaction": created,
                "warnings": warnings, **res}

    def replace_interaction(self, iid: str, payload: dict, actor: str = "api") -> dict:
        current = self.get_interaction(iid)
        if current is None:
            raise NotFound(f"相互作用不存在：{iid}")
        data = dict(payload or {})
        # 主键字段不得变更。必须显式比对 a/b 而不仅是 type：若只是把它们
        # 覆盖回原值，客户端改了 b 却收到 200，改动被静默丢弃。
        for field, cur_val in (("type", normalize_type(current.get("type"))),
                               ("a", current.get("a")), ("b", current.get("b"))):
            if data.get(field) is None:
                continue
            new_val = normalize_type(data[field]) if field == "type" else str(data[field])
            if new_val != str(cur_val):
                raise InvalidRecord("主键不可变", [{
                    "field": field, "code": "immutable",
                    "message": "type/a/b 决定记录主键，不可修改；请 DELETE 后重新 POST"}])
        # 未提供的字段沿用当前值（同 replace_drug 的理由）
        data = {**current, **data,
                "type": current.get("type"), "a": current.get("a"), "b": current.get("b")}
        record, errors, warnings = normalize_interaction(data, self._kb)
        if errors:
            raise InvalidRecord("validation failed", errors)
        key = self._make_key(record)
        if self._key_to_id(key) != iid:
            raise InvalidRecord("主键不可变", [{
                "field": "a", "code": "immutable",
                "message": "type/a/b 决定记录主键，不可修改；请 DELETE 后重新 POST"}])
        record["_override"] = True
        record.setdefault("updated", date.today().isoformat())

        def mutate(doc):
            doc["interactions"].append(record)
            doc["audit"].append({"ts": date.today().isoformat(), "actor": actor,
                                 "op": "replace_interaction", "target": iid})

        res = self._commit(mutate, actor, [], [key])
        return {"action": "updated", "interaction": self._effective_for_key(key),
                "warnings": warnings, **res}

    def delete_interaction(self, iid: str, actor: str = "api") -> dict:
        current = self.get_interaction(iid)
        if current is None:
            raise NotFound(f"相互作用不存在：{iid}")
        key = self._make_key(current)

        def mutate(doc):
            if iid not in doc["deleted_interactions"]:
                doc["deleted_interactions"].append(iid)
            doc["audit"].append({"ts": date.today().isoformat(), "actor": actor,
                                 "op": "delete_interaction", "target": iid})

        res = self._commit(mutate, actor, [], [key])
        return {"action": "deleted", "id": iid, **res}

    @staticmethod
    def _key_to_id(key: tuple) -> str:
        """把 (类型, (a, b)) 索引键转成记录主键。"""
        return interaction_id(key[0], key[1][0], key[1][1])

    def _effective_for_key(self, key: tuple) -> Optional[dict]:
        """按 (类型, (a, b)) 索引键取生效规则。"""
        return self._kb.effective_interaction(key[0], key[1][0], key[1][1])

    @staticmethod
    def _make_key(record: dict) -> tuple:
        return (normalize_type(record.get("type")),
                tuple(sorted((str(record.get("a")), str(record.get("b"))))))

    # ---------------- 多药组合查询 ----------------
    def query_combinations(self, drug_names: List[str],
                           include: Tuple[str, ...] = ("drug-drug",),
                           min_severity: Optional[str] = None) -> dict:
        """按多药物组合查询相互作用。

        未识别药名不导致整体失败，而是归入 ``unresolved``——审查工具不应
        因为一个错别字就拒绝服务。
        """
        resolved, unresolved = [], []
        seen = set()
        for raw in drug_names:
            name = str(raw or "").strip()
            if not name:
                continue
            did = name if self._kb.get_drug(name) is not None else self._kb.match_drug(name)
            if not did or self._kb.get_drug(did) is None:
                unresolved.append({"input": name, "reason": "not_found"})
                continue
            if did in seen:
                continue
            seen.add(did)
            drug = self._kb.get_drug(did)
            resolved.append({"input": name, "id": did, "name": drug.get("name"),
                             "matched_by": "id" if name == did else "name_or_alias"})

        warnings = []
        if len(seen) < 2:
            warnings.append("有效药品少于 2 种，无法构成药物组合")

        rank = {"contra": 4, "severe": 3, "moderate": 2, "mild": 1, "info": 0}
        floor = rank.get(min_severity or "", 0)
        ids = sorted(seen)
        include_set = set(include)
        cards = {}

        # 药物-药物：两两组合，经取严索引命中
        if "drug-drug" in include_set:
            for i in range(len(ids)):
                for j in range(i + 1, len(ids)):
                    rec = self._kb.get_interaction(ids[i], ids[j])
                    if rec is None or rank.get(rec.get("severity"), 0) < floor:
                        continue
                    cards[interaction_id(rec.get("type"), ids[i], ids[j])] = \
                        self._pair_card(ids[i], ids[j], rec)

        # 药物-食物 / 药物-疾病：药物侧命中即输出
        rest = include_set - {"drug-drug"}
        if rest:
            for it in self._kb.all_interactions():
                if it.get("type") not in rest or it.get("a") not in seen:
                    continue
                if rank.get(it.get("severity"), 0) < floor:
                    continue
                iid = interaction_id(it.get("type"), it.get("a"), it.get("b"))
                cards.setdefault(iid, self._pair_card(it.get("a"), it.get("b"), it))

        pairs = sorted(cards.values(),
                       key=lambda p: (-rank.get(p.get("severity"), 0),
                                      str(p.get("a")), str(p.get("b"))))
        return {"resolved": resolved, "unresolved": unresolved, "pairs": pairs,
                "count": len(pairs),
                "max_severity": pairs[0]["severity"] if pairs else None,
                "warnings": warnings}

    def _pair_card(self, a: str, b: str, rec: dict) -> dict:
        da, db_ = self._kb.get_drug(a), self._kb.get_drug(b)
        return {
            "a": a, "a_name": (da or {}).get("name", a),
            "b": b, "b_name": (db_ or {}).get("name", b),
            "type": rec.get("type"), "severity": rec.get("severity"),
            "mechanism_class": rec.get("mechanism_class"),
            "mechanism": rec.get("mechanism"),
            "recommendation": rec.get("recommendation"),
            "source": rec.get("source"),
            "interaction_id": interaction_id(rec.get("type"), a, b),
        }

    # ---------------- 分类筛选 ----------------
    def categories(self, with_drugs: bool = False) -> dict:
        buckets: Dict[str, List[str]] = {}
        for d in self._kb.all_drugs():
            cat = str(d.get("category") or "").strip() or "未分类"
            buckets.setdefault(cat, []).append(d["id"])
        items = [{"category": c, "count": len(ids), **({"drugs": sorted(ids)} if with_drugs else {})}
                 for c, ids in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
        return {"total": len(items), "items": items}

    # ---------------- 批量导入 / 导出 ----------------
    def export_all(self, scope: str = "effective") -> dict:
        if scope == "user":
            doc = self._read_overlay()
            drugs, interactions = doc["drugs"], doc["interactions"]
        else:
            drugs = self._kb.all_drugs()
            interactions = self._kb.effective_interactions()
        return {
            "version": "1.0",
            "scope": scope,
            "revision": self.revision,
            "exported_at": date.today().isoformat(),
            "drugs": drugs,
            "interactions": interactions,
        }

    def import_records(self, drugs: Optional[List[dict]] = None,
                       interactions: Optional[List[dict]] = None,
                       mode: str = "merge", dry_run: bool = True,
                       actor: str = "api") -> dict:
        """批量导入。默认 dry_run，先行校验并汇总，不落盘。

        真正落盘时一次锁、一次 JSON 重写、一次热重载完成整批，
        而不是逐条提交。
        """
        if mode not in ("merge", "replace_overlay"):
            raise InvalidRecord("mode 取值非法", [
                {"field": "mode", "code": "enum", "message": "必须为 merge 或 replace_overlay"}])
        drugs = drugs or []
        interactions = interactions or []
        if not isinstance(drugs, list) or not isinstance(interactions, list):
            raise InvalidRecord("drugs / interactions 必须为数组")

        summary = {
            "drugs": {"create": 0, "update": 0, "unchanged": 0, "error": 0},
            "interactions": {"create": 0, "update": 0, "unchanged": 0, "error": 0},
        }
        # merge 模式下无变化的记录不落盘，保证重复导入是真正的空操作；
        # replace_overlay 要重建整个覆盖层，必须保留全部记录。
        skip_unchanged = mode == "merge"
        errors: List[dict] = []
        staged_drugs: List[dict] = []
        staged_inters: List[dict] = []
        validated_drugs: Dict[str, dict] = {}  # 供同批次相互作用校验引用
        seen_ids = set()

        for idx, payload in enumerate(drugs):
            rec, errs, _w = normalize_drug(payload)
            if errs:
                summary["drugs"]["error"] += 1
                errors.append({"kind": "drug", "index": idx, "errors": errs})
                continue
            if rec["id"] in seen_ids:
                summary["drugs"]["error"] += 1
                errors.append({"kind": "drug", "index": idx, "errors": [
                    {"field": "id", "code": "duplicate_in_batch"}]})
                continue
            seen_ids.add(rec["id"])
            validated_drugs[rec["id"]] = rec
            exists = self._kb.get_drug(rec["id"]) is not None
            rec.setdefault("updated", date.today().isoformat())
            if exists:
                rec["_override"] = True
                if _comparable(self._kb.get_drug(rec["id"])) == _comparable(rec):
                    summary["drugs"]["unchanged"] += 1
                    if skip_unchanged:
                        continue
                else:
                    summary["drugs"]["update"] += 1
            else:
                summary["drugs"]["create"] += 1
            staged_drugs.append(rec)

        staged_keys: Dict[tuple, dict] = {}
        batch_kb = _BatchKBView(self._kb, validated_drugs)
        for idx, payload in enumerate(interactions):
            rec, errs, _w = normalize_interaction(payload, batch_kb)
            if errs:
                summary["interactions"]["error"] += 1
                errors.append({"kind": "interaction", "index": idx, "errors": errs})
                continue
            key = self._make_key(rec)
            if key in staged_keys:
                summary["interactions"]["error"] += 1
                errors.append({"kind": "interaction", "index": idx, "errors": [
                    {"field": "a", "code": "duplicate_in_batch"}]})
                continue
            exists = self._effective_for_key(key) is not None
            rec.setdefault("updated", date.today().isoformat())
            if exists:
                rec["_override"] = True
                current = self._effective_for_key(key)
                if _comparable(current) == _comparable(rec):
                    summary["interactions"]["unchanged"] += 1
                    if skip_unchanged:
                        continue
                else:
                    summary["interactions"]["update"] += 1
            else:
                summary["interactions"]["create"] += 1
            staged_keys[key] = rec
        staged_inters = list(staged_keys.values())

        if dry_run:
            return {"dry_run": True, "applied": False, "mode": mode,
                    "summary": summary, "errors": errors}

        def mutate(doc):
            if mode == "replace_overlay":
                doc["drugs"] = []
                doc["interactions"] = []
                doc["deleted_drugs"] = []
                doc["deleted_interactions"] = []
            # 批量导入同样要撤销墓碑，否则被导入的记录会被墓碑立即抹掉
            if staged_drugs:
                revived = {d["id"] for d in staged_drugs}
                doc["deleted_drugs"] = [x for x in doc["deleted_drugs"]
                                        if x not in revived]
            if staged_keys:
                revived_i = {self._key_to_id(k) for k in staged_keys}
                doc["deleted_interactions"] = [x for x in doc["deleted_interactions"]
                                               if x not in revived_i]
            doc["drugs"].extend(staged_drugs)
            doc["interactions"].extend(staged_inters)
            doc["audit"].append({
                "ts": date.today().isoformat(), "actor": actor, "op": "import",
                "mode": mode, "drugs": len(staged_drugs), "interactions": len(staged_inters)})

        res = self._commit(mutate, actor,
                           [d["id"] for d in staged_drugs], list(staged_keys.keys()))
        return {"dry_run": False, "applied": True, "mode": mode,
                "summary": summary, "errors": errors, **res}


# ---------------------------------------------------------------------- #
# 模块级单例（懒加载，避免 import 期读取真实知识库）
# ---------------------------------------------------------------------- #
_STORE: Optional[KnowledgeStore] = None
_STORE_LOCK = threading.Lock()


def get_store() -> KnowledgeStore:
    global _STORE
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = KnowledgeStore()
    return _STORE


def set_store(store: Optional[KnowledgeStore]) -> None:
    """注入存储实例（测试用）。传 None 则清除，下次 get_store() 重新构建。"""
    global _STORE
    _STORE = store