"""MedSafe 知识库数据库层。

将药品与药物相互作用数据持久化至 SQLite，支持：
- 插入 / 更新（upsert，按内容哈希决定是否真正更新）
- 多维度检索（按药名、药理类别、相互作用等级、药品关联）
- 可追溯性：每条记录带 source / collected_at / updated_at，所有写操作记入 audit_log

仅依赖 Python 标准库（sqlite3），无需第三方包。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from typing import Any, Iterable, Optional


def _default_db_path() -> str:
    """默认数据库路径。

    源码运行时就是 ``medsafe/medsafe.db``；PyInstaller 冻结后 ``__file__`` 指向临时解压
    目录，若沿用会把统计/审计写进 Temp（退出即丢），因此改用 ``AppConfig`` 的路径
    （exe 旁），与写穿层 ``store.py`` 保持一致。
    """
    if getattr(sys, "frozen", False):
        try:
            from core.config import AppConfig

            return AppConfig().db_path
        except Exception:  # 配置异常时退回包内路径，至少保证可打开
            pass
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "medsafe.db")


DEFAULT_DB_PATH = _default_db_path()

# 药品表字段顺序（用于构造 SQL）
_DRUG_COLUMNS = [
    "drug_id", "name", "aliases", "english", "brand_names", "category",
    "class_detail", "indications", "common_dosage", "route", "pregnancy_category",
    "max_single_mg", "max_daily_mg", "allergy_class", "renal_adjust", "hepatic_adjust",
    "food_relation", "interval_hours", "contraindicated_conditions", "adverse_reactions",
    "precautions", "contraindications", "pediatric", "notes",
    "source", "collected_at", "updated_at", "content_hash",
]

_INTER_COLUMNS = [
    "interaction_id", "type", "subject_a", "subject_b", "severity", "mechanism_class",
    "mechanism", "recommendation", "source", "collected_at", "updated_at", "content_hash",
]

# JSON 中 type 使用下划线写法，统一规范为连字符，便于检索与引擎复用
_TYPE_NORMALIZE = {
    "drug_drug": "drug-drug",
    "drug-drug": "drug-drug",
    "drug_food": "drug-food",
    "drug-food": "drug-food",
    "drug_disease": "drug-disease",
    "drug-disease": "drug-disease",
}


def _now() -> str:
    """返回 ISO-8601 UTC 时间戳，带时区标识。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _jsonify(value: Any) -> Optional[str]:
    """将列表/字典序列化为 JSON 文本；None 返回 None。"""
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _hash_dict(d: dict) -> str:
    """对核心业务字段计算内容哈希，用于变更检测。"""
    core = {k: d.get(k) for k in d if k not in ("collected_at", "updated_at", "content_hash")}
    payload = json.dumps(core, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _norm_type(t: str) -> str:
    return _TYPE_NORMALIZE.get(str(t).strip().lower(), str(t).strip())


class MedSafeDB:
    """MedSafe 知识库数据库访问对象。"""

    def __init__(self, path: str = DEFAULT_DB_PATH, initialize: bool = True,
                 check_same_thread: bool = True):
        """打开数据库。

        Args:
            path: 数据库文件路径（保持为第一个位置参数，既有调用方不受影响）。
            initialize: 是否执行建表与迁移。重复打开同一个库时设为 False
                可省去每次约 1.4ms 的 DDL 开销（写穿路径每写一次都要开库，
                这项开销在基准里是可观测的）。首次使用必须为 True，否则
                表可能尚未建立。
            check_same_thread: 是否禁止跨线程复用连接。仅为 True 时由 sqlite3
                强制校验；写穿存储持有一条受锁保护的长连接，需要显式关闭校验，
                此时**调用方必须自行保证串行访问**。
        """
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=check_same_thread)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if initialize:
            self.init_db()

    # ------------------------------------------------------------------ #
    # 初始化
    # ------------------------------------------------------------------ #
    def init_db(self) -> None:
        cur = self.conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS drugs (
                drug_id                  TEXT PRIMARY KEY,
                name                     TEXT NOT NULL,
                aliases                  TEXT,
                english                  TEXT,
                brand_names              TEXT,
                category                 TEXT,
                class_detail             TEXT,
                indications              TEXT,
                common_dosage            TEXT,
                route                    TEXT,
                pregnancy_category       TEXT,
                max_single_mg            REAL,
                max_daily_mg             REAL,
                allergy_class            TEXT,
                renal_adjust             INTEGER,
                hepatic_adjust           INTEGER,
                food_relation            TEXT,
                interval_hours           REAL,
                contraindicated_conditions TEXT,
                adverse_reactions        TEXT,
                precautions              TEXT,
                contraindications        TEXT,
                pediatric                TEXT,
                notes                    TEXT,
                source                   TEXT,
                collected_at             TEXT NOT NULL,
                updated_at               TEXT NOT NULL,
                content_hash             TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS interactions (
                interaction_id TEXT PRIMARY KEY,
                type           TEXT NOT NULL,
                subject_a      TEXT NOT NULL,
                subject_b      TEXT,
                severity       TEXT,
                mechanism_class TEXT,
                mechanism      TEXT,
                recommendation TEXT,
                source         TEXT,
                collected_at   TEXT NOT NULL,
                updated_at     TEXT NOT NULL,
                content_hash   TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sources (
                source_id   INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL,
                url         TEXT,
                accessed_at TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                log_id      INTEGER PRIMARY KEY AUTOINCREMENT,
                table_name  TEXT NOT NULL,
                record_id   TEXT NOT NULL,
                operation   TEXT NOT NULL,
                changed_fields TEXT,
                actor       TEXT,
                timestamp   TEXT NOT NULL
            )
            """
        )
        # 常用索引，加速检索
        cur.execute("CREATE INDEX IF NOT EXISTS idx_drug_name ON drugs(name)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_drug_category ON drugs(category)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_inter_type ON interactions(type)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_inter_severity ON interactions(severity)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_inter_a ON interactions(subject_a)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_inter_b ON interactions(subject_b)")
        # 幂等迁移：CREATE TABLE IF NOT EXISTS 不会为既有表补列，必须显式 ALTER
        self._ensure_column(cur, "interactions", "mechanism_class", "TEXT")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_inter_mech_class ON interactions(mechanism_class)"
        )
        self.conn.commit()

    @staticmethod
    def _ensure_column(cur: sqlite3.Cursor, table: str, column: str, decl: str) -> None:
        """若目标列不存在则补列（对既有数据库做向后兼容迁移）。"""
        cols = {r[1] for r in cur.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------------ #
    # 写操作：upsert（插入或更新）
    # ------------------------------------------------------------------ #
    def _audit(self, table: str, record_id: str, operation: str, changed: Iterable[str], actor: str):
        self.conn.execute(
            "INSERT INTO audit_log (table_name, record_id, operation, changed_fields, actor, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (table, record_id, operation, _jsonify(list(changed)), actor, _now()),
        )

    def upsert_drug(self, drug: dict, actor: str = "etl") -> str:
        """插入或更新一条药品记录。返回 'inserted' | 'updated' | 'unchanged'。"""
        drug_id = str(drug["id"]).strip()
        new_hash = _hash_dict(drug)
        cur = self.conn.cursor()
        row = cur.execute("SELECT * FROM drugs WHERE drug_id = ?", (drug_id,)).fetchone()

        collected = drug.get("collected_at") or drug.get("updated") or _now()
        values = (
            drug_id,
            drug.get("name"),
            _jsonify(drug.get("aliases")),
            drug.get("english"),
            _jsonify(drug.get("brand_names")),
            drug.get("category"),
            drug.get("class_detail"),
            drug.get("indications"),
            drug.get("common_dosage"),
            drug.get("route"),
            drug.get("pregnancy_category"),
            _to_float(drug.get("max_single_mg")),
            _to_float(drug.get("max_daily_mg")),
            drug.get("allergy_class"),
            1 if drug.get("renal_adjust") else 0,
            1 if drug.get("hepatic_adjust") else 0,
            drug.get("food_relation"),
            _to_float(drug.get("interval_hours")),
            _jsonify(drug.get("contraindicated_conditions")),
            drug.get("adverse_reactions"),
            drug.get("precautions"),
            drug.get("contraindications"),
            drug.get("pediatric"),
            drug.get("notes"),
            drug.get("source", "curated"),
            collected,
            _now(),
            new_hash,
        )
        if row is None:
            cols = ", ".join(_DRUG_COLUMNS)
            placeholders = ", ".join(["?"] * len(_DRUG_COLUMNS))
            cur.execute(f"INSERT INTO drugs ({cols}) VALUES ({placeholders})", values)
            self._audit("drugs", drug_id, "INSERT", _DRUG_COLUMNS, actor)
            self.conn.commit()
            return "inserted"
        if row["content_hash"] == new_hash:
            return "unchanged"
        changed = []
        for col in _DRUG_COLUMNS:
            if col in ("collected_at", "updated_at", "content_hash"):
                continue
            if str(row[col]) != str(dict(zip(_DRUG_COLUMNS, values))[col]):
                changed.append(col)
        cur.execute(
            f"UPDATE drugs SET "
            f"name=?, aliases=?, english=?, brand_names=?, category=?, class_detail=?, "
            f"indications=?, common_dosage=?, route=?, pregnancy_category=?, max_single_mg=?, "
            f"max_daily_mg=?, allergy_class=?, renal_adjust=?, hepatic_adjust=?, food_relation=?, "
            f"interval_hours=?, contraindicated_conditions=?, adverse_reactions=?, precautions=?, "
            f"contraindications=?, pediatric=?, notes=?, source=?, collected_at=?, updated_at=?, content_hash=? "
            f"WHERE drug_id=?",
            values[1:] + (drug_id,),
        )
        self._audit("drugs", drug_id, "UPDATE", changed, actor)
        self.conn.commit()
        return "updated"

    def upsert_interaction(self, it: dict, actor: str = "etl") -> str:
        """插入或更新一条相互作用记录。返回 'inserted' | 'updated' | 'unchanged'。

        主键统一采用规范 id（类型__药A__药B），保证同一药物对的
        多条规则（如基础库与自主采集库重复采集）必然落到同一行，
        实现去重，避免数据库出现重复相互作用记录。
        """
        iid = _make_interaction_id(it).strip()
        new_hash = _hash_dict(it)
        cur = self.conn.cursor()
        row = cur.execute("SELECT * FROM interactions WHERE interaction_id = ?", (iid,)).fetchone()
        collected = it.get("collected_at") or it.get("updated") or _now()
        values = (
            iid,
            _norm_type(it.get("type", "drug-drug")),
            it.get("subject_a") or it.get("a"),
            it.get("subject_b") or it.get("b"),
            it.get("severity"),
            it.get("mechanism_class") or None,
            it.get("mechanism"),
            it.get("recommendation"),
            it.get("source", "curated"),
            collected,
            _now(),
            new_hash,
        )
        if row is None:
            cols = ", ".join(_INTER_COLUMNS)
            placeholders = ", ".join(["?"] * len(_INTER_COLUMNS))
            cur.execute(f"INSERT INTO interactions ({cols}) VALUES ({placeholders})", values)
            self._audit("interactions", iid, "INSERT", _INTER_COLUMNS, actor)
            self.conn.commit()
            return "inserted"
        if row["content_hash"] == new_hash:
            return "unchanged"
        changed = []
        for col in _INTER_COLUMNS:
            if col in ("collected_at", "updated_at", "content_hash"):
                continue
            if str(row[col]) != str(dict(zip(_INTER_COLUMNS, values))[col]):
                changed.append(col)
        cur.execute(
            "UPDATE interactions SET type=?, subject_a=?, subject_b=?, severity=?, "
            "mechanism_class=?, mechanism=?, recommendation=?, source=?, collected_at=?, "
            "updated_at=?, content_hash=? WHERE interaction_id=?",
            values[1:] + (iid,),
        )
        self._audit("interactions", iid, "UPDATE", changed, actor)
        self.conn.commit()
        return "updated"

    def delete_drug(self, drug_id: str, actor: str = "api") -> bool:
        """删除药品记录，返回是否确实删除了一行（不存在则 False）。"""
        cur = self.conn.cursor()
        row = cur.execute("SELECT drug_id FROM drugs WHERE drug_id = ?", (drug_id,)).fetchone()
        if row is None:
            return False
        cur.execute("DELETE FROM drugs WHERE drug_id = ?", (drug_id,))
        self._audit("drugs", drug_id, "DELETE", _DRUG_COLUMNS, actor)
        self.conn.commit()
        return True

    def delete_interaction(self, interaction_id: str, actor: str = "api") -> bool:
        """删除相互作用记录，返回是否确实删除了一行（不存在则 False）。"""
        cur = self.conn.cursor()
        row = cur.execute(
            "SELECT interaction_id FROM interactions WHERE interaction_id = ?", (interaction_id,)
        ).fetchone()
        if row is None:
            return False
        cur.execute("DELETE FROM interactions WHERE interaction_id = ?", (interaction_id,))
        self._audit("interactions", interaction_id, "DELETE", _INTER_COLUMNS, actor)
        self.conn.commit()
        return True

    def interactions_referencing(self, drug_id: str, limit: int = 500) -> list:
        """返回引用了该药品的全部相互作用 id（药物-药物看两侧，食物/疾病看药物侧）。"""
        rows = self.conn.execute(
            "SELECT interaction_id FROM interactions "
            "WHERE (type = 'drug-drug' AND (subject_a = ? OR subject_b = ?)) "
            "   OR (type <> 'drug-drug' AND subject_a = ?) "
            "ORDER BY interaction_id LIMIT ?",
            (drug_id, drug_id, drug_id, limit),
        ).fetchall()
        return [r["interaction_id"] for r in rows]

    def orphan_interactions(self, limit: int = 500) -> list:
        """返回指向不存在药品的相互作用（药物侧未命中 drugs 表），用于数据清理核查。"""
        rows = self.conn.execute(
            "SELECT i.interaction_id FROM interactions i "
            "WHERE NOT EXISTS (SELECT 1 FROM drugs d WHERE d.drug_id = i.subject_a) "
            "   OR (i.type = 'drug-drug' AND NOT EXISTS "
            "       (SELECT 1 FROM drugs d WHERE d.drug_id = i.subject_b)) "
            "ORDER BY i.interaction_id LIMIT ?",
            (limit,),
        ).fetchall()
        return [r["interaction_id"] for r in rows]

    def register_source(self, name: str, url: str = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO sources (name, url, accessed_at) VALUES (?, ?, ?)",
            (name, url, _now()),
        )
        self.conn.commit()
        return cur.lastrowid

    # ------------------------------------------------------------------ #
    # 读操作：检索
    # ------------------------------------------------------------------ #
    def get_drug(self, drug_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM drugs WHERE drug_id = ?", (drug_id,)).fetchone()

    def search_drugs(self, query: str, limit: int = 50) -> list:
        """按药名 / 别名 / 商品名 / 英文名 / 类别 模糊检索。"""
        q = f"%{query}%"
        return self.conn.execute(
            "SELECT drug_id, name, category, brand_names, source, updated_at FROM drugs "
            "WHERE name LIKE ? OR english LIKE ? OR category LIKE ? "
            "OR brand_names LIKE ? OR aliases LIKE ? "
            "ORDER BY name LIMIT ?",
            (q, q, q, q, q, limit),
        ).fetchall()

    def search_drugs_by_category(self, category: str, limit: int = 200) -> list:
        q = f"%{category}%"
        return self.conn.execute(
            "SELECT drug_id, name, category, source FROM drugs WHERE category LIKE ? "
            "ORDER BY name LIMIT ?",
            (q, limit),
        ).fetchall()

    def get_interactions_by_severity(self, severity: str, limit: int = 200) -> list:
        return self.conn.execute(
            "SELECT interaction_id, type, subject_a, subject_b, severity, source FROM interactions "
            "WHERE severity = ? ORDER BY type LIMIT ?",
            (severity, limit),
        ).fetchall()

    def get_drug_interactions(self, drug_id: str) -> list:
        """该药品参与的药物-药物相互作用（subject_a 或 subject_b 命中）。"""
        return self.conn.execute(
            "SELECT * FROM interactions WHERE type='drug-drug' AND (subject_a=? OR subject_b=?) "
            "ORDER BY severity",
            (drug_id, drug_id),
        ).fetchall()

    def get_drug_food_interactions(self, drug_id: str) -> list:
        return self.conn.execute(
            "SELECT * FROM interactions WHERE type='drug-food' AND subject_a=?",
            (drug_id,),
        ).fetchall()

    def get_drug_disease_interactions(self, drug_id: str) -> list:
        return self.conn.execute(
            "SELECT * FROM interactions WHERE type='drug-disease' AND subject_a=?",
            (drug_id,),
        ).fetchall()

    def count_drugs(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS c FROM drugs").fetchone()["c"]

    def count_interactions(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS c FROM interactions").fetchone()["c"]

    def get_interactions_by_mechanism_class(self, mechanism_class: str, limit: int = 200) -> list:
        """按作用类型（协同/拮抗/代谢影响等）检索相互作用规则。"""
        return self.conn.execute(
            "SELECT interaction_id, type, subject_a, subject_b, severity, mechanism_class, source "
            "FROM interactions WHERE mechanism_class = ? ORDER BY severity LIMIT ?",
            (mechanism_class, limit),
        ).fetchall()

    def interaction_breakdown(self) -> dict:
        rows = self.conn.execute(
            "SELECT type, severity, COUNT(*) AS c FROM interactions GROUP BY type, severity"
        ).fetchall()
        return {(r["type"], r["severity"]): r["c"] for r in rows}

    def mechanism_class_breakdown(self) -> dict:
        """按作用类型统计条数；未分类记为 None 键，便于统计接口展示。"""
        rows = self.conn.execute(
            "SELECT mechanism_class, COUNT(*) AS c FROM interactions GROUP BY mechanism_class"
        ).fetchall()
        return {r["mechanism_class"]: r["c"] for r in rows}

    def drug_breakdown_by_category(self) -> list:
        return self.conn.execute(
            "SELECT category, COUNT(*) AS c FROM drugs GROUP BY category ORDER BY c DESC"
        ).fetchall()

    def get_audit_log(self, limit: int = 50) -> list:
        return self.conn.execute(
            "SELECT * FROM audit_log ORDER BY log_id DESC LIMIT ?", (limit,)
        ).fetchall()

    def all_drugs(self) -> list:
        return self.conn.execute("SELECT * FROM drugs ORDER BY name").fetchall()

    def all_interactions(self) -> list:
        return self.conn.execute("SELECT * FROM interactions ORDER BY type, severity").fetchall()


# ------------------------------------------------------------------ #
# 辅助函数
# ------------------------------------------------------------------ #
def _to_float(v) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _make_interaction_id(it: dict) -> str:
    # 主键定义集中在 core.schema.interaction_id，避免与覆盖层墓碑的实现漂移
    from core.schema import interaction_id

    return interaction_id(
        it.get("type", "drug-drug"),
        it.get("subject_a") or it.get("a") or "x",
        it.get("subject_b") or it.get("b") or "",
    )


def connect(path: str = DEFAULT_DB_PATH) -> MedSafeDB:
    return MedSafeDB(path)
