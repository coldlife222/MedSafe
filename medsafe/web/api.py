# -*- coding: utf-8 -*-
"""MedSafe RESTful API 层（``/api/v1``）。

设计要点：

- **零依赖**：仅用标准库，与项目整体保持一致（不引入 Flask/FastAPI）。
- **路由表驱动**：由 ``ROUTES`` 声明式注册，避免把 ``do_GET`` 撑成
  上百行的 ``if`` 链；``GET /api/v1/routes`` 直接由该表生成，
  使接口文档不会与实际实现漂移。
- **统一信封**：成功 ``{"ok": true, ...}``，失败
  ``{"ok": false, "error": ..., "details": [...]}``，与既有 ``/api/*`` 风格一致。
- **旧接口零影响**：``/api/kb``、``/api/stats``、``/api/review``、``/api/report``
  仍在 ``serve.py`` 中按原样处理，本模块只接管 ``/api/v1`` 前缀。
"""

from __future__ import annotations

import json
import logging
import re
from collections import namedtuple
from datetime import date
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

from core import __version__
from core.schema import (INTERACTION_TYPES, MECHANISM_CLASSES, SEVERITY_LEVELS,
                         interaction_id, mechanism_class_label, normalize_paging)

import store as store_mod
from store import (Conflict, InvalidRecord, NotFound, StoreError,
                   StoreUnavailable)

_API_PREFIX = "/api/v1"

Route = namedtuple("Route", "method pattern summary view")


# ---------------------------------------------------------------------- #
# 请求上下文
# ---------------------------------------------------------------------- #
class Ctx:
    """一次 API 调用的上下文：存储实例 + 查询参数 + 请求体。"""

    def __init__(self, store, query: Dict[str, List[str]], body: Any):
        self.store = store
        self.query = query or {}
        self.body = body

    def q1(self, name: str, default: Optional[str] = None) -> Optional[str]:
        vals = self.query.get(name)
        return vals[0] if vals else default

    def flag(self, name: str, default: bool = False) -> bool:
        val = self.q1(name)
        if val is None:
            return default
        return str(val).strip().lower() in ("1", "true", "yes", "on")

    def int_q(self, name: str, default: int) -> int:
        try:
            return int(self.q1(name, str(default)))
        except (TypeError, ValueError):
            return default

    def need_body(self) -> dict:
        if not isinstance(self.body, dict):
            raise InvalidRecord("请求体必须为 JSON 对象")
        return self.body

    def paging(self) -> Tuple[int, int]:
        limit, offset, errs = normalize_paging(self.q1("limit"), self.q1("offset"))
        if errs:
            raise InvalidRecord("validation failed", errs)
        return limit, offset


# ---------------------------------------------------------------------- #
# 序列化
# ---------------------------------------------------------------------- #
def _interaction_view(rec: dict) -> dict:
    """把一条相互作用记录补上主键与中文标签，便于前端直接展示。"""
    iid = interaction_id(rec.get("type"), rec.get("a"), rec.get("b"))
    out = dict(rec)
    out["interaction_id"] = iid
    out["severity_label"] = {
        "contra": "禁忌", "severe": "严重", "moderate": "中等",
        "mild": "轻度", "info": "提示",
    }.get(rec.get("severity"), rec.get("severity"))
    out["mechanism_class_label"] = mechanism_class_label(rec.get("mechanism_class"))
    return out


# ---------------------------------------------------------------------- #
# 视图
# ---------------------------------------------------------------------- #
def v_health(ctx: Ctx):
    st = ctx.store
    db_info = {"available": False, "drugs": None, "interactions": None}
    db = None
    try:
        from db import MedSafeDB, DEFAULT_DB_PATH

        db = MedSafeDB(DEFAULT_DB_PATH)
        db_info = {"available": True, "drugs": db.count_drugs(),
                   "interactions": db.count_interactions()}
    except Exception:
        pass
    finally:
        if db is not None:
            db.close()
    import time
    stats = st.stats()
    return 200, {}, {
        "ok": True, "status": "healthy", "version": __version__,
        "revision": st.revision, "kb": stats["kb"], "db": db_info,
        "uptime_s": round(time.time() - st.started_at, 1),
    }


