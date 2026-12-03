"""患者用药总结表：把重复的注意事项合并成一张给患者看的表。

背景
----
五维审查是按「药品 × 维度」逐条输出的，同一种注意事项会被重复表达。
例如甲硝唑和头孢克肟都要求「禁酒」，甲硝唑的说明书和相互作用维度也会各提一次。
直接发给患者会出现大量重复条目，反而看不清重点。

本模块的作用就是「合并同类项」：

1. **规则表驱动**：一类注意事项对应一个 ``tag``，命中关键词即归入同一类；
2. **双来源采集**：
   - 药品级：说明书/注意事项/禁忌/不良反应里的条文（不依赖患者参数，
     凡处方里有这个药就该提示）；
   - 审查级：五维引擎产生的 ``Finding``（患者个体化命中的风险）；
3. **归并策略**：同 ``tag`` 只留一条 —— 药品取并集、严重度取最高、
   来源维度取并集、``count`` 记录合并了几条原始提示；
4. **兜底**：没有任何规则命中的 ``Finding``，把药名与标点去掉后
   做文本归一化，同文即合并，保证不会漏掉个性化建议。

对外只暴露 :func:`build_summary`，由 :func:`core.engine.run_review` 调用。
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional

from .models import Patient, Severity, SummaryNote

# ---------------------------------------------------------------------------
# 规则表：顺序即优先级，一条文本只归入第一个命中的规则
# ---------------------------------------------------------------------------

_GROUPS = ("风险", "监测", "饮食", "生活", "用法", "需确认")

_RULES = [
    {
        "key": "alcohol",
        "group": "饮食",
        "text": "服药期间及停药后 3 日内请勿饮酒（含啤酒、米酒、料酒及含酒精饮料）",
        "severity": Severity.SEVERE,
        "keywords": ("禁酒", "忌酒", "双硫仑", "酒精", "饮酒", "乙醇", "酗酒"),
    },
    {
        "key": "allergy",
        "group": "风险",
        "text": "出现皮疹、瘙痒、面唇肿胀或呼吸困难等过敏表现，立即停药并就医",
        "severity": Severity.CONTRA,
        "keywords": ("过敏", "皮疹", "荨麻疹", "过敏性"),
    },
    {
        "key": "pregnancy",
        "group": "风险",
        "text": "妊娠/哺乳期用药风险已提示，请务必先咨询产科医师或药师",
        "severity": Severity.SEVERE,
        "keywords": ("妊娠", "孕妇", "哺乳", "致畸", "胎儿"),
    },
    {
        "key": "bleeding",
        "group": "监测",
        "text": "注意出血倾向（牙龈出血、皮下瘀斑、黑便或血尿），出现异常及时就医",
        "severity": Severity.SEVERE,
        "keywords": ("出血", "凝血", "inr", "抗凝"),
    },
    {
        "key": "driving",
        "group": "生活",
        "text": "服药期间避免驾驶、操作机械或高空作业（可能出现嗜睡、头晕、反应变慢）",
        "severity": Severity.MODERATE,
        "keywords": ("嗜睡", "镇静", "头晕", "驾驶", "注意力", "中枢抑制", "肌无力"),
    },
    {
        "key": "renal",
        "group": "监测",
        "text": "按肾功能调整剂量，适量多饮水，并定期复查肾功能",
        "severity": Severity.MODERATE,
        "keywords": ("肾功能", "肾排泄", "egfr", "肌酐", "肾衰"),
    },
    {
        "key": "hepatic",
        "group": "监测",
        "text": "用药期间监测肝功能，出现乏力、黄疸或食欲明显下降及时就医",
        "severity": Severity.MODERATE,
        "keywords": ("肝功能", "肝毒性", "转氨酶", "肝病", "肝损害"),
    },
    {
        "key": "grapefruit",
        "group": "饮食",
        "text": "避免同服西柚（葡萄柚）汁，以免血药浓度升高",
        "severity": Severity.MODERATE,
        "keywords": ("西柚", "葡萄柚"),
    },
    {
        "key": "dose",
        "group": "用法",
        "text": "严格按剂量上限服用，不要自行加量，也不要叠加含同类成分的复方药",
        "severity": Severity.MODERATE,
        "keywords": ("超量", "上限", "减量", "勿超", "过量"),
    },
    {
        "key": "dup",
        "group": "风险",
        "text": "存在重复或同类用药，请核对是否都需要同时使用，避免叠加",
        "severity": Severity.MODERATE,
        "keywords": ("重复", "同属", "同类"),
    },
    {
        "key": "comorbidity",
        "group": "风险",
        "text": "部分药品与您的合并症存在冲突，请先与医师确认是否继续使用或更换品种",
        "severity": Severity.SEVERE,
        "keywords": ("合并症", "停药或换用", "严密监测下使用"),
    },
    {
        "key": "gi",
        "group": "监测",
        "text": "注意胃肠道反应（恶心、上腹不适、黑便），可随餐服用以减轻刺激",
        "severity": Severity.MILD,
        "keywords": ("胃肠", "胃黏膜", "溃疡", "恶心", "胃刺激"),
    },
    {
        "key": "sun",
        "group": "生活",
        "text": "服药期间避免长时间日晒，外出做好防晒",
        "severity": Severity.MILD,
        "keywords": ("光敏", "光毒性", "日晒"),
    },
    {
        "key": "dairy",
        "group": "饮食",
        "text": "与牛奶、钙剂、铁剂错开至少 2 小时服用，以免影响吸收",
        "severity": Severity.MILD,
        "keywords": ("牛奶", "乳制品", "含钙", "铁剂"),
    },
    {
        "key": "empty",
        "group": "用法",
        "text": "需空腹服用：餐前 1 小时或餐后 2 小时之后",
        "severity": Severity.INFO,
        "keywords": ("空腹",),
    },
    {
        "key": "with_food",
        "group": "用法",
        "text": "需随餐或餐后服用，以减少胃肠刺激、利于吸收",
        "severity": Severity.INFO,
        "keywords": ("随餐", "餐后"),
    },
    {
        "key": "bedtime",
        "group": "用法",
        "text": "睡前服用",
        "severity": Severity.INFO,
        "keywords": ("睡前",),
    },
]

_RULE_BY_KEY = {r["key"]: r for r in _RULES}

# food_relation 取值 -> 总结表归并键
_FOOD_TO_KEY = {
    "empty": "empty",
    "empty_stomach": "empty",
    "after_food": "with_food",
    "with_food": "with_food",
    "before_food": "with_food",
    "bedtime": "bedtime",
}

# 药品记录里参与扫描的字段
_DRUG_FIELDS = (
    ("contraindications", "说明书·禁忌"),
    ("precautions", "说明书·注意"),
    ("notes", "说明书·备注"),
    ("adverse_reactions", "说明书·不良反应"),
)

# 给药时机在明细里的可读原文
_FOOD_SNIPPET = {
    "empty": "说明书给药关系：需空腹（餐前 1 小时或餐后 2 小时）",
    "with_food": "说明书给药关系：需随餐/餐后服用",
    "bedtime": "说明书给药关系：睡前服用",
}

_CLAUSE_SPLIT = re.compile(r"[；;。\n]")
_STRIP_CHARS = re.compile(r"[\s，,。；;、：:（）()「」【】“”\"'·\-—…]+")


def _clauses(text: str) -> Iterable[str]:
    for piece in _CLAUSE_SPLIT.split(str(text or "")):
        piece = piece.strip()
        if piece:
            yield piece


def _match_rule(text: str) -> Optional[dict]:
    """返回第一条命中的规则；无命中返回 None。"""
    low = text.lower()
    for rule in _RULES:
        if any(kw in low for kw in rule["keywords"]):
            return rule
    return None


def _normalize(text: str, drug_names: List[str]) -> str:
    """兜底归并键：去掉药名与标点，保留语义主干。"""
    out = str(text or "")
    for name in drug_names:
        if name:
            out = out.replace(name, "")
    return _STRIP_CHARS.sub("", out)


class _Accumulator:
    """按 key 归并同类项。"""

    def __init__(self, skip_keys=()) -> None:
        self.notes: Dict[str, SummaryNote] = {}
        # 当前患者不适用的人群相关提示（如非妊娠患者不需要妊娠警示）
        self.skip = set(skip_keys)

    def add(self, key: str, group: str, text: str, severity: Severity,
            drugs: Iterable[str], source: str, snippet: str = "") -> None:
        """并入一条原始提示；``snippet`` 用于在界面上展开查看明细。"""
        if key in self.skip:
            return
        drug_list = [d for d in drugs if d]
        part = {
            "drugs": drug_list,
            "source": source or "",
            "text": (snippet or "").strip(),
        }
        note = self.notes.get(key)
        if note is None:
            note = SummaryNote(
                key=key,
                group=group,
                text=text,
                severity=severity,
                drugs=list(drug_list),
                sources=[source] if source else [],
            )
            self.notes[key] = note
        else:
            # 已存在：药品并集、严重度取高、来源并集
            for d in drug_list:
                if d not in note.drugs:
                    note.drugs.append(d)
            if Severity.rank(severity) > Severity.rank(note.severity):
                note.severity = severity
            if source and source not in note.sources:
                note.sources.append(source)

        # 明细去重后才计数，避免同一句条文被扫两遍时虚增
        if part not in note.items:
            note.items.append(part)

    def ordered(self) -> List[SummaryNote]:
        def sort_key(n: SummaryNote):
            group_rank = _GROUPS.index(n.group) if n.group in _GROUPS else len(_GROUPS)
            return (-Severity.rank(n.severity), group_rank, -len(n.drugs), -n.count, n.key)

        out = sorted(self.notes.values(), key=sort_key)
        for n in out:
            n.count = len(n.items) or 1
        return out


def _scan_drug(drug: dict, name: str, acc: _Accumulator) -> None:
    """扫描单个药品的说明书级提示与给药时机。"""
    for field, source in _DRUG_FIELDS:
        for clause in _clauses(drug.get(field) or ""):
            rule = _match_rule(clause)
            if rule:
                acc.add(rule["key"], rule["group"], rule["text"], rule["severity"],
                        [name], source, snippet=clause)

    food_key = _FOOD_TO_KEY.get(str(drug.get("food_relation") or "").lower())
    if food_key:
        rule = _RULE_BY_KEY[food_key]
        acc.add(rule["key"], rule["group"], rule["text"], rule["severity"],
                [name], "给药时机", snippet=_FOOD_SNIPPET.get(food_key, rule["text"]))


def _scan_findings(patient: Patient, result, acc: _Accumulator) -> None:
    """把五维审查发现并入总结表。"""
    for f in getattr(result, "findings", []) or []:
        # 药名未识别属系统提示，不是给患者的注意事项
        if "未在知识库识别" in (f.title or ""):
            continue
        blob = f"{f.title} {f.detail} {f.recommendation}"
        snippet = f"{f.title}"
        if f.detail:
            snippet += f" —— {f.detail}"
        rule = _match_rule(blob)
        if rule:
            acc.add(rule["key"], rule["group"], rule["text"], rule["severity"],
                    f.drugs, f.category, snippet=snippet)
            continue

        # 兜底：按「建议」文本归一化后合并，避免同类建议重复出现
        base = (f.recommendation or f.title or "").strip()
        if not base:
            continue
        key = "text:" + _normalize(base, f.drugs or [])[:60]
        # 未被规则覆盖的多是临床处置意见，改写成患者能执行的问句
        text = base if base.startswith("请") else f"请与医师或药师确认：{base}"
        acc.add(key, "需确认", text, f.severity, f.drugs, f.category, snippet=snippet)


def build_summary(patient: Patient, items: List, kb, result) -> List[SummaryNote]:
    """生成患者用药总结表（已合并同类项）。

    Args:
        patient: 患者个体化参数（当前仅用于将来按人群过滤，保留形参）。
        items: 处方项列表。
        kb: 知识库，用于取药品说明。
        result: 五维审查结果，从中提取个体化发现。

    Returns:
        按「严重度降序 → 分组 → 涉及药品数」排好序的注意事项列表。
    """
    acc = _Accumulator()

    skip = set()
    # 非妊娠/哺乳患者不需要妊娠相关警示（药品说明书里几乎每种药都有这一段）
    preg = getattr(patient, "pregnancy", None)
    if getattr(preg, "value", preg) in (None, "无"):
        skip.add("pregnancy")
    acc.skip = skip

    if kb is not None:
        for it in items or []:
            if not getattr(it, "drug_id", None):
                continue
            drug = kb.get_drug(it.drug_id)
            if not drug:
                continue
            _scan_drug(drug, it.matched_name or it.raw_name, acc)

    _scan_findings(patient, result, acc)
    return acc.ordered()


def summary_to_dicts(notes: List[SummaryNote]) -> List[dict]:
    return [n.to_dict() for n in notes or []]
