"""维度四：重复用药检查。

检测处方中是否出现同一药品重复录入，或同一治疗类别
（如多种 NSAID、多种他汀）的冗余联用。
"""

from __future__ import annotations

from ..models import Finding, Patient, Severity


def run(patient: Patient, items: list, kb, result) -> None:
    seen_ids = {}
    seen_classes = {}
    for it in items:
        if not it.drug_id:
            continue
        drug = kb.get_drug(it.drug_id)
        if not drug:
            continue
        name = it.matched_name or it.raw_name
        # 完全相同药品重复
        if it.drug_id in seen_ids:
            first = seen_ids[it.drug_id]
            result.add(
                Finding(
                    severity=Severity.MODERATE,
                    category="重复用药",
                    title=f"{name} 在处方中重复出现",
                    detail=f"已见于「{first}」与本条「{it.raw_name}」，可能是重复录入或重复给药。",
                    recommendation="核实是否为不同剂型/不同给药途径；如属重复请删去其一。",
                    drugs=[name],
                )
            )
        else:
            seen_ids[it.drug_id] = it.raw_name

        # 同类别冗余（以 category 字段的前半段归一）
        cls = (drug.get("category") or "").split("/")[0].strip()
        if not cls:
            continue
        if cls in seen_classes:
            prev_name = seen_classes[cls]
            result.add(
                Finding(
                    severity=Severity.MODERATE,
                    category="重复用药",
                    title=f"{name} 与 {prev_name} 同属「{cls}」",
                    detail="同一治疗类别药品叠加，可能增加同类不良反应而疗效不增。",
                    recommendation="评估是否需同类联用；多数情形择一即可，或遵医嘱调整。",
                    drugs=[name, prev_name],
                )
            )
        else:
            seen_classes[cls] = name
