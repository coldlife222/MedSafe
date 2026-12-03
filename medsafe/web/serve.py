"""MedSafe 处方智能审查台 —— 本地 Web 服务（零依赖，离线运行）。

把五维审查引擎 + 知识库(JSON) + 数据库(SQLite) 接到浏览器，
让 5 个板块（患者档案 / 处方录入 / 审查结果 / 报告导出 / 知识库检索）用真实数据跑起来。
仅依赖 Python 标准库，无需 pip install。

启动：
    python web/serve.py [port]        # 默认 8000
    python main.py --web [port]        # 同上
访问：http://localhost:8000
"""

from __future__ import annotations

import json
import os
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ROOT = os.path.dirname(os.path.abspath(__file__))
MEDSAFE = os.path.dirname(ROOT)
# 两种启动方式都要能用：python web/serve.py（web/ 为脚本目录）与
# python main.py --web（经 web.serve 包路径导入）。显式补全两条路径，
# 保证 `import api`（web/api.py）在两种方式下都能解析。
for _p in (MEDSAFE, ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.constants import SEVERITY_RANK
from core.data_loader import load_knowledge_base
from core.engine import parse_prescription, patient_from_payload, run_review
from core.models import (
    Patient, PregnancyStatus, RenalFunction, HepaticFunction, Severity,
)
from core.report import build_html
from core.schema import mechanism_class_label
from core.validator import validate_age, validate_weight

import store as store_mod

DEFAULT_HOST = "127.0.0.1"
# 允许的 Host / Origin 主机集合（防 DNS rebinding 与跨站写入）
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def _snapshot():
    """取一次知识库快照。

    请求处理过程中必须只取一次并整段复用——审查引擎与主键解析若各自
    读取全局状态，热重载时会出现「药名用旧版匹配、规则用新版审查」的
    割裂结果。存储实例由 store 模块懒加载，import 本模块不再读取磁盘。
    """
    return store_mod.get_store().kb

_SEV_RANK = SEVERITY_RANK
# KB 中相互作用 severity 以英文存储（contra/severe/moderate/mild/info），与前端 css class 一致
_SEV_CSS = {"contra": "contra", "severe": "severe", "moderate": "moderate",
            "mild": "mild", "info": "info"}
_SEV_LABEL = {"contra": "禁忌", "severe": "严重", "moderate": "中等",
              "mild": "轻度", "info": "提示"}
_LVL_MAP = {"禁忌": "contra", "严重": "severe", "中等": "moderate", "轻度": "mild"}


def _to_patient(p: dict) -> Patient:
    """把前端 JSON 映射成 Patient 模型。

    实现已收敛到 core.engine.patient_from_payload，此处仅保留原函数名，
    避免界面层与 REST 层出现两份容易走样的转换逻辑。
    """
    return patient_from_payload(p)


def _validate_patient_input(p: dict) -> list:
    """校验患者参数，返回错误信息列表。

    仅在**填写了值**时校验：界面允许不填年龄/体重（按「不参与该维度判断」处理），
    若把空值也当错误，会把既有可用的流程变成报错。
    """
    p = p or {}
    errors = []
    if str(p.get("age") or "").strip():
        errors += validate_age(p.get("age"))
    if str(p.get("weight_kg") or "").strip():
        errors += validate_weight(p.get("weight_kg"))
    return errors


def _run(payload: dict, kb=None) -> dict:
    """执行一次完整五维审查，返回可序列化结果。

    ``kb`` 由调用方传入并在整段处理中复用，避免解析与审查读取到
    不同版本的知识库快照。
    """
    patient_errors = _validate_patient_input(payload.get("patient") or {})
    if patient_errors:
        # 以前这类非法输入会被静默转成 None（如年龄填「abc」），
        # 审查照常进行但年龄相关维度失效；这里改为显式报错。
        return {
            "ok": False,
            "error": "invalid patient parameters",
            "details": [{"field": "patient", "code": "invalid", "message": e}
                        for e in patient_errors],
        }
    kb = kb or _snapshot()
    patient = _to_patient(payload.get("patient", {}) or {})
    rx = payload.get("rx", "") or ""
    items = parse_prescription(rx, kb)
    result = run_review(patient, items, kb)
    parsed = [
        {
            "name": it.matched_name or it.raw_name,
            "dose_mg": it.dose_mg,
            "times": it.times_per_day,
            "recognized": bool(it.drug_id),
        }
        for it in items
    ]
    findings = sorted(result.findings, key=lambda f: -_SEV_RANK.get(f.severity, 0))
    return {
        "ok": True,
        "top": result.top_severity().value,
        "summary": result.summary_line(),
        "parsed": parsed,
        "findings": [f.to_dict() for f in findings],
        "schedule_hints": result.schedule_hints,
        "summary_notes": [n.to_dict() for n in result.summary_notes],
        "by_category": {k: len(v) for k, v in result.by_category().items()},
    }


def _drug_card(d: dict) -> dict:
    return {
        "type": "drug",
        "id": d.get("id"),
        "name": d.get("name"),
        "category": d.get("category", ""),
        "brand": ", ".join(d.get("brand_names", []) or []),
        "indications": d.get("indications", ""),
        "common_dosage": d.get("common_dosage", ""),
        "route": d.get("route", ""),
        "contraindications": d.get("contraindications", ""),
        "precautions": d.get("precautions", ""),
        "source": d.get("source", ""),
        "updated": d.get("updated", ""),
    }


def _inter_card(it: dict, kb=None) -> dict:
    """把知识库一条相互作用规则转成前端卡片（含 subtype 便于按 ddi/food/disease 过滤）。"""
    kb = kb or _snapshot()
    a = kb.get_drug(it["a"])
    an = a["name"] if a else it["a"]
    if it.get("type") == "drug-food":
        title = f"[食物] {an} × {it.get('b', '')}"
    elif it.get("type") == "drug-disease":
        title = f"[疾病] {an} × {it.get('b', '')}"
    else:
        b = kb.get_drug(it["b"])
        bn = b["name"] if b else it["b"]
        title = f"[药物] {an} × {bn}"
    return {
        "type": "inter",
        "subtype": it.get("type"),
        "title": title,
        "severity": it.get("severity"),
        "severity_label": _SEV_LABEL.get(it.get("severity"), it.get("severity")),
        "sev_class": _SEV_CSS.get(it.get("severity"), "info"),
        "mechanism_class": it.get("mechanism_class"),
        "mechanism_class_label": mechanism_class_label(it.get("mechanism_class")),
        "mechanism": it.get("mechanism", ""),
        "recommendation": it.get("recommendation", ""),
        "source": it.get("source", ""),
        "updated": it.get("updated", ""),
    }


def _kb(mode: str, q: str, kb=None):
    kb = kb or _snapshot()
    q = (q or "").strip()
    if mode == "all":  # 一次性返回全部（药品 + 相互作用），前端本地搜索/过滤
        hits = [_drug_card(d) for d in kb.all_drugs()]
        hits += [_inter_card(it, kb) for it in kb.all_interactions()]
        return hits
    if mode == "category":
        return [_drug_card(d) for d in kb.search_drugs_by_category(q)]
    if mode == "severity":
        lvl = _LVL_MAP.get(q, q)
        return [_inter_card(it, kb) for it in kb.get_interactions_by_severity(lvl)]
    # 默认：按药名/别名/商品名（空查询返回全部药品）
    return [_drug_card(d) for d in kb.search_drugs(q)]


def _stats(kb=None) -> dict:
    kb = kb or _snapshot()
    db_drugs = db_inter = None
    db_available = False
    db = None
    try:
        from db import MedSafeDB, DEFAULT_DB_PATH

        db = MedSafeDB(DEFAULT_DB_PATH)
        db_drugs = db.count_drugs()
        db_inter = db.count_interactions()
        db_available = True
    except Exception:
        db_available = False
    finally:
        if db is not None:
            db.close()
    return {
        "kb_drugs": kb.drug_count(),
        "kb_interactions": kb.interaction_count(),
        "db_drugs": db_drugs,
        "db_interactions": db_inter,
        "db_available": db_available,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "MedSafe/1.0"
    # keep-alive：默认 HTTP/1.0 每条请求都要新建 TCP，实测改为 1.1 后
    # 同一端点吞吐提升约 4 倍。所有响应均已设置 Content-Length，可安全复用连接。
    protocol_version = "HTTP/1.1"
    MAX_BODY = 2 * 1024 * 1024  # 2MB

    def log_message(self, *args):  # 静默访问日志
        pass

    # ---------------- 响应辅助 ----------------
    def _send_json(self, obj, code=200, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            if k.lower() in ("content-type", "content-length"):
                continue
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text, code=200, headers=None):
        body = text.encode("utf-8")
        hdrs = dict(headers or {})
        ctype = hdrs.pop("Content-Type", "text/plain; charset=utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_html_file(self, path, code=200):
        try:
            with open(path, "rb") as fh:
                body = fh.read()
        except FileNotFoundError:
            self._send_json({"error": "index.html not found"}, 404)
            return
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, body, code=200, headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------------- 安全守卫 ----------------
    def _origin_allowed(self) -> bool:
        """拒绝非本机来源的请求。

        本服务是无鉴权的本地写接口：任意网页都能对本机回环地址发起
        简单请求（无需预检）删除药品，因此必须限制 Host 与 Origin，
        同时**不**下发 Access-Control-Allow-Origin，避免响应被跨站读取。
        """
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0] or "127.0.0.1"
        if host not in _ALLOWED_HOSTS:
            return False
        origin = self.headers.get("Origin")
        if origin:
            from urllib.parse import urlparse as _up
            ohost = _up(origin).hostname
            if ohost not in _ALLOWED_HOSTS:
                return False
        return True

    def _read_json_body(self):
        """读取并解析 JSON 请求体，返回 (payload, (obj, code) 或 None)。"""
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length > self.MAX_BODY:
            return None, ({"ok": False, "error": "request body too large"}, 413)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return None, None
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype != "application/json":
            return None, ({"ok": False, "error": "unsupported media type",
                           "details": [{"field": "Content-Type", "code": "unsupported",
                                        "message": "仅支持 application/json"}]}, 415)
        try:
            return json.loads(raw.decode("utf-8")), None
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None, ({"ok": False, "error": "invalid json"}, 400)

    def _api(self, method: str, path=None, query=None):
        """把 /api/v1 请求交给 web.api 处理。"""
        import api as api_mod

        if path is None:
            parsed = urlparse(self.path)
            path, query = parsed.path, parse_qs(parsed.query)
        if not self._origin_allowed():
            return self._send_json({"ok": False, "error": "origin not allowed"}, 403)
        body, err = self._read_json_body()
        if err is not None:
            return self._send_json(err[0], err[1])
        status, headers, obj = api_mod.handle(method, path, query, body)
        if isinstance(obj, str):
            return self._send_text(obj, status, headers)
        headers = dict(headers or {})
        headers.setdefault("X-KB-Revision", str(store_mod.get_store().revision))
        self._send_json(obj, status, headers)

    # ---------------- 路由 ----------------
    def do_GET(self):
        parsed = urlparse(self.path)
        route = parsed.path
        if route.startswith("/api/v1/"):
            return self._api("GET", route, parse_qs(parsed.query))
        if route in ("/", "/index.html"):
            self._send_html_file(os.path.join(ROOT, "index.html"))
            return
        kb = _snapshot()
        qs = parse_qs(parsed.query)
        if route == "/api/kb":
            mode = qs.get("mode", ["name"])[0]
            q = qs.get("q", [""])[0]
            self._send_json({"ok": True, "mode": mode, "q": q,
                             "revision": store_mod.get_store().revision,
                             "hits": _kb(mode, q, kb)})
            return
        if route == "/api/stats":
            self._send_json({"ok": True, **_stats(kb)})
            return
        self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        route = parsed.path
        if route.startswith("/api/v1/"):
            return self._api("POST", route, parse_qs(parsed.query))
        body, err = self._read_json_body()
        if err is not None:
            return self._send_json(err[0], err[1])
        payload = body if isinstance(body, dict) else {}
        kb = _snapshot()
        if route == "/api/review":
            try:
                self._send_json(_run(payload, kb))
            except Exception as e:  # noqa
                self._send_json({"ok": False, "error": repr(e)}, 500)
            return
        if route == "/api/report":
            patient_errors = _validate_patient_input(payload.get("patient") or {})
            if patient_errors:
                self._send_json({"ok": False, "error": "invalid patient parameters",
                                 "details": [{"field": "patient", "code": "invalid",
                                              "message": e} for e in patient_errors]}, 400)
                return
            try:
                patient = _to_patient(payload.get("patient", {}) or {})
                items = parse_prescription(payload.get("rx", "") or "", kb)
                result = run_review(patient, items, kb)
                html = build_html(patient, items, result)
                self._send_bytes(html.encode("utf-8"), 200,
                                 {"Content-Type": "text/html; charset=utf-8"})
            except Exception as e:  # noqa
                self._send_json({"ok": False, "error": repr(e)}, 500)
            return
        self._send_json({"error": "not found"}, 404)

    def do_PUT(self):
        route = urlparse(self.path).path
        if route.startswith("/api/v1/"):
            return self._api("PUT")
        self._send_json({"error": "not found"}, 404)

    def do_DELETE(self):
        route = urlparse(self.path).path
        if route.startswith("/api/v1/"):
            return self._api("DELETE")
        self._send_json({"error": "not found"}, 404)

    def _unsupported_method(self):
        """未实现的方法：/api/v1 下由路由层返回 405 + Allow，其余 404。

        若不接管，BaseHTTPRequestHandler 会对未定义 do_XXX 的方法直接
        返回 501，客户端拿不到「路径存在但不支持该方法」的信息。
        """
        route = urlparse(self.path).path
        if route.startswith("/api/v1/"):
            return self._api(self.command)
        self._send_json({"error": "not found"}, 404)

    do_PATCH = _unsupported_method
    do_OPTIONS = _unsupported_method


class _MedSafeServer(ThreadingHTTPServer):
    """屏蔽客户端主动断连造成的堆栈噪音。

    测试与高并发下，客户端在响应写出前断开连接会触发
    ``ConnectionResetError``（WinError 10054）/``BrokenPipeError``/``TimeoutError``，
    标准库默认 ``handle_error`` 会打印整段堆栈。这属于正常网络现象而非
    服务端缺陷，予以静默；其余异常仍按默认行为输出，便于定位真实问题。
    """

    def handle_error(self, request, client_address):  # noqa: D102
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def create_server(host: str = DEFAULT_HOST, port: int = 8000,
                  handler=None) -> ThreadingHTTPServer:
    """构建 HTTP 服务实例（供 run() 与测试/基准复用）。

    测试传 ``port=0`` 由内核分配空闲端口，避免固定端口冲突。
    """
    return _MedSafeServer((host, port), handler or Handler)


def run(port: int = 8000, open_browser: bool = True, host: str = DEFAULT_HOST):
    try:
        server = create_server(host, port)
    except OSError as e:
        print(f"[MedSafe] 无法绑定端口 {port}：{e}")
        return
    if host not in _ALLOWED_HOSTS:
        print(f"[MedSafe] 警告：绑定到非本机地址 {host}，"
              f"写接口存在被局域网访问的风险，建议保持 127.0.0.1。")
    url = f"http://{host}:{port}/"
    info = _stats()
    print("=" * 60)
    print("MedSafe 处方智能审查台 · 本地 Web 服务")
    print("=" * 60)
    print(f"知识库：{info['kb_drugs']} 种药品 / {info['kb_interactions']} 条相互作用")
    if info["db_available"]:
        print(f"数据库：{info['db_drugs']} 药 / {info['db_interactions']} 相互作用（已连接）")
    else:
        print("数据库：未连接 — 引擎与知识库仍可用")
    print(f"访问：{url}")
    print(f"REST API：{url}api/v1/health（接口清单见 {url}api/v1/routes）")
    print("按 Ctrl+C 停止。")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
        server.shutdown()


if __name__ == "__main__":
    p = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8000
    run(port=p)
