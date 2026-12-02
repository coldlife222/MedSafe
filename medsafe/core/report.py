"""审查结果报告生成。

将 ReviewResult 渲染为：
  - 可打印 HTML（GUI 预览与导出用）
  - 纯文本（剪贴板/命令行用）
二者均包含分级警示、个体化建议与免责声明。
"""

from __future__ import annotations

from typing import List

from .constants import SEVERITY_COLOR, SEVERITY_ORDER
from .models import Patient, PrescriptionItem, ReviewResult, Severity

_SEV_COLOR = SEVERITY_COLOR

_SEV_ORDER = SEVERITY_ORDER


def _esc(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _patient_line(patient: Patient) -> str:
    parts = [f"年龄：{patient.age if patient.age is not None else '未填'}"]
    parts.append(f"性别：{patient.sex}")
    parts.append(f"妊娠：{patient.pregnancy.value}")
    parts.append(f"肾功能：{patient.renal.value}")
    parts.append(f"肝功能：{patient.hepatic.value}")
    if patient.allergies:
        parts.append(f"过敏史：{', '.join(patient.allergies)}")
    if patient.comorbidities:
        parts.append(f"合并症：{', '.join(patient.comorbidities)}")
    return "　".join(parts)


def _rx_lines(items: List[PrescriptionItem]) -> List[str]:
    out = []
    for i, it in enumerate(items, 1):
        label = it.matched_name or it.raw_name
        dose = f"{it.dose_mg:g}mg" if it.dose_mg is not None else "剂量未填"
        freq = f"每日{it.times_per_day}次" if it.times_per_day else "频次未填"
        status = "" if it.drug_id else "（未识别）"
        out.append(f"{i}. {label}　{dose}　{freq}{status}")
    return out


def _summary_table(result: ReviewResult) -> str:
    """患者用药总结表：已合并同类项的注意事项，按等级着色。"""
    notes = getattr(result, "summary_notes", None) or []
    if not notes:
        return '<p class="ok">暂无需特别提示的用药注意事项。</p>'
    rows = []
    for i, n in enumerate(notes, 1):
        color = _SEV_COLOR.get(n.severity, "#333")
        drugs = "、".join(n.drugs) if n.drugs else "—"
        rows.append(
            "<tr>"
            f'<td class="idx">{i}</td>'
            f'<td><b>{_esc(n.text)}</b></td>'
            f'<td>{_esc(drugs)}</td>'
            f'<td><span class="sev" style="background:{color}">{_esc(n.severity.value)}</span></td>'
            "</tr>"
        )
    return (
        '<table class="sumtbl"><thead><tr>'
        "<th>#</th><th>注意事项</th><th>涉及药品</th><th>等级</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
        '<p class="tip">表中同一类注意事项已合并为一条，涉及多个药品时统一提示，'
        "避免重复阅读。</p>"
    )


def build_html(patient: Patient, items: List[PrescriptionItem], result: ReviewResult, kb=None) -> str:
    rx = _rx_lines(items)
    rx_html = "".join(f"<li>{_esc(x)}</li>" for x in rx) or "<li>无</li>"

    groups = {s: [] for s in _SEV_ORDER}
    for f in result.findings:
        groups.setdefault(f.severity, []).append(f)

    rows = []
    for sev in _SEV_ORDER:
        for f in groups.get(sev, []):
            color = _SEV_COLOR.get(sev, "#333")
            rows.append(
                f'<div class="finding">'
                f'<div class="badge" style="background:{color}">{_esc(sev.value)}</div>'
                f'<div class="body">'
                f'<div class="title">[{_esc(f.category)}] {_esc(f.title)}</div>'
                f'<div class="detail">{_esc(f.detail)}</div>'
                f'<div class="rec"><b>建议：</b>{_esc(f.recommendation)}</div>'
                f"</div></div>"
            )
    rows_html = "".join(rows) or '<p class="ok">未检出明确风险点，仍建议结合临床判断。</p>'

    hints = "".join(f"<li>{_esc(h)}</li>" for h in result.schedule_hints)

    top = result.top_severity()
    top_color = _SEV_COLOR.get(top, "#333")
    summary = result.summary_line()

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>MedSafe 处方审查报告</title>
<style>
  body {{ font-family: "Microsoft YaHei", system-ui, sans-serif; color:#222; max-width:820px; margin:24px auto; padding:0 16px; }}
  h1 {{ font-size:20px; border-bottom:3px solid #1565c0; padding-bottom:8px; }}
  .meta {{ background:#f5f7fa; padding:10px 14px; border-radius:8px; font-size:13px; line-height:1.9; }}
  h2 {{ font-size:16px; margin-top:22px; color:#1565c0; }}
  ul {{ margin:6px 0; padding-left:20px; }}
  .finding {{ display:flex; gap:10px; align-items:flex-start; border:1px solid #eee; border-radius:8px; padding:10px; margin:8px 0; }}
  .badge {{ color:#fff; font-size:12px; padding:3px 8px; border-radius:12px; white-space:nowrap; margin-top:2px; }}
  .body {{ flex:1; }}
  .title {{ font-weight:700; }}
  .detail {{ font-size:13px; color:#444; margin:4px 0; }}
  .rec {{ font-size:13px; color:#0d47a1; }}
  .verdict {{ font-size:15px; font-weight:700; padding:10px 14px; border-radius:8px; color:#fff; background:{top_color}; }}
  .ok {{ color:#2e7d32; }}
  .sumtbl {{ width:100%; border-collapse:collapse; font-size:13px; margin-top:8px; }}
  .sumtbl th {{ background:#eef3fb; color:#1565c0; text-align:left; padding:8px 10px; border:1px solid #d8e3f3; font-size:12px; }}
  .sumtbl td {{ padding:8px 10px; border:1px solid #e6e6e6; vertical-align:top; }}
  .sumtbl .idx {{ width:34px; color:#888; }}
  .sumtbl .sev {{ color:#fff; font-size:11px; padding:2px 8px; border-radius:10px; white-space:nowrap; }}
  .tip {{ font-size:12px; color:#777; margin-top:6px; }}
  @media print {{ body {{ margin:0; }} .noprint {{ display:none; }} }}
</style></head>
<body>
<h1>MedSafe 处方智能审查报告</h1>
<div class="meta">{_esc(_patient_line(patient))}</div>
<h2>一、处方明细</h2>
<ul>{rx_html}</ul>
<h2>二、总体结论</h2>
<div class="verdict">最高风险等级：{_esc(top.value)}　|　{_esc(summary)}</div>
<h2>三、患者用药总结表（同类注意事项已合并）</h2>
{_summary_table(result)}
<h2>四、分项审查发现</h2>
{rows_html}
<h2>五、个体化用药时间安排</h2>
<ul>{hints}</ul>
<p style="font-size:12px;color:#888;margin-top:24px;border-top:1px solid #ddd;padding-top:8px;">
  免责声明：本报告由 MedSafe 处方智能审查台依据本地知识库自动生成，仅供用药安全参考，
  不能替代执业医师/药师的专业判断。用药请遵医嘱。知识库覆盖范围有限，未识别药品不参与审查。
</p>
</body></html>"""


def build_text(patient: Patient, items: List[PrescriptionItem], result: ReviewResult) -> str:
    lines = ["MedSafe 处方智能审查报告", "=" * 40]
    lines.append("患者：" + _patient_line(patient))
    lines.append("")
    lines.append("处方明细：")
    for x in _rx_lines(items):
        lines.append("  " + x)
    lines.append("")
    lines.append(f"总体结论：最高风险等级【{result.top_severity().value}】 {result.summary_line()}")
    lines.append("")
    lines.append("患者用药总结表（同类注意事项已合并）：")
    notes = getattr(result, "summary_notes", None) or []
    if not notes:
        lines.append("  暂无需特别提示的用药注意事项。")
    for i, n in enumerate(notes, 1):
        drugs = "、".join(n.drugs) if n.drugs else "—"
        lines.append(f"  {i}. 【{n.severity.value}】{n.text}（涉及：{drugs}）")
    lines.append("")
    lines.append("分项审查发现：")
    if not result.findings:
        lines.append("  未检出明确风险点。")
    for f in sorted(result.findings, key=lambda x: -Severity.rank(x.severity)):
        lines.append(f"  【{f.severity.value}】【{f.category}】{f.title}")
        lines.append(f"      说明：{f.detail}")
        lines.append(f"      建议：{f.recommendation}")
    lines.append("")
    lines.append("个体化用药时间安排：")
    for h in result.schedule_hints:
        lines.append("  - " + h)
    lines.append("")
    lines.append("免责声明：本报告由本地软件自动生成，仅供用药安全参考，不能替代专业医疗判断。")
    return "\n".join(lines)
