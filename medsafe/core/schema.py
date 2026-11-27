# -*- coding: utf-8 -*-
"""输入校验与规范化模块。

对经 API 或脚本写入知识库的药品 / 相互作用记录做统一的形状与取值校验，
返回「规范化记录 + 错误列表 + 警告列表」三元组。

设计要点：

- 只依赖标准库，不引入 jsonschema 等第三方校验库。
- 放在 core/ 而非 web/：写入边界（store）必须再跑一遍，
  避免通过 GUI 或脚本绕过 HTTP 层写入非法数据。
- 严格类型校验而非「尽力转换」：布尔字段若接受字符串会让
  ``bool("false") is True`` 造成语义反转；列表字段若接受字符串会
  被逐字符迭代，把药名索引污染成单字 token。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, List, Optional, Tuple

# ---------------------------------------------------------------------- #
# 枚举定义
# ---------------------------------------------------------------------- #

# 相互作用「作用类型」：描述药理层面的作用方式，与 type（实体种类）正交
MECHANISM_CLASSES = {
    "synergy": "协同作用",
    "antagonism": "拮抗作用",
    "metabolism": "代谢影响",
    "absorption": "吸收影响",
    "excretion": "排泄影响",
    "toxicity_additive": "毒性叠加",
    "duplication": "重复用药",
}

SEVERITY_LEVELS = ("contra", "severe", "moderate", "mild", "info")
SEVERITY_LABELS = {
    "contra": "禁忌", "severe": "严重", "moderate": "中等", "mild": "轻度", "info": "提示",
}

INTERACTION_TYPES = ("drug-drug", "drug-food", "drug-disease")
_TYPE_ALIASES = {
    "drug_drug": "drug-drug", "drug-drug": "drug-drug",
    "drug_food": "drug-food", "drug-food": "drug-food",
    "drug_disease": "drug-disease", "drug-disease": "drug-disease",
}

PREGNANCY_CATEGORIES = ("A", "B", "C", "D", "X")

# 推荐取值（不做严格枚举：既有数据存在同义写法，严格枚举会误拒真实数据）
FOOD_RELATION_RECOMMENDED = (
    "any", "after_food", "before_food", "with_food", "empty", "bedtime",
    "fixed", "sublingual", "empty_stomach", "with_without_food",
)

DRUG_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ---------------------------------------------------------------------- #
# 字段规格
# ---------------------------------------------------------------------- #

# 字符串字段（长度上限）
_DRUG_STR_FIELDS = (
    "name", "english", "category", "class_detail", "indications", "common_dosage",
    "route", "pregnancy_category", "allergy_class", "food_relation", "adverse_reactions",
    "precautions", "contraindications", "pediatric", "notes", "source", "updated",
)
# 字符串数组字段
_DRUG_LIST_FIELDS = ("aliases", "brand_names", "contraindicated_conditions")
# 数值字段
_DRUG_NUM_FIELDS = ("max_single_mg", "max_daily_mg", "interval_hours")
# 布尔字段
_DRUG_BOOL_FIELDS = ("renal_adjust", "hepatic_adjust")

DRUG_REQUIRED = ("id", "name")
DRUG_ALL_FIELDS = ("id",) + _DRUG_STR_FIELDS + _DRUG_LIST_FIELDS + _DRUG_NUM_FIELDS + _DRUG_BOOL_FIELDS

INTERACTION_REQUIRED = ("type", "a", "b", "severity", "mechanism", "recommendation")
INTERACTION_ALL_FIELDS = (
    "type", "a", "b", "severity", "mechanism_class", "mechanism",
    "recommendation", "source", "updated",
)

# 由持久化层自行管理的字段，禁止由外部写入
_INTERNAL_FIELDS = ("collected_at", "updated_at", "content_hash", "subject_a", "subject_b")

_MAX_STR = 2000
_MAX_LIST_ITEMS = 50
_MAX_LIST_ITEM_LEN = 100
_MAX_NUMBER = 1_000_000


def _err(field: str, code: str, message: str) -> dict:
    return {"field": field, "code": code, "message": message}


# ---------------------------------------------------------------------- #
# 基础类型校验
# ---------------------------------------------------------------------- #

def coerce_bool(value: Any, field: str, errors: List[dict]) -> Optional[bool]:
    """严格布尔解析：仅接受 True / False / 0 / 1。

    不接受字符串形式，否则 ``bool("false")`` 会得到 True，
    把「不需要调整剂量」静默写成「需要调整剂量」。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    errors.append(_err(field, "type", "必须为布尔值（true / false 或 0 / 1）"))
    return None


