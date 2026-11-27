"""维度二：剂量超限检查。

将处方中每条用药的单次剂量、日剂量与知识库中成人上限比较，
超出即产生严重/中等警示。同时提示儿童的儿科用药注意。
"""

from __future__ import annotations

from ..models import Finding, Patient, Severity


def run(patient: Patient, items: list, kb, result) -> None:
    for it in items:
        if not it.drug_id:
            continue
        drug = kb.get_drug(it.drug_id)
        if not drug:
            continue
        name = it.matched_name or it.raw_name
        max_single = drug.get("max_single_mg")
        max_daily = drug.get("max_daily_mg")

        # 单次剂量超限
        if it.dose_mg is not None and max_single:
            if it.dose_mg > max_single:
                ratio = it.dose_mg / max_single
                result.add(
                    Finding(
                        severity=Severity.SEVERE,
                        category="剂量超限",
                        title=f"{name} 单次剂量 {it.dose_mg}mg 超过成人上限 {max_single}mg",
                        detail=f"单次给药为上限的约 {ratio:.1f} 倍，毒性与不良反应风险显著升高。",
                        recommendation="核对医嘱与药品规格，必要时拆分剂量或换用规格；如为缓释/特殊剂型请确认用法。",
                        drugs=[name],
                    )
                )

        # 日剂量超限
        daily = it.daily_mg()
        if daily is not None and max_daily:
            if daily > max_daily:
                ratio = daily / max_daily
                result.add(
                    Finding(
                        severity=Severity.SEVERE,
                        category="剂量超限",
                        title=f"{name} 日剂量 {daily:.0f}mg 超过成人日上限 {max_daily}mg",
                        detail=f"日给药为上限的约 {ratio:.1f} 倍，蓄积中毒风险高。",
                        recommendation="立即复核给药频次与单次剂量，控制在日上限内；长期超量需监测器官功能。",
                        drugs=[name],
                    )
                )
            elif max_daily and daily > max_daily * 0.8:
                result.add(
                    Finding(
                        severity=Severity.MILD,
                        category="剂量超限",
                        title=f"{name} 日剂量接近成人上限",
                        detail=f"当前日剂量 {daily:.0f}mg，已达日上限 {max_daily}mg 的 80% 以上。",
                        recommendation="处于高剂量区间，注意随访疗效与不良反应。",
                        drugs=[name],
                    )
                )

        # 儿科注意
        ped = drug.get("pediatric")
        if patient.is_minor() and ped == "contra":
            result.add(
                Finding(
                    severity=Severity.SEVERE,
                    category="剂量超限",
                    title=f"{name} 禁用于儿童",
                    detail="该药说明书中儿童用药安全性不明或为禁忌。",
                    recommendation="改为儿童适用品种，并严格按体重计算剂量。",
                    drugs=[name],
                )
            )
        elif patient.is_minor() and ped == "caution":
            result.add(
                Finding(
                    severity=Severity.MILD,
                    category="剂量超限",
                    title=f"{name} 用于儿童需谨慎",
                    detail="儿童用药应依据体重/体表面积个体化调整。",
                    recommendation="按儿科剂量计算并加强监测。",
                    drugs=[name],
                )
            )