def _template(pattern) -> str:
    """把路由正则转成可读路径模板，供 /api/v1/routes 自描述使用。

    不能简单删掉 ``^``/``$``：``[^/]+`` 里的 ``^`` 也会被一起删掉，
    导致路径描述被破坏。这里只替换命名分组本身。
    """
    src = pattern.pattern
    if src.startswith("^"):
        src = src[1:]
    if src.endswith("$"):
        src = src[:-1]
    return _NAMED_GROUP_RE.sub(lambda m: "{" + m.group(1) + "}", src)


_NAMED_GROUP_RE = re.compile(r"\(\?P<(\w+)>[^)]*\)")


def v_routes(ctx: Ctx):
    return 200, {}, {
        "ok": True,
        "prefix": _API_PREFIX,
        "routes": [{"method": r.method, "path": _template(r.pattern),
                    "summary": r.summary} for r in ROUTES],
    }


def v_meta(ctx: Ctx):
    """枚举字典：作用类型 / 严重度 / 实体类型，供客户端与文档引用。"""
    return 200, {}, {
        "ok": True,
        "mechanism_class": [{"value": k, "label": v} for k, v in MECHANISM_CLASSES.items()],
        "severity": list(SEVERITY_LEVELS),
        "type": list(INTERACTION_TYPES),
    }


def v_list_drugs(ctx: Ctx):
    limit, offset = ctx.paging()
    res = ctx.store.list_drugs(keyword=ctx.q1("q"), category=ctx.q1("category"),
                               limit=limit, offset=offset)
    return 200, {}, {"ok": True, "revision": ctx.store.revision, **res}


def v_create_drug(ctx: Ctx):
    res = ctx.store.create_drug(ctx.need_body(), actor="api")
    return 201, {"Location": f"{_API_PREFIX}/drugs/{res['drug']['id']}"}, {"ok": True, **res}


def v_get_drug(ctx: Ctx, drug_id: str):
    drug = ctx.store.get_drug(drug_id)
    if drug is None:
        raise NotFound(f"药品不存在：{drug_id}")
    embed = ctx.q1("embed", "interactions")
    inters = ctx.store.drug_interactions(drug_id) if embed != "none" else []
    return 200, {}, {"ok": True, "revision": ctx.store.revision, "drug": drug,
                     "interactions": [_interaction_view(it) for it in inters]}


def v_put_drug(ctx: Ctx, drug_id: str):
    res = ctx.store.replace_drug(drug_id, ctx.need_body(), actor="api")
    return 200, {}, {"ok": True, **res}


def v_delete_drug(ctx: Ctx, drug_id: str):
    res = ctx.store.delete_drug(drug_id, cascade=ctx.flag("cascade"),
                                actor="api")
    return 200, {}, {"ok": True, **res}


def v_list_interactions(ctx: Ctx):
    limit, offset = ctx.paging()
    mc = ctx.q1("mechanism_class")
    res = ctx.store.list_interactions(
        itype=ctx.q1("type"), severity=ctx.q1("severity"),
        mechanism_class=mc, drug_id=ctx.q1("drug_id"),
        limit=limit, offset=offset)
    res["items"] = [_interaction_view(it) for it in res["items"]]
    return 200, {}, {"ok": True, "revision": ctx.store.revision, **res}


def v_create_interaction(ctx: Ctx):
    res = ctx.store.create_interaction(ctx.need_body(), actor="api")
    view = _interaction_view(res["interaction"])
    res["interaction"] = view
    return 201, {"Location": f"{_API_PREFIX}/interactions/{view['interaction_id']}"}, \
        {"ok": True, **res}


def v_get_interaction(ctx: Ctx, interaction_id: str):
    rec = ctx.store.get_interaction(interaction_id)
    if rec is None:
        raise NotFound(f"相互作用不存在：{interaction_id}")
    return 200, {}, {"ok": True, "revision": ctx.store.revision,
                     "interaction": _interaction_view(rec)}


def v_put_interaction(ctx: Ctx, interaction_id: str):
    res = ctx.store.replace_interaction(interaction_id, ctx.need_body(), actor="api")
    res["interaction"] = _interaction_view(res["interaction"])
    return 200, {}, {"ok": True, **res}