def _check_str(value: Any, field: str, errors: List[dict]) -> Optional[str]:
    if not isinstance(value, str):
        errors.append(_err(field, "type", "必须为字符串"))
        return None
    if len(value) > _MAX_STR:
        errors.append(_err(field, "length", f"长度不得超过 {_MAX_STR} 字符"))
        return None
    return value


def _check_str_list(value: Any, field: str, errors: List[dict]) -> Optional[List[str]]:
    """字符串数组校验。

    必须拒绝字符串输入：``for alias in "阿司匹林"`` 会逐字符迭代，
    把药品名索引污染成单字 token。
    """
    if not isinstance(value, list):
        errors.append(_err(field, "type", "必须为字符串数组"))
        return None
    if len(value) > _MAX_LIST_ITEMS:
        errors.append(_err(field, "length", f"数组元素不得超过 {_MAX_LIST_ITEMS} 个"))
        return None
    out: List[str] = []
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append(_err(f"{field}[{i}]", "type", "数组元素必须为字符串"))
            return None
        if not item.strip():
            errors.append(_err(f"{field}[{i}]", "empty", "数组元素不得为空"))
            return None
        if len(item) > _MAX_LIST_ITEM_LEN:
            errors.append(_err(f"{field}[{i}]", "length",
                               f"数组元素不得超过 {_MAX_LIST_ITEM_LEN} 字符"))
            return None
        out.append(item.strip())
    return out


def _check_number(value: Any, field: str, errors: List[dict]) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(_err(field, "type", "必须为数字"))
        return None
    if value < 0:
        errors.append(_err(field, "range", "必须为不小于 0 的数字"))
        return None
    if value > _MAX_NUMBER:
        errors.append(_err(field, "range", f"数值不得超过 {_MAX_NUMBER}"))
        return None
    return value


def _check_date(value: Any, field: str, errors: List[dict]) -> Optional[str]:
    if not isinstance(value, str) or not DATE_PATTERN.match(value):
        errors.append(_err(field, "format", "必须为 YYYY-MM-DD 格式的日期"))
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        errors.append(_err(field, "format", "不是合法日期"))
        return None
    return value


def _reject_unknown(payload: dict, allowed: Tuple[str, ...], errors: List[dict]) -> None:
    """未知字段一律拒绝：人工维护的医疗知识库中，静默丢弃字段等于静默数据缺失。"""
    for key in payload:
        if key in allowed or key == "id":
            continue
        if key in _INTERNAL_FIELDS:
            errors.append(_err(key, "readonly", "该字段由持久化层管理，不可写入"))
        else:
            errors.append(_err(key, "unknown", f"未知字段（允许的字段：{'、'.join(sorted(allowed))}）"))


# ---------------------------------------------------------------------- #
# 药品规范化
# ---------------------------------------------------------------------- #

def normalize_drug(payload: Any, *, partial: bool = False) -> Tuple[dict, List[dict], List[str]]:
    """校验并规范化一条药品记录。

    Args:
        payload: 待写入的原始记录。
        partial: 为 True 时跳过必填字段校验（用于对既有记录做局部合并）。

    Returns:
        (规范化记录, 错误列表, 警告列表)。错误列表非空时不应写入。
    """
    errors: List[dict] = []
    warnings: List[str] = []
    if not isinstance(payload, dict):
        return {}, [_err("body", "type", "请求体必须为 JSON 对象")], []

    _reject_unknown(payload, DRUG_ALL_FIELDS, errors)

    record: dict = {}

    # id：主键，格式受限；缺失会让知识库加载直接失败
    if "id" in payload:
        did = payload["id"]
        if not isinstance(did, str) or not DRUG_ID_PATTERN.match(did.strip()):
            errors.append(_err("id", "format",
                               "必须为小写字母/数字/下划线/连字符组成，且以字母或数字开头"))
        else:
            record["id"] = did.strip()
    elif not partial:
        errors.append(_err("id", "required", "缺少必填字段 id"))

    # name：缺失会让知识库加载抛 KeyError
    if "name" in payload:
        name = _check_str(payload["name"], "name", errors)
        if name is not None:
            if not name.strip():
                errors.append(_err("name", "empty", "不得为空"))
            elif len(name) > 200:
                errors.append(_err("name", "length", "长度不得超过 200 字符"))
            else:
                record["name"] = name.strip()
    elif not partial:
        errors.append(_err("name", "required", "缺少必填字段 name"))

    for field in _DRUG_STR_FIELDS:
        if field in payload:
            val = payload[field]
            # 既有数据中可选字段可能为 null（如 allergy_class），按「未提供」处理
            if val is None:
                continue
            if field == "updated":
                val = _check_date(val, field, errors)
            else:
                val = _check_str(val, field, errors)
            if val is not None:
                record[field] = val
        elif field == "updated":
            continue  # 缺失时由 store 填当天日期

    for field in _DRUG_LIST_FIELDS:
        if field in payload and payload[field] is not None:
            val = _check_str_list(payload[field], field, errors)
            if val is not None:
                record[field] = val

    for field in _DRUG_NUM_FIELDS:
        if field in payload and payload[field] is not None:
            val = _check_number(payload[field], field, errors)
            if val is not None:
                record[field] = val

    for field in _DRUG_BOOL_FIELDS:
        if field in payload and payload[field] is not None:
            val = coerce_bool(payload[field], field, errors)
            if val is not None:
                record[field] = val

    if not errors:
        _drug_semantic_warnings(record, warnings)
    return record, errors, warnings


