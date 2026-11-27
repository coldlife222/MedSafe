# -*- coding: utf-8 -*-
"""测试夹具与断言助手。

关键约束：**绝不触碰真实的 data/ 目录与 medsafe.db**。
每个用例都在临时工作区里复制一份知识库 JSON，数据库也指向临时文件。
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote

MEDSAFE = Path(__file__).resolve().parent.parent
REAL_DATA = MEDSAFE / "data"
if str(MEDSAFE) not in sys.path:
    sys.path.insert(0, str(MEDSAFE))


def qp(text) -> str:
    """URL 编码查询值：http.client 要求请求行是 ASCII。"""
    return quote(str(text), safe="")


class TempWorkspace:
    """临时知识库工作区：复制 data/*.json，并提供一个临时数据库路径。"""

    def __init__(self):
        self.path = Path(tempfile.mkdtemp(prefix="medsafe_test_"))
        for f in REAL_DATA.glob("*.json"):
            shutil.copy2(f, self.path / f.name)
        self.db_path = str(self.path / "test.db")

    def cleanup(self):
        shutil.rmtree(self.path, ignore_errors=True)


class ServerFixture:
    """把 knowledge store 注入 web.serve 并起一个真实 HTTP 服务。

    端口传 0 由内核分配，避免与开发机上正在运行的服务冲突。
    """

    def __init__(self, workspace: TempWorkspace):
        from store import KnowledgeStore, set_store

        self.workspace = workspace
        self.store = KnowledgeStore(data_dir=str(workspace.path),
                                    db_path=workspace.db_path)
        set_store(self.store)

        import web.serve as srv

        self.srv = srv
        self.server = srv.create_server(port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def request(self, method, path, body=None, headers=None,
                ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h = dict(headers or {})
        payload = None
        if body is not None:
            if isinstance(body, (dict, list)):
                payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            elif isinstance(body, str):
                payload = body.encode("utf-8")
            else:
                payload = body
            h.setdefault("Content-Type", ctype)
        conn.request(method, path, payload, h)
        resp = conn.getresponse()
        raw = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            obj = None
        return resp.status, obj, hdrs, raw

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        from store import set_store

        set_store(None)
        # 关闭知识库写穿层持有的 SQLite 镜像连接，避免 ResourceWarning 连接泄漏
        try:
            self.store.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# ---------------------------------------------------------------------- #
# 公共样例数据
# ---------------------------------------------------------------------- #
NEW_DRUG = {
    "id": "test_drug", "name": "测试药", "english": "Testdrug",
    "aliases": ["测试别名"], "brand_names": ["测试商品名"],
    "category": "测试类 / 子类", "class_detail": "用于测试的机制说明",
    "indications": "适应症描述", "common_dosage": "10mg 每日1次", "route": "口服",
    "pregnancy_category": "C", "max_single_mg": 10, "max_daily_mg": 20,
    "pediatric": "caution", "renal_adjust": False, "hepatic_adjust": True,
    "food_relation": "after_food", "interval_hours": 24,
    "contraindications": "禁忌描述", "contraindicated_conditions": ["肝病"],
    "adverse_reactions": "不良反应描述", "precautions": "注意事项描述",
    "notes": "", "source": "测试数据",
}

NEW_INTERACTION = {
    "type": "drug_drug", "a": "test_drug", "b": "warfarin", "severity": "severe",
    "mechanism_class": "metabolism", "mechanism": "测试机制",
    "recommendation": "测试建议", "source": "测试数据",
}


def make_patient(**kw):
    base = {"name": "测试患者", "age": "70", "weight_kg": "60", "sex": "女"}
    base.update(kw)
    return base