def v_delete_interaction(ctx: Ctx, interaction_id: str):
    res = ctx.store.delete_interaction(interaction_id, actor="api")
    return 200, {}, {"ok": True, **res}


def _do_query(ctx: Ctx):
    """多药物组合查询：GET 用 ?drugs=a,b,c，POST 用 body.drugs 数组。"""
    if ctx.body is not None and isinstance(ctx.body, dict):
        raw = ctx.body.get("drugs")
        include = ctx.body.get("include") or ["drug-drug"]
        min_sev = ctx.body.get("min_severity")
    else:
        raw = ctx.q1("drugs", "")
        include = [x.strip() for x in (ctx.q1("include", "drug-drug") or "").split(",") if x.strip()]
        min_sev = ctx.q1("min_severity")
    if isinstance(raw, str):
        drugs = [x.strip() for x in raw.split(",") if x.strip()]
    elif isinstance(raw, list):
        drugs = [str(x).strip() for x in raw if str(x).strip()]
    else:
        drugs = []
    if not drugs:
        raise InvalidRecord("validation failed", [
            {"field": "drugs", "code": "required",
             "message": "请提供待查药品，如 ?drugs=aspirin,warfarin"}])
    if len(set(drugs)) > 20:
        raise InvalidRecord("validation failed", [
            {"field": "drugs", "code": "range", "message": "一次最多查询 20 种药品"}])
    bad = [x for x in include if x not in INTERACTION_TYPES]
    if bad:
        raise InvalidRecord("validation failed", [
            {"field": "include", "code": "enum",
             "message": f"取值必须为 {INTERACTION_TYPES}，收到 {bad}"}])
    if min_sev and min_sev not in SEVERITY_LEVELS:
        raise InvalidRecord("validation failed", [
            {"field": "min_severity", "code": "enum",
             "message": f"必须为 {SEVERITY_LEVELS} 之一"}])
    res = ctx.store.query_combinations(drugs, include=tuple(include),
                                       min_severity=min_sev)
    return 200, {}, {"ok": True, "revision": ctx.store.revision, **res}


def v_query_get(ctx: Ctx):
    return _do_query(ctx)


def v_query_post(ctx: Ctx):
    return _do_query(ctx)


def v_categories(ctx: Ctx):
    res = ctx.store.categories(with_drugs=ctx.flag("with_drugs"))
    return 200, {}, {"ok": True, "revision": ctx.store.revision, **res}


def v_export(ctx: Ctx):
    scope = ctx.q1("scope", "effective")
    if scope not in ("effective", "user"):
        raise InvalidRecord("validation failed", [
            {"field": "scope", "code": "enum", "message": "必须为 effective 或 user"}])
    fmt = ctx.q1("format", "json")
    doc = ctx.store.export_all(scope)
    if fmt == "ndjson":
        lines = [json.dumps({"kind": "drug", **d}, ensure_ascii=False) for d in doc["drugs"]]
        lines += [json.dumps({"kind": "interaction", **it}, ensure_ascii=False)
                  for it in doc["interactions"]]
        body = "\n".join(lines) + "\n"
        return 200, {"Content-Type": "application/x-ndjson; charset=utf-8",
                     "Content-Disposition": f'attachment; filename="medsafe_{scope}.ndjson"'}, body
    if fmt != "json":
        raise InvalidRecord("validation failed", [
            {"field": "format", "code": "enum", "message": "必须为 json 或 ndjson"}])
    return 200, {"Content-Disposition": f'attachment; filename="medsafe_{scope}.json"'}, doc


def v_import(ctx: Ctx):
    body = ctx.need_body()
    dry = body.get("dry_run", True)
    if not isinstance(dry, bool):
        raise InvalidRecord("validation failed", [
            {"field": "dry_run", "code": "type", "message": "必须为布尔值"}])
    res = ctx.store.import_records(
        drugs=body.get("drugs"), interactions=body.get("interactions"),
        mode=body.get("mode", "merge"), dry_run=dry, actor="api")
    return 200, {}, {"ok": True, "revision": ctx.store.revision, **res}


