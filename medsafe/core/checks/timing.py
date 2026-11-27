"""维度五：给药时机冲突与用药时间安排。

依据各药的食物关系与推荐给药间隔，生成个体化的
用药时间建议，并提示「需空腹」与「需随餐」药品的潜在冲突。
"""

from __future__ import annotations

from ..models import Finding, Patient, Severity

_FOOD_LABEL = {
    "empty": "空腹服用（餐前1小时或餐后2小时）",
    "empty_stomach": "空腹服用（餐前1小时或餐后2小时）",
    "after_food": "餐后服用",
    "with_food": "随餐服用",
    "before_food": "餐前服用",
    "any": "任意时间服用",
    "bedtime": "睡前服用",
    "sublingual": "舌下含服（急救时即时使用）",
    "fixed": "每日固定时间服用",
    "with_without_food": "可与食物同服或不与食物同服",
}

# 需要胃肠道"空"状态的标签
_EMPTY_LIKE = {"empty", "empty_stomach"}
# 需要"有食物"的标签
_FOOD_LIKE = {"after_food", "with_food", "before_food"}


def run(patient: Patient, items: list, kb, result) -> None:
    empty_drugs, food_drugs = [], []
    for it in items:
        if not it.drug_id:
            continue
        drug = kb.get_drug(it.drug_id)
        if not drug:
            continue
        name = it.matched_name or it.raw_name
        fr = drug.get("food_relation", "any")
        label = _FOOD_LABEL.get(fr, "按说明书服用")
        interval = drug.get("interval_hours")
        hint = f"{name}：{label}"
        if interval:
            hint += f"；建议每 {interval} 小时给药一次"
        result.schedule_hints.append(hint)

        if fr in _EMPTY_LIKE:
            empty_drugs.append(name)
        elif fr in _FOOD_LIKE:
            food_drugs.append(name)

    # 冲突提示：同一患者同时有需空腹与需随餐的药品
    if empty_drugs and food_drugs:
        result.add(
            Finding(
                severity=Severity.MILD,
                category="给药时机",
                title="存在空腹与随餐服药的时机冲突",
                detail=(
                    f"需空腹：{', '.join(empty_drugs)}；需随餐/餐后：{', '.join(food_drugs)}。"
                    "若同次服用会互相干扰吸收。"
                ),
                recommendation="将需空腹的药安排在餐前1小时或餐后2小时，需随餐的药安排在正常进餐时，错开至少1小时。",
                drugs=empty_drugs + food_drugs,
            )
        )

    if not result.schedule_hints:
        result.schedule_hints.append("暂无可生成的时间安排建议（处方未识别到药品）。")
