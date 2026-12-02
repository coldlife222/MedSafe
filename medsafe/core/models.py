"""数据模型：患者、处方项、审查发现与审查结果。

所有模型均为纯数据结构，便于在 GUI、引擎与报告模块之间传递。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class Severity(str, Enum):
    """警示严重度分级。"""

    CONTRA = "禁忌"
    SEVERE = "严重"
    MODERATE = "中等"
    MILD = "轻度"
    INFO = "提示"

    @classmethod
    def rank(cls, value: "Severity") -> int:
        order = {
            cls.CONTRA: 4,
            cls.SEVERE: 3,
            cls.MODERATE: 2,
            cls.MILD: 1,
            cls.INFO: 0,
        }
        return order.get(value, 0)


class RenalFunction(str, Enum):
    NORMAL = "正常"
    MILD = "轻度不全"
    MODERATE = "中度不全"
    SEVERE = "重度不全"


class HepaticFunction(str, Enum):
    NORMAL = "正常"
    MILD = "轻度不全"
    MODERATE = "中度不全"
    SEVERE = "重度不全"


class PregnancyStatus(str, Enum):
    NONE = "无"
    PREGNANT = "妊娠"
    LACTATING = "哺乳"


@dataclass
class Patient:
    """患者个体化参数，用于把通用药品规则映射到具体个体。"""

    name: str = "匿名"
    age: Optional[int] = None
    weight_kg: Optional[float] = None
    sex: str = "未知"  # 男 / 女 / 未知
    pregnancy: PregnancyStatus = PregnancyStatus.NONE
    renal: RenalFunction = RenalFunction.NORMAL
    hepatic: HepaticFunction = HepaticFunction.NORMAL
    allergies: List[str] = field(default_factory=list)  # 过敏类别或药名
    comorbidities: List[str] = field(default_factory=list)  # 合并症/禁忌标签

    def is_minor(self) -> bool:
        return self.age is not None and self.age < 18

    def is_elderly(self) -> bool:
        return self.age is not None and self.age >= 65

    def allergy_set(self) -> set:
        return {str(a).strip().lower() for a in self.allergies if a}

    def comorbidity_set(self) -> set:
        return {str(c).strip().lower() for c in self.comorbidities if c}


@dataclass
class PrescriptionItem:
    """处方中的单条用药记录。"""

    raw_name: str  # 用户输入的原始药名
    drug_id: Optional[str] = None  # 匹配到的知识库药品 id
    matched_name: Optional[str] = None  # 匹配到的标准药名
    dose_mg: Optional[float] = None  # 单次剂量(mg)
    times_per_day: Optional[int] = None  # 每日次数
    route: str = "口服"
    duration_days: Optional[int] = None

    def daily_mg(self) -> Optional[float]:
        if self.dose_mg is not None and self.times_per_day:
            return self.dose_mg * self.times_per_day
        return None

    def match_key(self) -> str:
        return self.drug_id or self.raw_name.strip().lower()


@dataclass
class Finding:
    """一条审查发现（警示）。"""

    severity: Severity
    category: str  # 维度：相互作用 / 剂量 / 禁忌·过敏·妊娠 / 重复用药 / 给药时机
    title: str
    detail: str
    recommendation: str
    drugs: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "severity": self.severity.value,
            "category": self.category,
            "title": self.title,
            "detail": self.detail,
            "recommendation": self.recommendation,
            "drugs": self.drugs,
        }


@dataclass
class SummaryNote:
    """患者用药总结表中的一条注意事项（已合并同类项）。

    同一种注意事项（如「禁酒」）在多个药品、多个审查维度里重复出现时，
    只保留一条，通过 ``drugs`` 汇总涉及药品、``sources`` 汇总来源维度，
    ``count`` 记录被合并掉的原始条目数。
    """

    key: str  # 归并键：规则键（alcohol/driving…）或兜底文本归一化键
    group: str  # 分组：用法 / 饮食 / 生活 / 监测 / 风险
    text: str  # 给患者看的整句话
    severity: Severity = Severity.INFO
    drugs: List[str] = field(default_factory=list)
    sources: List[str] = field(default_factory=list)
    count: int = 1
    # 合并来源明细：每项 {"drugs": [药名...], "source": 来源维度, "text": 原始条文}
    items: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "group": self.group,
            "text": self.text,
            "severity": self.severity.value,
            "drugs": self.drugs,
            "sources": self.sources,
            "count": self.count,
            "items": self.items,
        }


@dataclass
class ReviewResult:
    """一次完整审查的结果集合。"""

    findings: List[Finding] = field(default_factory=list)
    schedule_hints: List[str] = field(default_factory=list)
    # 合并同类项后的患者用药总结表（见 core.summary）
    summary_notes: List[SummaryNote] = field(default_factory=list)

    def add(self, f: Finding) -> None:
        self.findings.append(f)

    def top_severity(self) -> Severity:
        if not self.findings:
            return Severity.INFO
        return max(self.findings, key=lambda f: Severity.rank(f.severity)).severity

    def by_category(self) -> dict:
        out: dict = {}
        for f in self.findings:
            out.setdefault(f.category, []).append(f)
        return out

    def summary_line(self) -> str:
        counts = {}
        for f in self.findings:
            counts[f.severity.value] = counts.get(f.severity.value, 0) + 1
        if not counts:
            return "未发现明显风险点。"
        return "；".join(f"{k} {v} 项" for k, v in counts.items())
