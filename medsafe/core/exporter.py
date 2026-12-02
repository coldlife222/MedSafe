# -*- coding: utf-8 -*-
"""报告导出模块：将审查结果序列化为多种格式。

支持 JSON（机器可读）、CSV（逐条发现）、Markdown（人类可读），
便于归档、二次处理与嵌入电子病历系统。
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, List


def _findings_as_dicts(result: Any) -> List[Dict[str, Any]]:
    """将审查结果中的发现列表转为可序列化字典列表。

    字段名与 core.models.Finding 保持一致：维度字段是 ``category``
    （不是 dimension），严重度是枚举，需取其中文 value 才有可读性。
    """
    findings = getattr(result, "findings", []) or []
    out: List[Dict[str, Any]] = []
    for f in findings:
        sev = getattr(f, "severity", None)
        if hasattr(sev, "value"):
            sev = sev.value
        out.append(
            {
                "severity": sev or "",
                "category": getattr(f, "category", "") or "",
                "title": getattr(f, "title", "") or "",
                "detail": getattr(f, "detail", "") or "",
                "recommendation": getattr(f, "recommendation", "") or "",
                "drugs": list(getattr(f, "drugs", []) or []),
            }
        )
    return out


def _top_severity_text(result: Any) -> str:
    """取最高风险等级的中文文本。

    ``ReviewResult`` 暴露的是 ``top_severity()`` 方法而非属性，
    且返回 Severity 枚举，需要取 value。
    """
    fn = getattr(result, "top_severity", None)
    if callable(fn):
        try:
            sev = fn()
            return getattr(sev, "value", str(sev))
        except Exception:  # noqa: BLE001
            return ""
    return ""


def _summary_notes_as_dicts(result: Any) -> List[Dict[str, Any]]:
    """把合并同类项后的患者用药总结表转为字典列表。

    ``ReviewResult.summary_notes`` 的元素是 ``SummaryNote``，
    其 ``to_dict()`` 已把枚举转成中文 value，直接复用即可。
    """
    notes = getattr(result, "summary_notes", []) or []
    out: List[Dict[str, Any]] = []
    for n in notes:
        fn = getattr(n, "to_dict", None)
        if callable(fn):
            out.append(fn())
        else:
            out.append({"text": str(n)})
    return out


def export_json(result: Any, patient: Any = None, **kwargs: Any) -> str:
    """导出为 JSON 字符串。

    Args:
        result: ReviewResult（含 findings 与 top_severity()）。
        patient: 可选的 Patient 对象；ReviewResult 本身不持有患者信息，
            因此需由调用方显式传入。
        kwargs: 透传给 json.dumps 的额外参数。
    """
    payload = {
        "patient": _patient_dict(patient),
        "highest_severity": _top_severity_text(result),
        "summary": _summary_text(result),
        "summary_notes": _summary_notes_as_dicts(result),
        "findings": _findings_as_dicts(result),
    }
    kwargs.setdefault("ensure_ascii", False)
    kwargs.setdefault("indent", 2)
    return json.dumps(payload, **kwargs)


def _patient_dict(patient: Any) -> Dict[str, Any]:
    """导出患者个体化参数。

    必须包含肝/肾功能、妊娠状态与合并症——这些正是驱动剂量调整与
    禁忌判定的依据，缺失会让导出的报告失去可复核性。
    """
    if patient is None:
        return {}
    if isinstance(patient, dict):
        return patient
    out = {}
    for key in ("name", "age", "weight_kg", "sex", "pregnancy", "renal", "hepatic",
                "allergies", "comorbidities"):
        val = getattr(patient, key, None)
        if hasattr(val, "value"):     # 枚举取中文 value
            val = val.value
        out[key] = val
    return out


def _summary_text(result: Any) -> str:
    fn = getattr(result, "summary_line", None)
    return fn() if callable(fn) else ""


def export_csv(result: Any, patient: Any = None) -> str:
    """导出为 CSV 字符串（含表头），便于用电子表格做统计。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["severity", "category", "title", "detail", "recommendation", "drugs"])
    for f in _findings_as_dicts(result):
        writer.writerow([f["severity"], f["category"], f["title"],
                         f["detail"], f["recommendation"], "、".join(f["drugs"])])
    return buf.getvalue()


def export_markdown(result: Any, patient: Any = None) -> str:
    """导出为 Markdown 文本报告。"""
    lines = ["# MedSafe 处方审查报告", ""]
    pd = _patient_dict(patient)
    if pd:
        meta = "、".join(f"{k}={v}" for k, v in pd.items() if v not in (None, "", []))
        if meta:
            lines += [f"**患者**：{meta}", ""]
    lines.append(f"**最高风险等级**：{_top_severity_text(result)}")
    summary = _summary_text(result)
    if summary:
        lines.append(f"**汇总**：{summary}")
    lines.append("")
    notes = _summary_notes_as_dicts(result)
    if notes:
        lines += ["## 患者用药总结表（同类注意事项已合并）", "",
                  "| # | 注意事项 | 涉及药品 | 等级 |", "|---|---|---|---|"]
        for i, n in enumerate(notes, 1):
            lines.append(
                f"| {i} | {n.get('text', '')} | "
                f"{'、'.join(n.get('drugs') or []) or '—'} | {n.get('severity', '')} |"
            )
        lines.append("")
    for f in _findings_as_dicts(result):
        lines.append(f"- **[{f['severity']}]** {f['title']}（{f['category']}）")
        if f["detail"]:
            lines.append(f"  - 说明：{f['detail']}")
        if f["recommendation"]:
            lines.append(f"  - 建议：{f['recommendation']}")
    return "\n".join(lines)
