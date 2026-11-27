"""维度一：药物相互作用检查（覆盖药物-药物 / 药物-食物 / 药物-疾病三类）。

对处方中已识别药品：
  - 药物-药物：两两组合查询本地规则库，按严重度输出；
  - 药物-食物：查询该药的食物相互作用，生成个体化饮食警示；
  - 药物-疾病：结合患者合并症，命中知识库中「药物-疾病」规则时输出。
严重度分级：禁忌 / 严重 / 中等 / 轻度。
"""

from __future__ import annotations

from ..models import Finding, Patient, Severity

# 知识库中 severity 字段使用英文，需映射到中文枚举
_SEV_MAP = {
    "contra": Severity.CONTRA,
    "severe": Severity.SEVERE,
    "moderate": Severity.MODERATE,
    "mild": Severity.MILD,
    "info": Severity.INFO,
}


def _sev(rule: dict) -> Severity:
    return _SEV_MAP.get(rule.get("severity", "mild"), Severity.MILD)


def _disease_matches(rule_disease: str, comorb_set) -> bool:
    """患者合并症与规则中的疾病标签双向子串匹配（提高召回）。"""
    d = rule_disease.strip().lower()
    if not d:
        return False
    for c in comorb_set:
        c = c.strip().lower()
        if not c:
            continue
        if d in c or c in d:
            return True
    return False


def run(patient: Patient, items: list, kb, result) -> None:
    identified = [(it, it.drug_id) for it in items if it.drug_id]
    n = len(identified)

    # 1) 药物-药物：两两组合
    for i in range(n):
        for j in range(i + 1, n):
            it_a, id_a = identified[i]
            it_b, id_b = identified[j]
            rule = kb.get_interaction(id_a, id_b)
            if not rule:
                continue
            sev = _sev(rule)
            name_a = it_a.matched_name or it_a.raw_name
            name_b = it_b.matched_name or it_b.raw_name
            result.add(
                Finding(
                    severity=sev,
                    category="药物相互作用",
                    title=f"{name_a} 与 {name_b} 存在{sev.value}相互作用",
                    detail=rule.get("mechanism", ""),
                    recommendation=rule.get("recommendation", ""),
                    drugs=[name_a, name_b],
                )
            )

    # 2) 药物-食物：逐药查询
    for it, _id in identified:
        name = it.matched_name or it.raw_name
        for rule in kb.get_drug_food_interactions(_id):
            food = rule.get("b", "食物")
            result.add(
                Finding(
                    severity=_sev(rule),
                    category="药物-食物相互作用",
                    title=f"{name} 与「{food}」{_sev(rule).value}相互作用",
                    detail=rule.get("mechanism", ""),
                    recommendation=rule.get("recommendation", ""),
                    drugs=[name],
                )
            )

    # 3) 药物-疾病：结合患者合并症
    comorb_set = patient.comorbidity_set()
    if comorb_set:
        for it, _id in identified:
            name = it.matched_name or it.raw_name
            for rule in kb.get_drug_disease_interactions(_id):
                disease = rule.get("b", "相关疾患")
                if _disease_matches(disease, comorb_set):
                    result.add(
                        Finding(
                            severity=_sev(rule),
                            category="药物-疾病相互作用",
                            title=f"{name} 用于「{disease}」患者存在{_sev(rule).value}相互作用",
                            detail=rule.get("mechanism", ""),
                            recommendation=rule.get("recommendation", ""),
                            drugs=[name],
                        )
                    )
