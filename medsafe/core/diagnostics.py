# -*- coding: utf-8 -*-
"""诊断模块：生成本机运行环境自检报告。

用于「关于 / 诊断」界面与 CLI，汇总配置、知识库规模、数据库状态，
便于用户与运维快速定位问题（如知识库为空、数据库缺失、版本不符）。
"""
from __future__ import annotations

import os
import platform
import sys
from dataclasses import dataclass, field
from typing import Dict, List

from .config import AppConfig
from .data_loader import load_knowledge_base
from . import __version__ as _CORE_VERSION


@dataclass
class DiagnosticReport:
    """诊断报告数据，以键值对形式组织。"""

    items: Dict[str, str] = field(default_factory=dict)

    def lines(self) -> List[str]:
        """返回「键：值」文本行列表。"""
        return [f"{k}：{v}" for k, v in self.items.items()]

    def render_text(self) -> str:
        """渲染为纯文本诊断报告。"""
        return "\n".join(self.lines())


def collect(cfg: "AppConfig | None" = None) -> DiagnosticReport:
    """采集运行环境信息，返回 DiagnosticReport。

    Args:
        cfg: 可选已加载配置；为 None 时按默认/环境变量加载。
    """
    cfg = cfg or AppConfig.load()
    rep = DiagnosticReport()
    rep.items["软件版本"] = f"MedSafe {_CORE_VERSION}"
    rep.items["Python"] = f"{sys.version.split()[0]} ({platform.python_implementation()})"
    rep.items["操作系统"] = f"{platform.system()} {platform.release()}"
    rep.items["根目录"] = cfg.root_dir
    rep.items["知识库目录"] = cfg.knowledge_base_dir
    rep.items["数据库路径"] = cfg.db_path
    rep.items["数据库存在"] = "是" if os.path.exists(cfg.db_path) else "否"
    rep.items["日志路径"] = cfg.log_path

    try:
        kb = load_knowledge_base(cfg.knowledge_base_dir)
        rep.items["药品数"] = str(kb.drug_count())
        rep.items["相互作用数"] = str(kb.interaction_count())
        rep.items["知识库加载"] = "成功"
    except Exception as exc:  # noqa: BLE001 - 诊断需捕获一切异常并展示
        rep.items["知识库加载"] = f"失败：{exc}"
    return rep
