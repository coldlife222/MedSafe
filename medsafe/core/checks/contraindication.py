"""维度三：禁忌·过敏·妊娠·肝肾功能·合并症检查。

结合患者个体化参数，对每条药品逐项判断：
  - 过敏史（过敏类别或具体药名匹配）
  - 妊娠分级（X/D 对妊娠患者为禁忌/严重）
  - 肝/肾功能调整（不全者需减量或禁用）
  - 合并症禁忌标签（如活动性溃疡、哮喘等）
"""

from __future__ import annotations

from ..models import (
    Finding,
    Patient,
    Severity,
    PregnancyStatus,
    RenalFunction,
    HepaticFunction,
)


def _pregnancy_blocked(category: str) -> bool:
    return category in ("X", "D")


def _comorbidity_match(conditions, comorb_set) -> list:
    """合并症禁忌双向子串匹配：规则条件与患者合并症互为子串即可命中。

    返回命中的规则条件列表。双向（c in x 或 x in c）提高召回，避免
    「溃疡」命中不了「活动性溃疡」这类漏检（见缺陷 D2）。
    """
    out = []
    for c in conditions or []:
        c = str(c).strip().lower()
        if c and (c in comorb_set or any(c in x or x in c for x in comorb_set)):
            out.append(c)
    return out


def run(patient: Patient, items: list, kb, result) -> None:
    allergy_set = patient.allergy_set()
    comorb_set = patient.comorbidity_set()

    for it in items:
        if not it.drug_id:
            # 无法识别的药也给出提示，避免漏检
            result.add(
                Finding(
                    severity=Severity.INFO,
                    category="禁忌·过敏·妊娠",
                    title=f"药品「{it.raw_name}」未在知识库识别",
                    detail="未能在本地知识库匹配到标准药品，无法完成个体化审查。",
                    recommendation="请核对药名拼写或选择知识库内药品；未识别药品不参与其余维度审查。",
                    drugs=[it.raw_name],
                )
            )
            continue

        drug = kb.get_drug(it.drug_id)
        if not drug:
            continue
        name = it.matched_name or it.raw_name

        # 1) 过敏
        allergy_class = drug.get("allergy_class")
        if allergy_class and allergy_class.strip().lower() in allergy_set:
            result.add(
                Finding(
                    severity=Severity.CONTRA,
                    category="禁忌·过敏·妊娠",
                    title=f"{name} 与过敏史冲突（{allergy_class}）",
                    detail=f"患者已知对「{allergy_class}」过敏，使用该药可能诱发过敏反应。",
                    recommendation="立即停用并更换非同类药物；必要时抗过敏处理。",
                    drugs=[name],
                )
            )
        elif allergy_class and name.strip().lower() in allergy_set:
            result.add(
                Finding(
                    severity=Severity.CONTRA,
                    category="禁忌·过敏·妊娠",
                    title=f"{name} 为患者列明过敏药品",
                    detail="患者在过敏史中直接列出该药。",
                    recommendation="禁止使用该药。",
                    drugs=[name],
                )
            )

        # 2) 妊娠
        preg = drug.get("pregnancy_category", "B")
        if patient.pregnancy == PregnancyStatus.PREGNANT:
            if preg == "X":
                result.add(
                    Finding(
                        severity=Severity.CONTRA,
                        category="禁忌·过敏·妊娠",
                        title=f"{name} 妊娠禁用（分级 X）",
                        detail="该药在妊娠期间可致胎儿严重损害，属绝对禁忌。",
                        recommendation="立即停药，更换妊娠安全品种并咨询产科。",
                        drugs=[name],
                    )
                )
            elif preg == "D":
                result.add(
                    Finding(
                        severity=Severity.SEVERE,
                        category="禁忌·过敏·妊娠",
                        title=f"{name} 妊娠风险（分级 D）",
                        detail="有明确证据显示对人类胎儿有风险，仅当获益大于风险时使用。",
                        recommendation="权衡利弊，尽可能换用更安全的 B 类药品。",
                        drugs=[name],
                    )
                )
        elif patient.pregnancy == PregnancyStatus.LACTATING and preg in ("X", "D"):
            result.add(
                Finding(
                    severity=Severity.MODERATE,
                    category="禁忌·过敏·妊娠",
                    title=f"{name} 哺乳期慎用（分级 {preg}）",
                    detail="该药可能经乳汁分泌影响婴儿。",
                    recommendation="用药期间暂停哺乳或换用更安全品种。",
                    drugs=[name],
                )
            )

        # 3) 肾功能调整
        if drug.get("renal_adjust") and patient.renal in (
            RenalFunction.MODERATE,
            RenalFunction.SEVERE,
        ):
            sev = Severity.SEVERE if patient.renal == RenalFunction.SEVERE else Severity.MODERATE
            result.add(
                Finding(
                    severity=sev,
                    category="禁忌·过敏·妊娠",
                    title=f"{name} 需按肾功能调整剂量",
                    detail=f"患者肾功能{patient.renal.value}，该药主要经肾排泄，易蓄积。",
                    recommendation="根据 eGFR/肌酐清除率减量或延长给药间隔，监测血药浓度。",
                    drugs=[name],
                )
            )

        # 4) 肝功能调整
        if drug.get("hepatic_adjust") and patient.hepatic in (
            HepaticFunction.MODERATE,
            HepaticFunction.SEVERE,
        ):
            sev = Severity.SEVERE if patient.hepatic == HepaticFunction.SEVERE else Severity.MODERATE
            result.add(
                Finding(
                    severity=sev,
                    category="禁忌·过敏·妊娠",
                    title=f"{name} 需按肝功能调整剂量",
                    detail=f"患者肝功能{patient.hepatic.value}，该药经肝代谢/有肝毒性。",
                    recommendation="减量并监测肝功能，重度不全时考虑换用。",
                    drugs=[name],
                )
            )

        # 5) 合并症禁忌（双向子串匹配，与患者合并症表述同义/包含均可命中）
        hit = _comorbidity_match(drug.get("contraindicated_conditions", []), comorb_set)
        if hit:
            # 硝酸甘油与西地那非的相互禁忌以相互作用维度表达，这里合并症的"使用硝酸酯类药物"也兜底
            result.add(
                Finding(
                    severity=Severity.SEVERE,
                    category="禁忌·过敏·妊娠",
                    title=f"{name} 与合并症冲突：{', '.join(hit)}",
                    detail="患者合并症中包含该药的禁忌情况。",
                    recommendation="评估是否停药或换用；若为急症请在严密监测下使用。",
                    drugs=[name],
                )
            )
