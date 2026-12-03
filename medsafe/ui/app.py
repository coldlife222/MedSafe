"""MedSafe 处方智能审查台 —— Tkinter 桌面界面。

五板块（与 Web 前端视觉一致）：患者档案 / 处方录入 / 审查结果 / 报告导出 / 知识库检索。
左侧深色侧边栏导航 + 右侧内容区。仅依赖 Python 标准库 + Tkinter，离线运行。
引擎、知识库、数据库均来自 core / db 包。

视觉规范（与 web/index.html 同源）：
  侧边栏  #0b1220    强调色 #0e7490    面板底 #f4f6f8    卡片 #ffffff
  严重度：禁忌 #b30000 / 严重 #d32f2f / 中等 #ef6c00 / 轻度 #b58900 / 提示 #1565c0

统一约定（修复画面不协调）：
  · 字体：全部控件统一 Microsoft YaHei（含 ttk 控件走 ttk.Style）。
  · 按钮：primary=实心强调色 / secondary=浅灰描边，二选一，不再混搭白底。
  · 卡片：统一细边框 #e3e8ee，发现卡不再无边框。
  · 间距：PAD 常量统一（xs4 / s8 / m12 / l16 / xl20）。
"""

from __future__ import annotations

import os
import sys
import tempfile
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# 兼容直接运行与作为模块运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.data_loader import load_knowledge_base
from core.models import (
    Patient,
    PregnancyStatus,
    RenalFunction,
    HepaticFunction,
    Severity,
)
from core.engine import parse_prescription, run_review
from core.report import build_html, build_text

# ---------- 视觉规范 ----------
SIDE_BG = "#0b1220"
SIDE_BG_SEL = "#14304a"
SIDE_BG_HOVER = "#10203a"
ACCENT = "#0e7490"
ACCENT_DK = "#0c5f77"
ACCENT_TXT = "#ffffff"
PANEL_BG = "#f4f6f8"
CARD_BG = "#ffffff"
BORDER = "#e3e8ee"          # 统一卡片边框色
MUTED = "#5b6b7b"
SECONDARY_BG = "#eef2f6"    # 次级按钮底
SECONDARY_BG_HOVER = "#e2e8f0"

# 字体统一
FONT_LOGO = ("Microsoft YaHei", 18, "bold")
FONT_TITLE = ("Microsoft YaHei", 13, "bold")   # 卡片标题 / 工具条标题
FONT_NAV = ("Microsoft YaHei", 11)
FONT_BODY = ("Microsoft YaHei", 10)
FONT_SMALL = ("Microsoft YaHei", 9)
FONT_MONO = ("Consolas", 11)

# 间距统一
PAD_XS = 4
PAD_S = 8
PAD_M = 12
PAD_L = 16
PAD_XL = 20

SEV_COLORS = {
    Severity.CONTRA: "#b30000",
    Severity.SEVERE: "#d32f2f",
    Severity.MODERATE: "#ef6c00",
    Severity.MILD: "#b58900",
    Severity.INFO: "#1565c0",
}
SEV_ZH = {
    Severity.CONTRA: "禁忌",
    Severity.SEVERE: "严重",
    Severity.MODERATE: "中等",
    Severity.MILD: "轻度",
    Severity.INFO: "提示",
}
SEV_RANK = {
    Severity.CONTRA: 4,
    Severity.SEVERE: 3,
    Severity.MODERATE: 2,
    Severity.MILD: 1,
    Severity.INFO: 0,
}

