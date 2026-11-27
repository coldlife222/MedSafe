# -*- coding: utf-8 -*-
"""常量与映射：集中定义严重度排序、维度标签与展示配色。

供报告渲染、界面与导出模块共享，避免取值散落各处导致不一致。
"""
from __future__ import annotations

from .models import Severity

# 严重度排序（数值越大越严重），用于结果排序与最高等级判定。
# 由 Severity.rank() 派生，保证与数据模型只有一处取值来源。
SEVERITY_RANK = {sev: Severity.rank(sev) for sev in Severity}

# 五个审查维度的内部键 -> 中文标签（与设计说明书 / 用户手册保持一致）
DIMENSION_LABELS = {
    "interaction": "药物相互作用",
    "dosage": "剂量超限",
    "contraindication": "禁忌·过敏·妊娠",
    "duplication": "重复用药",
    "timing": "给药时机",
}

# 严重度 -> 展示色（HTML / CSS 用，红=高危，蓝=提示）
SEVERITY_COLOR = {
    Severity.CONTRA: "#b30000",
    Severity.SEVERE: "#d32f2f",
    Severity.MODERATE: "#ef6c00",
    Severity.MILD: "#f9a825",
    Severity.INFO: "#1565c0",
}

# 严重度展示顺序（由重到轻），报告与界面据此分组渲染
SEVERITY_ORDER = [
    Severity.CONTRA,
    Severity.SEVERE,
    Severity.MODERATE,
    Severity.MILD,
    Severity.INFO,
]


def rank(sev: Severity) -> int:
    """返回严重度排序值（越大越严重）。"""
    return SEVERITY_RANK.get(sev, 0)


def color_of(sev: Severity) -> str:
    """返回严重度对应的展示色（十六进制）。"""
    return SEVERITY_COLOR.get(sev, "#333333")
