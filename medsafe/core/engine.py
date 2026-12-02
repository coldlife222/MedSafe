"""审查引擎：处方解析 + 五维检查编排 + 结果汇总。

对外暴露：
  - parse_prescription(text, kb)       解析自由文本处方为 PrescriptionItem 列表
  - run_review(patient, items, kb)     执行全部五个维度检查，返回 ReviewResult
  - review_text(patient, text, kb)     文本处方一步审查
  - patient_from_payload(payload)      HTTP/界面传入的字典 -> Patient 对象
"""

from __future__ import annotations

import re
from typing import List, Optional

from .models import (
    HepaticFunction, Patient, PregnancyStatus, PrescriptionItem, RenalFunction,
    ReviewResult,
)
from .data_loader import KnowledgeBase
from .checks import interaction, dosage, contraindication, duplication, timing
from .summary import build_summary


def patient_from_payload(p: Optional[dict]) -> Patient:
    """把界面/HTTP 传入的字典转换为 Patient 模型。

    枚举字段按中文 value 解析；过敏史与合并症兼容「逗号分隔字符串」与
    「数组」两种写法，避免畸形请求导致 500。空年龄/体重解析为 None，
    表示该维度不参与判断。
    """
    p = p or {}

    def _int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    def _float(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def _split(v):
        if isinstance(v, (list, tuple)):
            items = list(v)
        else:
            items = (v or "").split(",")
        return [str(x).strip() for x in items if str(x).strip()]

    return Patient(
        name=(p.get("name") or "").strip() or "匿名",
        age=_int(p.get("age")),
        weight_kg=_float(p.get("weight_kg")),
        sex=p.get("sex", "未知") or "未知",
        pregnancy=PregnancyStatus(p.get("pregnancy", "无") or "无"),
        renal=RenalFunction(p.get("renal", "正常") or "正常"),
        hepatic=HepaticFunction(p.get("hepatic", "正常") or "正常"),
        allergies=_split(p.get("allergies")),
        comorbidities=_split(p.get("comorbidities")),
    )


def parse_prescription(text: str, kb: KnowledgeBase) -> List[PrescriptionItem]:
    """将多行文本处方解析为结构化用药项。

    支持格式（每行一条，空格/逗号分隔）：
        药名                      例：阿司匹林
        药名 剂量mg               例：华法林 5
        药名 剂量g 每日次数        例：阿莫西林 0.5g 3
    剂量与次数自动识别为数值；克(g/克)自动换算为毫克(mg)。
    """
    items: List[PrescriptionItem] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        tokens = [t for t in re.split(r"[，,;\t ]+", line) if t]
        if not tokens:
            continue
        name = tokens[0]
        # 识别「数值+可选单位」形式，克(g/克)换算为毫克
        dose = None
        times = None
        nums: List[float] = []
        for t in tokens[1:]:
            m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(mg|g|毫克|克)?", t, re.IGNORECASE)
            if not m:
                continue
            val = float(m.group(1))
            unit = (m.group(2) or "").lower()
            if unit in ("g", "克"):
                val *= 1000.0  # 克 -> 毫克
            nums.append(val)
        dose = nums[0] if len(nums) >= 1 else None
        times = int(nums[1]) if len(nums) >= 2 else None
        drug_id = kb.match_drug(name)
        matched = kb.get_drug(drug_id)["name"] if drug_id else None
        items.append(
            PrescriptionItem(
                raw_name=name,
                drug_id=drug_id,
                matched_name=matched,
                dose_mg=dose,
                times_per_day=times,
            )
        )
    return items


def run_review(patient: Patient, items: List[PrescriptionItem], kb: KnowledgeBase) -> ReviewResult:
    """执行五维审查，返回汇总结果。"""
    result = ReviewResult()
    # 顺序即维度顺序：相互作用 -> 剂量 -> 禁忌过敏妊娠 -> 重复 -> 时机
    interaction.run(patient, items, kb, result)
    dosage.run(patient, items, kb, result)
    contraindication.run(patient, items, kb, result)
    duplication.run(patient, items, kb, result)
    timing.run(patient, items, kb, result)
    # 五维跑完之后再归并：总结表需要拿到全部发现才能合并同类项
    result.summary_notes = build_summary(patient, items, kb, result)
    return result


def review_text(patient: Patient, prescription_text: str, kb: KnowledgeBase) -> ReviewResult:
    """高层入口：文本处方直接审查。"""
    items = parse_prescription(prescription_text, kb)
    return run_review(patient, items, kb)