NAV_ITEMS = [
    ("患者档案", "patient"),
    ("处方录入", "rx"),
    ("审查结果", "result"),
    ("报告导出", "export"),
    ("知识库检索", "kb"),
]


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("MedSafe 处方智能审查台 V1.0")
        self.root.geometry("1000x680")
        self.root.minsize(820, 560)
        self.root.option_add("*Font", "{Microsoft YaHei} 10")
        # ttk 控件默认不走 option_add，必须显式配置主题字体（用原生主题，避免冻结 exe 下 clam 致控件失效）
        try:
            style = ttk.Style()
            style.configure(".", font=FONT_BODY)
            style.configure("TEntry", font=FONT_BODY)
            style.configure("TCombobox", font=FONT_BODY)
            style.configure("TButton", font=FONT_BODY)
            style.configure("TLabel", font=FONT_BODY)
        except Exception:
            pass

        self.kb = load_knowledge_base()
        self.patient: Patient = Patient()
        self.items: list = []
        self.result = None
        self._panels = {}
        self._nav_btns = {}
        self._cv = {}            # 面板 key -> 画布，供滚轮统一滚动
        self._active_cv = None   # 当前可见面板的画布

        # 布局：左 sidebar + 右 content
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_content()

        self._build_patient_panel()
        self._build_rx_panel()
        self._build_result_panel()
        self._build_export_panel()
        self._build_kb_panel()

        self._show("patient")
        # 根窗口统一拦截滚轮，滚动当前可见面板画布（不受控件焦点影响）
        self.root.bind_all("<MouseWheel>", self._on_wheel)
        self.status.config(
            text=f"离线运行 · 本地知识库 {self.kb.drug_count()} 种药品 / "
                 f"{self.kb.interaction_count()} 条相互作用（含药物-食物/药物-疾病）"
        )

    # ---------- 统一构件 ----------
    def _card(self, parent: tk.Widget) -> tk.Frame:
        """统一卡片：白底 + 细边框，所有面板卡片一致。"""
        return tk.Frame(parent, bg=CARD_BG, bd=1, relief="solid",
                        highlightbackground=BORDER, highlightthickness=1)

    def _btn(self, parent: tk.Widget, text: str, command, kind: str = "primary") -> tk.Button:
        """统一按钮：primary=实心强调色；secondary=浅灰描边。"""
        if kind == "primary":
            bg, fg, abg = ACCENT, ACCENT_TXT, ACCENT_DK
        else:
            bg, fg, abg = SECONDARY_BG, "#0b1220", SECONDARY_BG_HOVER
        return tk.Button(parent, text=text, bg=bg, fg=fg,
                         activebackground=abg, activeforeground=fg,
                         relief="flat", font=FONT_BODY, padx=14, pady=5, command=command)

    # ---------- 侧边栏 ----------
    def _build_sidebar(self):
        sb = tk.Frame(self.root, bg=SIDE_BG, width=210)
        sb.grid(row=0, column=0, sticky="ns")
        sb.grid_propagate(False)

        tk.Label(sb, text="MedSafe", bg=SIDE_BG, fg="#ffffff",
                 font=FONT_LOGO).pack(anchor="w", padx=18, pady=(18, 0))
        tk.Label(sb, text="处方智能审查台", bg=SIDE_BG, fg="#7fd3e0",
                 font=FONT_NAV).pack(anchor="w", padx=18, pady=(0, 4))
        tk.Frame(sb, bg="#1d3a52", height=1).pack(fill="x", padx=14, pady=(6, 14))

        for label, key in NAV_ITEMS:
            b = tk.Button(sb, text=label, bg=SIDE_BG, fg="#cdd9e5",
                          activebackground=SIDE_BG_HOVER, activeforeground="#ffffff",
                          relief="flat", anchor="w", padx=18, pady=10,
                          font=FONT_NAV,
                          command=lambda k=key: self._show(k))
            b.pack(fill="x")
            self._nav_btns[key] = b

        foot = tk.Label(sb, text="审查维度\n相互作用·剂量·禁忌\n重复用药·给药时机",
                        bg=SIDE_BG, fg="#6b7c8d", justify="left",
                        font=FONT_SMALL)
        foot.pack(anchor="w", padx=18, side="bottom", pady=14)

    def _build_content(self):
        self.content = tk.Frame(self.root, bg=PANEL_BG)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(1, weight=1)   # 让主体区(body)随窗口纵向扩张
        # 顶部工具条
        bar = tk.Frame(self.content, bg="#ffffff", height=48)
        bar.grid(row=0, column=0, sticky="ew")
        bar.pack_propagate(False)
        tk.Label(bar, text="MedSafe 处方智能审查台", bg="#ffffff", fg="#0b1220",
                 font=FONT_TITLE).pack(side="left", padx=16)
        self.run_btn = tk.Button(bar, text="▶ 运行审查", bg=ACCENT, fg=ACCENT_TXT,
                                 activebackground=ACCENT_DK, relief="flat",
                                 padx=16, pady=6, font=FONT_NAV,
                                 command=self.do_review)
        self.run_btn.pack(side="right", padx=16)
        self.topchip = tk.Label(bar, text="", bg="#ffffff", fg=MUTED, font=FONT_BODY)
        self.topchip.pack(side="right", padx=6)

        self.body = tk.Frame(self.content, bg=PANEL_BG)
        self.body.grid(row=1, column=0, sticky="nsew")
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(0, weight=1)

        self.status = tk.Label(self.content, text="", bg="#e9eef2", fg="#33414f",
                               anchor="w", font=FONT_SMALL)
        self.status.grid(row=2, column=0, sticky="ew")

    def _panel(self, key: str) -> tk.Frame:
        f = tk.Frame(self.body, bg=PANEL_BG)
        f.grid(row=0, column=0, sticky="nsew")
        f.columnconfigure(0, weight=1)
        f.rowconfigure(0, weight=1)
        self._panels[key] = f
        return f

    def _show(self, key: str):
        for k, f in self._panels.items():
            f.grid_remove()
        self._panels[key].grid()
        self._active_cv = self._cv.get(key)
        for k, b in self._nav_btns.items():
            if k == key:
                b.config(bg=SIDE_BG_SEL, fg="#ffffff")
            else:
                b.config(bg=SIDE_BG, fg="#cdd9e5")

    # ---------- 通用：滚动容器 ----------
    def _scroll(self, parent: tk.Widget, key: str):
        cv = tk.Canvas(parent, bg=PANEL_BG, highlightthickness=0)
        cv.config(yscrollincrement=1)   # 1 单位 = 1 像素，滚轮步长可控
        sb = ttk.Scrollbar(parent, orient="vertical", command=cv.yview)
        inner = tk.Frame(cv, bg=PANEL_BG)
        inner_id = cv.create_window((0, 0), window=inner, anchor="nw")
        self._cv[key] = cv

        def _on_inner(_e):
            cv.configure(scrollregion=cv.bbox("all"))

        def _on_cv(_e):
            # 让内部内容框宽度跟随画布宽度，窗口拉宽时卡片自动铺满
            cv.itemconfig(inner_id, width=cv.winfo_width())
            cv.configure(scrollregion=cv.bbox("all"))

        inner.bind("<Configure>", _on_inner)
        cv.bind("<Configure>", _on_cv)
        cv.configure(yscrollcommand=sb.set)
        cv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return inner

    def _on_wheel(self, event):
        # 根窗口 bind_all 统一拦截滚轮（不受焦点影响），滚动当前可见面板画布
        if self._active_cv is None:
            return
        # 每格约 60px（delta 通常 ±120），方向随滚轮
        self._active_cv.yview_scroll(int(-1 * event.delta / 2), "units")

    # ---------- 患者档案 ----------
    def _build_patient_panel(self):
        f = self._panel("patient")
        inner = self._scroll(f, "patient")
        card = self._card(inner)
        card.pack(fill="x", padx=PAD_L, pady=PAD_L)
        tk.Label(card, text="患者个体化档案", bg=CARD_BG, fg="#0b1220",
                 font=FONT_TITLE).pack(anchor="w", padx=PAD_L, pady=(PAD_M, PAD_S))

        grid = tk.Frame(card, bg=CARD_BG)
        grid.pack(fill="x", padx=PAD_L, pady=(0, PAD_M))
        grid.columnconfigure(0, weight=0)   # 标签列
        grid.columnconfigure(1, weight=1)   # 控件列

        def row(i, label, widget):
            tk.Label(grid, text=label, bg=CARD_BG, fg=MUTED, anchor="e",
                     font=FONT_BODY).grid(row=i, column=0, sticky="e",
                                          padx=(0, 12), pady=PAD_S)
            widget.grid(row=i, column=1, sticky="w", pady=PAD_S)

        self.e_name = ttk.Entry(grid, width=22)
        row(0, "姓名", self.e_name)
        self.e_age = ttk.Entry(grid, width=10)
        row(1, "年龄", self.e_age)
        self.e_weight = ttk.Entry(grid, width=10)
        row(2, "体重(kg)", self.e_weight)
        self.e_sex = ttk.Combobox(grid, values=["男", "女", "未知"], width=10, state="readonly")
        self.e_sex.set("未知"); row(3, "性别", self.e_sex)
        self.e_preg = ttk.Combobox(grid, values=[e.value for e in PregnancyStatus], width=12, state="readonly")
        self.e_preg.set("无"); row(4, "妊娠状态", self.e_preg)
        self.e_renal = ttk.Combobox(grid, values=[e.value for e in RenalFunction], width=12, state="readonly")
        self.e_renal.set("正常"); row(5, "肾功能", self.e_renal)
        self.e_hep = ttk.Combobox(grid, values=[e.value for e in HepaticFunction], width=12, state="readonly")
        self.e_hep.set("正常"); row(6, "肝功能", self.e_hep)
        self.e_allergy = ttk.Entry(grid, width=52)
        row(7, "过敏史(逗号分隔)", self.e_allergy)
        self.e_comorb = ttk.Entry(grid, width=52)
        row(8, "合并症/禁忌标签(逗号分隔)", self.e_comorb)

        bx = tk.Frame(card, bg=CARD_BG)
        bx.pack(anchor="w", padx=PAD_L, pady=(0, PAD_S))
        self._btn(bx, "保存患者档案", self.save_patient, "primary").pack(side="left")
        self.patient_msg = tk.Label(card, text="", bg=CARD_BG, fg="#2e7d32",
                                    font=FONT_BODY)
        self.patient_msg.pack(anchor="w", padx=PAD_L, pady=(PAD_XS, PAD_M))

        hint = ("填写说明：\n"
                "· 过敏史可填过敏类别(如 青霉素、NSAID)或具体药名(如 阿司匹林)\n"
                "· 合并症填禁忌标签，如 活动性溃疡、哮喘、eGFR<45、高钾血症、使用硝酸酯类药物\n"
                "· 妊娠状态对妊娠/哺乳患者自动触发分级警示")
        tk.Label(card, text=hint, bg=CARD_BG, fg=MUTED, justify="left",
                 font=FONT_SMALL).pack(anchor="w", padx=PAD_L, pady=(0, PAD_M))

    def save_patient(self):
        try:
            age = int(self.e_age.get()) if self.e_age.get().strip() else None
        except ValueError:
            age = None
        try:
            weight = float(self.e_weight.get()) if self.e_weight.get().strip() else None
        except ValueError:
            weight = None
        self.patient = Patient(
            name=self.e_name.get().strip() or "匿名",
            age=age,
            weight_kg=weight,
            sex=self.e_sex.get(),
            pregnancy=PregnancyStatus(self.e_preg.get()),
            renal=RenalFunction(self.e_renal.get()),
            hepatic=HepaticFunction(self.e_hep.get()),
            allergies=[a for a in self.e_allergy.get().split(",") if a.strip()],
            comorbidities=[c for c in self.e_comorb.get().split(",") if c.strip()],
        )
        self.patient_msg.config(text="✔ 患者档案已保存", fg="#2e7d32")

    # ---------- 处方录入 ----------
    def _build_rx_panel(self):
        f = self._panel("rx")
        inner = self._scroll(f, "rx")
        card = self._card(inner)
        card.pack(fill="both", expand=True, padx=PAD_L, pady=PAD_L)
        tk.Label(card, text="处方录入", bg=CARD_BG, fg="#0b1220",
                 font=FONT_TITLE).pack(anchor="w", padx=PAD_L, pady=(PAD_M, PAD_S))
        tk.Label(card, text="每行一条用药，格式：药名 [剂量mg] [每日次数]。支持 g/克 自动换算为 mg。",
                 bg=CARD_BG, fg=MUTED, font=FONT_BODY).pack(anchor="w", padx=PAD_L, pady=(0, PAD_S))
        self.rx_text = tk.Text(card, height=12, width=90, font=FONT_MONO)
        self.rx_text.pack(fill="both", expand=True, padx=PAD_L, pady=PAD_S)
        self.rx_text.insert("1.0", "阿司匹林 100 1\n华法林 5 1\n西地那非 50 1\n辛伐他汀 80 1\n布洛芬 400 3\n二甲双胍 1000 2")
        bx = tk.Frame(card, bg=CARD_BG)
        bx.pack(fill="x", padx=PAD_L, pady=(PAD_S, PAD_M))
        self._btn(bx, "解析预览", self.preview_rx, "secondary").pack(side="left")
        self._btn(bx, "开始审查", self.do_review, "primary").pack(side="left", padx=PAD_S)
        tk.Label(bx, text="未识别药品会标注（未识别），不影响其余审查。",
                 bg=CARD_BG, fg=MUTED, font=FONT_SMALL).pack(side="left", padx=PAD_S)
        tk.Label(card, text="已解析处方", bg=CARD_BG, fg=MUTED,
                 font=FONT_BODY).pack(anchor="w", padx=PAD_L, pady=(PAD_S, PAD_XS))
        self.rx_list = tk.Listbox(card, height=6)
        self.rx_list.pack(fill="x", padx=PAD_L, pady=(0, PAD_M))

    def preview_rx(self):
        self.items = parse_prescription(self.rx_text.get("1.0", "end"), self.kb)
        self.rx_list.delete(0, "end")
        for it in self.items:
            label = it.matched_name or it.raw_name
            extra = "" if it.drug_id else "（未识别）"
            self.rx_list.insert("end", f"{label} | {it.dose_mg or '-'}mg | {it.times_per_day or '-'}次/日 {extra}")

    # ---------- 审查结果 ----------
    def _build_result_panel(self):
        f = self._panel("result")
        self.res_inner = self._scroll(f, "result")
        self.res_inner.configure(bg=PANEL_BG)

    def _render_result(self):
        for w in list(self.res_inner.winfo_children()):
            w.destroy()
        r = self.result
        top = r.top_severity()

        # 严重度统计条（stat-row）：5 等宽彩色格
        stat = tk.Frame(self.res_inner, bg=PANEL_BG)
        stat.pack(fill="x", padx=PAD_L, pady=(PAD_M, 0))
        counts = {s: 0 for s in SEV_COLORS}
        for fnd in r.findings:
            counts[fnd.severity] = counts.get(fnd.severity, 0) + 1
        order = [Severity.CONTRA, Severity.SEVERE, Severity.MODERATE, Severity.MILD, Severity.INFO]
        for i, s in enumerate(order):
            cell = tk.Frame(stat, bg=SEV_COLORS[s], height=58)
            cell.pack(side="left", padx=PAD_XS, fill="y")
            cell.pack_propagate(False)
            tk.Label(cell, text=str(counts[s]), bg=SEV_COLORS[s], fg="#ffffff",
                     font=("Microsoft YaHei", 20, "bold")).pack(expand=True)
            tk.Label(cell, text=SEV_ZH[s], bg=SEV_COLORS[s], fg="#ffffff",
                     font=FONT_BODY).pack()

        # 患者卡
        pc = self._card(self.res_inner)
        pc.pack(fill="x", padx=PAD_L, pady=(PAD_M, 0))
        p = self.patient
        info = (f"患者：{p.name} ｜ {p.age or '—'}岁 ｜ {p.sex} ｜ 肾:{p.renal.value} 肝:{p.hepatic.value}\n"
                f"过敏：{('、'.join(p.allergies) if p.allergies else '无')} ｜ "
                f"合并症：{('、'.join(p.comorbidities) if p.comorbidities else '无')}")
        tk.Label(pc, text=info, bg=CARD_BG, fg="#33414f", justify="left",
                 font=FONT_BODY).pack(anchor="w", padx=PAD_L, pady=PAD_M)

        # 结论条
        tk.Label(self.res_inner, text=f"总体结论：最高风险【{SEV_ZH[top]}】 — {r.summary_line()}",
                 bg=SEV_COLORS[top], fg="#ffffff", anchor="w",
                 font=FONT_TITLE).pack(fill="x", padx=PAD_L, pady=(PAD_M, 0))

        # 患者用药总结表（合并同类注意事项，与 Web 端同源）
        notes = getattr(r, "summary_notes", []) or []
        tk.Label(self.res_inner, text=f"患者用药总结表（{len(notes)} 条）", bg=PANEL_BG,
                 fg="#0b1220", font=FONT_TITLE).pack(anchor="w", padx=PAD_L, pady=(PAD_M, PAD_S))
        if not notes:
            tk.Label(self.res_inner, text="暂无需特别提示的用药注意事项。", bg=PANEL_BG,
                     fg=MUTED, font=FONT_BODY).pack(anchor="w", padx=PAD_L)
        for i, note in enumerate(notes, 1):
            self._summary_card(note, i)

        # 发现卡片
        tk.Label(self.res_inner, text="审查发现", bg=PANEL_BG, fg="#0b1220",
                 font=FONT_TITLE).pack(anchor="w", padx=PAD_L, pady=(PAD_M, PAD_S))
        if not r.findings:
            tk.Label(self.res_inner, text="未检出明确风险点（仍须结合临床判断）。",
                     bg=PANEL_BG, fg=MUTED, font=FONT_BODY).pack(anchor="w", padx=PAD_L)
        for fnd in sorted(r.findings, key=lambda x: -SEV_RANK.get(x.severity, 0)):
            self._find_card(fnd)
        # 给药时机
        if r.schedule_hints:
            tk.Label(self.res_inner, text="个体化用药时间安排", bg=PANEL_BG, fg="#0b1220",
                     font=FONT_TITLE).pack(anchor="w", padx=PAD_L, pady=(PAD_M, PAD_S))
            for h in r.schedule_hints:
                tk.Label(self.res_inner, text=f"· {h}", bg=PANEL_BG, fg="#33414f",
                         anchor="w", font=FONT_BODY).pack(fill="x", padx=PAD_L + PAD_S)

    def _summary_card(self, note, index: int):
        """总结表的一行：注意事项 + 涉及药品 + 等级 + 可展开的合并明细。"""
        sev = getattr(note, "severity", Severity.INFO)
        color = SEV_COLORS.get(sev, MUTED)
        card = self._card(self.res_inner)
        card.pack(fill="x", padx=PAD_L, pady=PAD_S)
        tk.Frame(card, bg=color, width=6).pack(side="left", fill="y")
        box = tk.Frame(card, bg=CARD_BG)
        box.pack(side="left", fill="both", expand=True)

        head = tk.Frame(box, bg=CARD_BG)
        head.pack(fill="x", padx=PAD_M, pady=(PAD_S, 0))
        tk.Label(head, text=f"{index}", bg=CARD_BG, fg=MUTED, font=FONT_SMALL,
                 width=2).pack(side="left")
        tk.Label(head, text=SEV_ZH.get(sev, ""), bg=color, fg="#ffffff",
                 font=("Microsoft YaHei", 9, "bold"), padx=6, pady=2).pack(side="right")
        tk.Label(head, text=getattr(note, "text", ""), bg=CARD_BG, fg="#0b1220",
                 font=FONT_TITLE, anchor="w", justify="left",
                 wraplength=640).pack(side="left", padx=(PAD_XS, PAD_S))

        group = getattr(note, "group", "") or ""
        sources = getattr(note, "sources", []) or []
        meta = group
        if sources:
            meta = f"{meta} · 来源：{'/'.join(sources)}" if meta else f"来源：{'/'.join(sources)}"
        if meta:
            tk.Label(box, text=meta, bg=CARD_BG, fg=MUTED, font=FONT_SMALL,
                     anchor="w", justify="left", wraplength=700).pack(anchor="w", padx=PAD_M)
        drugs = "、".join(getattr(note, "drugs", []) or []) or "—"
        tk.Label(box, text=f"涉及药品：{drugs}", bg=CARD_BG, fg="#33414f", font=FONT_BODY,
                 anchor="w", justify="left", wraplength=700).pack(anchor="w", padx=PAD_M, pady=(2, 0))

        parts = getattr(note, "items", []) or []
        if len(parts) > 1:
            detail = tk.Frame(box, bg=CARD_BG)
            for part in parts:
                part_drugs = "、".join(part.get("drugs") or []) or "—"
                tk.Label(detail,
                         text=f"· [{part.get('source') or '—'}] {part.get('text') or '—'}（{part_drugs}）",
                         bg=CARD_BG, fg=MUTED, font=FONT_SMALL, anchor="w", justify="left",
                         wraplength=670).pack(anchor="w", padx=PAD_M, pady=1)
            toggle = tk.Label(box, text=f"▸ 展开合并明细（由 {len(parts)} 条原始信息合并）",
                              bg=CARD_BG, fg=ACCENT_DK, font=FONT_SMALL,
                              cursor="hand2", anchor="w")
            toggle.pack(anchor="w", padx=PAD_M, pady=(2, PAD_S))
            opened = {"v": False}

            def _toggle(_event=None):
                opened["v"] = not opened["v"]
                if opened["v"]:
                    detail.pack(fill="x", before=toggle)
                    toggle.config(text=f"▾ 收起合并明细（由 {len(parts)} 条原始信息合并）")
                else:
                    detail.pack_forget()
                    toggle.config(text=f"▸ 展开合并明细（由 {len(parts)} 条原始信息合并）")

            toggle.bind("<Button-1>", _toggle)
        else:
            tk.Frame(box, bg=CARD_BG, height=PAD_S).pack()

    def _find_card(self, fnd):
        c = self._card(self.res_inner)
        c.pack(fill="x", padx=PAD_L, pady=PAD_S)
        bar = tk.Frame(c, bg=SEV_COLORS[fnd.severity], width=6)
        bar.pack(side="left", fill="y")
        box = tk.Frame(c, bg=CARD_BG)
        box.pack(side="left", fill="both", expand=True)
        head = tk.Frame(box, bg=CARD_BG)
        head.pack(fill="x", padx=PAD_M, pady=(PAD_S, 0))
        tk.Label(head, text=SEV_ZH[fnd.severity], bg=SEV_COLORS[fnd.severity], fg="#ffffff",
                 font=("Microsoft YaHei", 9, "bold"), padx=6, pady=2).pack(side="left")
        tk.Label(head, text=f"{fnd.category} · {fnd.title}", bg=CARD_BG, fg="#0b1220",
                 font=FONT_TITLE, anchor="w").pack(side="left", padx=PAD_S)
        tk.Label(box, text=f"说明：{fnd.detail}", bg=CARD_BG, fg="#33414f", justify="left",
                 wraplength=760, font=FONT_BODY).pack(anchor="w", padx=PAD_M, pady=(PAD_XS, 0))
        tk.Label(box, text=f"建议：{fnd.recommendation}", bg=CARD_BG, fg=ACCENT_DK, justify="left",
                 wraplength=760, font=FONT_BODY).pack(anchor="w", padx=PAD_M, pady=(0, PAD_S))

    # ---------- 报告导出 ----------
    def _build_export_panel(self):
        f = self._panel("export")
        inner = self._scroll(f, "export")
        card = self._card(inner)
        card.pack(fill="x", padx=PAD_L, pady=PAD_L)
        tk.Label(card, text="报告导出", bg=CARD_BG, fg="#0b1220",
                 font=FONT_TITLE).pack(anchor="w", padx=PAD_L, pady=(PAD_M, PAD_S))
        tk.Label(card, text="先点击「运行审查」生成结果，再导出。报告含五维发现、患者档案与给药时机。",
                 bg=CARD_BG, fg=MUTED, font=FONT_BODY).pack(anchor="w", padx=PAD_L, pady=(0, PAD_S))
        bx = tk.Frame(card, bg=CARD_BG)
        bx.pack(fill="x", padx=PAD_L, pady=(PAD_S, PAD_M))
        self._btn(bx, "导出 HTML(可打印)", self.export_html, "primary").pack(side="left")
        self._btn(bx, "导出 纯文本", self.export_text, "primary").pack(side="left", padx=PAD_S)
        self._btn(bx, "浏览器预览", self.preview_browser, "secondary").pack(side="left", padx=PAD_S)

    def _ensure_result(self) -> bool:
        if self.result is None:
            messagebox.showwarning("提示", "请先点击「运行审查」。")
            return False
        return True

    def export_html(self):
        if not self._ensure_result():
            return
        path = filedialog.asksaveasfilename(defaultextension=".html",
                                            filetypes=[("HTML", "*.html")],
                                            initialfile="MedSafe审查报告.html")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(build_html(self.patient, self.items, self.result))
        messagebox.showinfo("已导出", f"报告已保存：\n{path}")

    def export_text(self):
        if not self._ensure_result():
            return
        path = filedialog.asksaveasfilename(defaultextension=".txt",
                                            filetypes=[("文本", "*.txt")],
                                            initialfile="MedSafe审查报告.txt")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(build_text(self.patient, self.items, self.result))
        messagebox.showinfo("已导出", f"报告已保存：\n{path}")

    def preview_browser(self):
        if not self._ensure_result():
            return
        fd, path = tempfile.mkstemp(suffix=".html", prefix="medsafe_")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(build_html(self.patient, self.items, self.result))
        webbrowser.open(path)

    # ---------- 知识库检索 ----------
    def _build_kb_panel(self):
        f = self._panel("kb")
        inner = self._scroll(f, "kb")
        card = self._card(inner)
        card.pack(fill="both", expand=True, padx=PAD_L, pady=PAD_L)
        tk.Label(card, text="知识库检索", bg=CARD_BG, fg="#0b1220",
                 font=FONT_TITLE).pack(anchor="w", padx=PAD_L, pady=(PAD_M, PAD_S))
        bx = tk.Frame(card, bg=CARD_BG)
        bx.pack(fill="x", padx=PAD_L, pady=(0, PAD_S))
        self.kb_mode = ttk.Combobox(bx, values=["按药名/别名/商品名", "按药理类别", "按相互作用等级"],
                                    width=20, state="readonly")
        self.kb_mode.set("按药名/别名/商品名"); self.kb_mode.pack(side="left")
        self.kb_query = ttk.Entry(bx, width=32); self.kb_query.pack(side="left", padx=PAD_S)
        self.kb_query.insert(0, "他汀")
        self._btn(bx, "检索", self.kb_search, "primary").pack(side="left")
        self._btn(bx, "清空", self.kb_clear, "secondary").pack(side="left", padx=PAD_S)

        pane = tk.Frame(card, bg=CARD_BG)
        pane.pack(fill="both", expand=True, padx=PAD_L, pady=(0, PAD_M))
        pane.columnconfigure(0, weight=1); pane.columnconfigure(1, weight=2)
        pane.rowconfigure(0, weight=1)
        self.kb_list = tk.Listbox(pane)
        self.kb_list.grid(row=0, column=0, sticky="nsew")
        self.kb_list.bind("<<ListboxSelect>>", self.kb_on_select)
        self.kb_detail = tk.Text(pane, wrap="word", font=FONT_BODY, state="disabled")
        self.kb_detail.grid(row=0, column=1, sticky="nsew", padx=(PAD_S, 0))

    def kb_clear(self):
        self.kb_query.delete(0, "end")
        self.kb_list.delete(0, "end")
        self.kb_detail.config(state="normal")
        self.kb_detail.delete("1.0", "end")
        self.kb_detail.config(state="disabled")

    def kb_search(self):
        mode = self.kb_mode.get()
        q = self.kb_query.get().strip()
        self.kb_list.delete(0, "end")
        self._kb_hits = []
        if mode == "按药名/别名/商品名":
            hits = self.kb.search_drugs(q)
            for d in hits:
                self.kb_list.insert("end", f"{d['name']}（{d.get('category','')}）")
                self._kb_hits.append(("drug", d))
        elif mode == "按药理类别":
            hits = self.kb.search_drugs_by_category(q)
            for d in hits:
                self.kb_list.insert("end", f"{d['name']}（{d.get('category','')}）")
                self._kb_hits.append(("drug", d))
        else:
            lvl_map = {"禁忌": "contra", "严重": "severe", "中等": "moderate", "轻度": "mild"}
            sev = lvl_map.get(q, q)
            hits = self.kb.get_interactions_by_severity(sev)
            for it in hits:
                a = self.kb.get_drug(it["a"]); an = a["name"] if a else it["a"]
                if it.get("type") == "drug-food":
                    label = f"[食物] {an} × {it.get('b','')}（{SEV_ZH.get(_sev_of(it), it.get('severity'))}）"
                elif it.get("type") == "drug-disease":
                    label = f"[疾病] {an} × {it.get('b','')}（{SEV_ZH.get(_sev_of(it), it.get('severity'))}）"
                else:
                    b = self.kb.get_drug(it["b"]); bn = b["name"] if b else it["b"]
                    label = f"[药物] {an} × {bn}（{SEV_ZH.get(_sev_of(it), it.get('severity'))}）"
                self.kb_list.insert("end", label)
                self._kb_hits.append(("inter", it))
        if not self._kb_hits:
            self.kb_list.insert("end", "（无匹配结果）")

    def kb_on_select(self, event):
        sel = self.kb_list.curselection()
        if not sel:
            return
        hit = self._kb_hits[sel[0]]
        self.kb_detail.config(state="normal")
        self.kb_detail.delete("1.0", "end")
        if hit[0] == "drug":
            d = hit[1]
            lines = [
                f"通用名：{d.get('name','')}",
                f"商品名：{', '.join(d.get('brand_names', []) or [])}",
                f"药理类别：{d.get('category','')}",
                f"妊娠分级：{d.get('pregnancy_category','')}",
                f"适应症：{d.get('indications','')}",
                f"常用剂量：{d.get('common_dosage','')}",
                f"给药途径：{d.get('route','')}",
                f"剂量上限(mg)：单次 {d.get('max_single_mg','-')} / 日 {d.get('max_daily_mg','-')}",
                f"禁忌症：{d.get('contraindications','')}",
                f"不良反应：{d.get('adverse_reactions','')}",
                f"注意事项：{d.get('precautions','')}",
                f"来源：{d.get('source','')} ｜ 更新：{d.get('updated','')}",
            ]
            self.kb_detail.insert("end", "\n".join(lines))
        else:
            it = hit[1]
            lines = [
                f"类型：{it.get('type','')}",
                f"等级：{SEV_ZH.get(_sev_of(it), it.get('severity'))}",
                f"机制：{it.get('mechanism','')}",
                f"临床建议：{it.get('recommendation','')}",
                f"来源：{it.get('source','')} ｜ 更新：{it.get('updated','')}",
            ]
            self.kb_detail.insert("end", "\n".join(lines))
        self.kb_detail.config(state="disabled")

    # ---------- 审查入口 ----------
    def do_review(self):
        self.save_patient()
        self.items = parse_prescription(self.rx_text.get("1.0", "end"), self.kb)
        self.result = run_review(self.patient, self.items, self.kb)
        top = self.result.top_severity()
        self.topchip.config(text=f"最高风险：{SEV_ZH[top]}", fg=SEV_COLORS[top])
        self._render_result()
        self._show("result")
        self.status.config(text=f"审查完成：{self.result.summary_line()}")