def _drug_semantic_warnings(record: dict, warnings: List[str]) -> None:
    """跨字段的一致性提示（不阻断写入）。"""
    ms, md = record.get("max_single_mg"), record.get("max_daily_mg")
    if ms and md and ms > md:
        warnings.append("max_single_mg 大于 max_daily_mg，请确认剂量数据是否正确")
    pc = record.get("pregnancy_category")
    if pc and pc not in PREGNANCY_CATEGORIES:
        warnings.append(f"pregnancy_category「{pc}」不在推荐取值 A/B/C/D/X 之内")
    fr = record.get("food_relation")
    if fr and fr not in FOOD_RELATION_RECOMMENDED:
        warnings.append(f"food_relation「{fr}」不在推荐取值之内，给药时机维度将按说明书服用处理")
    if not record.get("category"):
        warnings.append("缺少 category，重复用药维度的同类冗余检测将无法生效")
    if not record.get("source"):
        warnings.append("缺少 source，将按「curated」记录来源")


# ---------------------------------------------------------------------- #
# 相互作用规范化
# ---------------------------------------------------------------------- #

def normalize_interaction(payload: Any, kb=None, *,
                          partial: bool = False) -> Tuple[dict, List[dict], List[str]]:
    """校验并规范化一条相互作用记录。

    Args:
        payload: 待写入的原始记录。
        kb: 知识库对象，用于校验药名是否存在（为 None 时跳过存在性校验）。
        partial: 为 True 时跳过必填字段校验。

    Returns:
        (规范化记录, 错误列表, 警告列表)。
    """
    errors: List[dict] = []
    warnings: List[str] = []
    if not isinstance(payload, dict):
        return {}, [_err("body", "type", "请求体必须为 JSON 对象")], []

    _reject_unknown(payload, INTERACTION_ALL_FIELDS, errors)
    record: dict = {}

    # type：实体种类（药物-药物 / 食物 / 疾病），统一规范为连字符写法
    if "type" in payload:
        raw = payload["type"]
        if not isinstance(raw, str):
            errors.append(_err("type", "type", "必须为字符串"))
        else:
            norm = _TYPE_ALIASES.get(raw.strip().lower())
            if norm is None:
                errors.append(_err("type", "enum",
                                   f"必须为 {' / '.join(INTERACTION_TYPES)} 之一"))
            else:
                record["type"] = norm
    elif not partial:
        errors.append(_err("type", "required", "缺少必填字段 type"))

    itype = record.get("type", "drug-drug")

    # a / b：药物侧必须存在于知识库，避免写入悬空引用
    for field in ("a", "b"):
        if field not in payload:
            if not partial:
                errors.append(_err(field, "required", f"缺少必填字段 {field}"))
            continue
        val = payload[field]
        if not isinstance(val, str) or not val.strip():
            errors.append(_err(field, "type", "必须为非空字符串"))
            continue
        val = val.strip()
        if field == "a":
            if kb is not None and kb.get_drug(val) is None:
                errors.append(_err("a", "not_found", f"药品「{val}」不存在于知识库"))
            else:
                record["a"] = val
        else:
            if itype == "drug-drug":
                if kb is not None and kb.get_drug(val) is None:
                    errors.append(_err("b", "not_found", f"药品「{val}」不存在于知识库"))
                else:
                    record["b"] = val
            else:
                if len(val) > _MAX_LIST_ITEM_LEN:
                    errors.append(_err("b", "length",
                                       f"食物/疾病名称不得超过 {_MAX_LIST_ITEM_LEN} 字符"))
                else:
                    record["b"] = val

    if "severity" in payload:
        val = payload["severity"]
        if not isinstance(val, str) or val.strip().lower() not in SEVERITY_LEVELS:
            errors.append(_err("severity", "enum",
                               f"必须为 {' / '.join(SEVERITY_LEVELS)} 之一"))
        else:
            record["severity"] = val.strip().lower()
    elif not partial:
        errors.append(_err("severity", "required", "缺少必填字段 severity"))

    # mechanism_class：作用类型，可选；缺失表示未分类，不做自动推断
    if "mechanism_class" in payload:
        val = payload["mechanism_class"]
        if val is None or val == "":
            record["mechanism_class"] = None
        elif not isinstance(val, str) or val.strip().lower() not in MECHANISM_CLASSES:
            errors.append(_err("mechanism_class", "enum",
                               f"必须为 {' / '.join(MECHANISM_CLASSES)} 之一，或留空表示未分类"))
        else:
            record["mechanism_class"] = val.strip().lower()

    for field in ("mechanism", "recommendation", "source"):
        if field in payload:
            if payload[field] is None:
                continue  # 可选字段的 null 按「未提供」处理
            val = _check_str(payload[field], field, errors)
            if val is not None:
                record[field] = val
        elif field in INTERACTION_REQUIRED and not partial:
            errors.append(_err(field, "required", f"缺少必填字段 {field}"))

    if "updated" in payload and payload["updated"] is not None:
        val = _check_date(payload["updated"], "updated", errors)
        if val is not None:
            record["updated"] = val

    if not errors and not record.get("mechanism_class"):
        warnings.append("未填写 mechanism_class（作用类型），将标记为未分类")
    return record, errors, warnings