def v_stats(ctx: Ctx):
    st = ctx.store
    from db import MedSafeDB, DEFAULT_DB_PATH

    db_info = {"available": False, "drugs": None, "interactions": None,
               "by_mechanism_class": {}}
    db = None
    try:
        db = MedSafeDB(DEFAULT_DB_PATH)
        db_info = {"available": True, "drugs": db.count_drugs(),
                   "interactions": db.count_interactions(),
                   "by_mechanism_class": {
                       (k or "unclassified"): v
                       for k, v in db.mechanism_class_breakdown().items()}}
    except Exception:
        pass
    finally:
        if db is not None:
            db.close()

    kb_by_mc: Dict[str, int] = {}
    for it in st.kb.effective_interactions():
        key = it.get("mechanism_class") or "unclassified"
        kb_by_mc[key] = kb_by_mc.get(key, 0) + 1

    out = st.stats()
    out["kb"]["by_mechanism_class"] = kb_by_mc
    out["db"] = db_info
    return 200, {}, {"ok": True, **out}


def v_review_export(ctx: Ctx):
    """按指定格式导出审查结果（复用 core/exporter.py）。

    请求体与 POST /api/review 相同；``format`` 取 json / csv / markdown。
    CSV 便于用电子表格汇总，Markdown 便于粘贴进病历或随访记录。
    """
    from core.engine import parse_prescription, patient_from_payload, run_review
    from core.exporter import export_csv, export_json, export_markdown

    body = ctx.need_body()
    fmt = (ctx.q1("format", "json") or "json").strip().lower()
    if fmt not in ("json", "csv", "markdown"):
        raise InvalidRecord("validation failed", [
            {"field": "format", "code": "enum",
             "message": "必须为 json / csv / markdown"}])

    kb = ctx.store.kb
    patient = patient_from_payload(body.get("patient") or {})
    items = parse_prescription(body.get("rx", "") or "", kb)
    result = run_review(patient, items, kb)

    stamp = date.today().isoformat()
    if fmt == "csv":
        return 200, {"Content-Type": "text/csv; charset=utf-8",
                     "Content-Disposition": f'attachment; filename="medsafe_review_{stamp}.csv"'}, \
            export_csv(result, patient)
    if fmt == "markdown":
        return 200, {"Content-Type": "text/markdown; charset=utf-8",
                     "Content-Disposition": f'attachment; filename="medsafe_review_{stamp}.md"'}, \
            export_markdown(result, patient)
    res = json.loads(export_json(result, patient))
    return 200, {}, {"ok": True, "revision": ctx.store.revision, **res}


def v_admin_reload(ctx: Ctx):
    # force=True：强制重读全部层文件，以便拾取外部对手改过的 JSON
    ctx.store.reload(force=True)
    return 200, {}, {"ok": True, "action": "reloaded",
                     "revision": ctx.store.revision, **ctx.store.stats()["kb"]}


def v_admin_resync(ctx: Ctx):
    res = ctx.store.resync_db(actor="api")
    return 200, {}, {"ok": True, "action": "resynced", "result": res}