def _sev_of(it: dict):
    """把 KB 相互作用里的英文 severity 映射回 Severity 枚举（用于中文标签/配色）。"""
    mapping = {"contra": Severity.CONTRA, "severe": Severity.SEVERE,
               "moderate": Severity.MODERATE, "mild": Severity.MILD,
               "info": Severity.INFO}
    return mapping.get(it.get("severity"), Severity.INFO)


def main():
    try:
        # HiDPI：高缩放屏下 tkinter 点击坐标会偏移，导致“控件点不动、滚动条还能中”
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # SYSTEM_DPI_AWARE
        except Exception:
            pass
        root = tk.Tk()
        App(root)
        root.mainloop()
    except Exception as exc:  # 兜底：windowed 模式下异常会被静默吞掉，这里弹出可见错误
        import os
        import tempfile
        import traceback

        tb = traceback.format_exc()
        try:
            logp = os.path.join(tempfile.gettempdir(), "medsafe_gui_error.log")
            with open(logp, "w", encoding="utf-8") as fh:
                fh.write(tb)
        except Exception:
            pass
        try:
            messagebox.showerror(
                "MedSafe 启动失败",
                f"{type(exc).__name__}: {exc}\n\n完整错误已写入：\n"
                f"{tempfile.gettempdir()}\\medsafe_gui_error.log",
            )
        except Exception:
            pass


if __name__ == "__main__":
    main()