# ---------------------------------------------------------------------- #
# 查询参数校验
# ---------------------------------------------------------------------- #

def normalize_paging(limit: Any, offset: Any, *, max_limit: int = 200,
                     default_limit: int = 50) -> Tuple[int, int, List[dict]]:
    """校验分页参数，返回 (limit, offset, errors)。"""
    errors: List[dict] = []
    try:
        lim = default_limit if limit in (None, "") else int(limit)
    except (TypeError, ValueError):
        errors.append(_err("limit", "type", "必须为整数"))
        lim = default_limit
    try:
        off = 0 if offset in (None, "") else int(offset)
    except (TypeError, ValueError):
        errors.append(_err("offset", "type", "必须为整数"))
        off = 0
    if lim < 1:
        errors.append(_err("limit", "range", "必须不小于 1"))
    elif lim > max_limit:
        errors.append(_err("limit", "range", f"不得超过 {max_limit}"))
    if off < 0:
        errors.append(_err("offset", "range", "不得为负数"))
    return lim, off, errors


def mechanism_class_label(value: Optional[str]) -> str:
    """作用类型的中文标签；未分类返回「未分类」。"""
    if not value:
        return "未分类"
    return MECHANISM_CLASSES.get(value, "未分类")


def normalize_type(itype: Any) -> str:
    """把相互作用类型统一规范为连字符写法（drug-drug / drug-food / drug-disease）。"""
    raw = str(itype or "drug-drug").strip().lower()
    return _TYPE_ALIASES.get(raw, raw)


def interaction_id(itype: Any, a: Any, b: Any) -> str:
    """相互作用记录主键：``类型__药A__药B``。

    药物-药物为无向关系，按字母序排列两侧，保证同一药对不因书写顺序不同
    而产生两条记录。此函数是主键的唯一来源，持久化层、覆盖层墓碑与 API
    路径参数都复用它，避免多处实现漂移导致「删不掉」或「重复行」。
    """
    t = normalize_type(itype)
    sa = str(a or "x").strip()
    sb = str(b or "").strip()
    if t == "drug-drug":
        sa, sb = tuple(sorted((sa, sb)))
    return f"{t}__{sa}__{sb}"