# ---------------------------------------------------------------------- #
# 路由表
# ---------------------------------------------------------------------- #
ROUTES: Tuple[Route, ...] = (
    Route("GET", re.compile(r"^/api/v1/health$"), "健康检查与版本信息", v_health),
    Route("GET", re.compile(r"^/api/v1/routes$"), "列出全部路由（防文档漂移）", v_routes),
    Route("GET", re.compile(r"^/api/v1/meta$"), "枚举字典（作用类型/严重度/实体类型）", v_meta),

    Route("GET", re.compile(r"^/api/v1/drugs$"), "药品列表（关键字/分类/分页）", v_list_drugs),
    Route("POST", re.compile(r"^/api/v1/drugs$"), "创建药品", v_create_drug),
    Route("GET", re.compile(r"^/api/v1/drugs/(?P<drug_id>[^/]+)$"), "药品详情", v_get_drug),
    Route("PUT", re.compile(r"^/api/v1/drugs/(?P<drug_id>[^/]+)$"), "全量替换药品", v_put_drug),
    Route("DELETE", re.compile(r"^/api/v1/drugs/(?P<drug_id>[^/]+)$"), "删除药品（可选级联）", v_delete_drug),

    Route("GET", re.compile(r"^/api/v1/interactions$"), "相互作用列表（多条件过滤）", v_list_interactions),
    Route("POST", re.compile(r"^/api/v1/interactions$"), "创建相互作用", v_create_interaction),
    Route("GET", re.compile(r"^/api/v1/interactions/query$"), "多药物组合查询（GET）", v_query_get),
    Route("POST", re.compile(r"^/api/v1/interactions/query$"), "多药物组合查询（POST）", v_query_post),
    Route("GET", re.compile(r"^/api/v1/interactions/(?P<interaction_id>.+)$"), "相互作用详情", v_get_interaction),
    Route("PUT", re.compile(r"^/api/v1/interactions/(?P<interaction_id>.+)$"), "全量替换相互作用", v_put_interaction),
    Route("DELETE", re.compile(r"^/api/v1/interactions/(?P<interaction_id>.+)$"), "删除相互作用", v_delete_interaction),

    Route("GET", re.compile(r"^/api/v1/categories$"), "药理分类筛选与计数", v_categories),
    Route("POST", re.compile(r"^/api/v1/review/export$"), "按 json/csv/markdown 导出审查结果", v_review_export),
    Route("GET", re.compile(r"^/api/v1/export$"), "批量导出（json / ndjson）", v_export),
    Route("POST", re.compile(r"^/api/v1/import$"), "批量导入（默认 dry_run）", v_import),
    Route("GET", re.compile(r"^/api/v1/stats$"), "知识库与数据库统计", v_stats),

    Route("POST", re.compile(r"^/api/v1/admin/reload$"), "从磁盘强制重载知识库", v_admin_reload),
    Route("POST", re.compile(r"^/api/v1/admin/resync$"), "以 JSON 为准全量镜像到 SQLite", v_admin_resync),
)


def resolve(method: str, path: str):
    """解析路由。

    Returns:
        ``(view, params, allowed_methods)``；命中且方法匹配时 allowed 为 None，
        仅路径命中时返回该路径允许的方法列表（用于 405 + Allow 头），
        完全未命中时 view 与 allowed 均为 None（404）。
    """
    allowed: List[str] = []
    for r in ROUTES:
        m = r.pattern.match(path)
        if not m:
            continue
        if r.method == method:
            return r.view, m.groupdict(), None
        allowed.append(r.method)
    return None, None, sorted(set(allowed)) if allowed else None


def handle(method: str, path: str, query, body) -> Tuple[int, dict, Any]:
    """统一入口：解析路由、执行视图、把异常映射为 HTTP 状态码。"""
    view, params, allowed = resolve(method, path)
    if view is None:
        if allowed:
            return 405, {"Allow": ", ".join(allowed)}, {
                "ok": False, "error": "method not allowed", "allow": allowed}
        return 404, {}, {"ok": False, "error": "not found"}
    ctx = Ctx(store_mod.get_store(), query, body)
    # 路径参数必须解码：食物/疾病类主键含中文段
    # （如 drug-food__levothyroxine__大豆制品），客户端会做百分号编码。
    params = {k: unquote(v) for k, v in (params or {}).items()}
    try:
        return view(ctx, **params)
    except InvalidRecord as exc:
        return 400, {}, {"ok": False, "error": str(exc), "details": exc.details}
    except NotFound as exc:
        return 404, {}, {"ok": False, "error": str(exc)}
    except Conflict as exc:
        return 409, {}, {"ok": False, "error": str(exc), "details": exc.details}
    except StoreUnavailable as exc:
        return 503, {}, {"ok": False, "error": str(exc)}
    except StoreError as exc:
        return 400, {}, {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 — 兜底避免线程内异常导致连接悬挂
        # 未预期异常必须留下堆栈，否则只回一个 repr(e) 会让线上问题无法定位
        logging.getLogger("medsafe").exception(
            "API 未预期异常：%s %s", method, path)
        return 500, {}, {"ok": False, "error": repr(exc)}