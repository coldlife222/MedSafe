# -*- coding: utf-8 -*-
"""输入校验模块：在审查前对用户输入做基础合法性检查。

本模块不依赖审查引擎，可独立用于 CLI 与界面层，
提前拦截明显错误（年龄/体重越界、处方格式错误），提升健壮性。
"""
from __future__ import annotations

import re
from typing import List


def validate_age(age: object) -> List[str]:
    """校验年龄，返回错误信息列表（空列表表示通过）。"""
    errors: List[str] = []
    try:
        a = float(age)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ["年龄必须为数字"]
    if a < 0 or a > 120:
        errors.append("年龄应在 0-120 岁之间")
    return errors


def validate_weight(weight: object) -> List[str]:
    """校验体重（单位 kg），返回错误信息列表。"""
    errors: List[str] = []
    try:
        w = float(weight)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ["体重必须为数字"]
    if w < 0.5 or w > 300:
        errors.append("体重应在 0.5-300 kg 之间")
    return errors


def validate_prescription_line(line: str) -> List[str]:
    """校验单行处方文本：格式应为「药名 [剂量] [每日次数]」。

    返回该行的错误信息列表；空列表表示通过。
    """
    errors: List[str] = []
    text = (line or "").strip()
    if not text:
        return ["处方行为空"]
    tokens = text.split()
    if len(tokens) > 3:
        errors.append(f"处方行字段过多（最多 药名 剂量 次数）：{text}")
    # 剂量/次数若提供，必须为正数
    for tok in tokens[1:]:
        if not re.fullmatch(r"\d+(\.\d+)?", tok):
            errors.append(f"剂量/次数应为数字：{tok}")
    return errors


def validate_patient(payload: dict) -> List[str]:
    """汇总校验患者参数，返回全部错误信息（空列表表示通过）。"""
    errors: List[str] = []
    errors.extend(validate_age(payload.get("age")))
    errors.extend(validate_weight(payload.get("weight")))
    return errors
