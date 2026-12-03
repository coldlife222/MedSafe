# -*- coding: utf-8 -*-
"""配置模块：集中管理 MedSafe 的运行配置。

配置来源优先级：环境变量 > 默认值。所有路径均解析为绝对路径，
便于在不同操作系统下稳定运行。
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from typing import Optional


def _default_root_dir() -> str:
    """推断软件根目录（medsafe/ 本身）。

    两种运行形态需要分别处理：

    - 源码运行：本文件位于 ``medsafe/core/config.py``，向上两级即 ``medsafe/``，
      与 ``data/``、``medsafe.db`` 同级，日志也写在这里。
    - PyInstaller 打包（``sys.frozen``）：``__file__`` 指向临时解压目录，
      若沿用会把日志、数据库写到 Temp 并被系统清理，因此改用可执行文件所在目录。

    Returns:
        软件根目录的绝对路径。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    # core/config.py -> core/ -> medsafe/
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class AppConfig:
    """应用配置数据类。

    Attributes:
        root_dir: 软件根目录（即 medsafe/ 目录本身）。
        data_dir: 知识库 JSON 所在子目录名（相对 root_dir）。
        db_filename: SQLite 数据库文件名（相对 root_dir）。
        log_level: 日志级别字符串（INFO / DEBUG / WARNING ...）。
        log_filename: 日志文件名（相对 root_dir）。
    """

    root_dir: str = field(default_factory=_default_root_dir)
    data_dir: str = "data"
    db_filename: str = "medsafe.db"
    log_level: str = "INFO"
    log_filename: str = "medsafe.log"

    @property
    def db_path(self) -> str:
        """SQLite 数据库的绝对路径。"""
        return os.path.join(self.root_dir, self.db_filename)

    @property
    def log_path(self) -> str:
        """日志文件的绝对路径。"""
        return os.path.join(self.root_dir, self.log_filename)

    @property
    def knowledge_base_dir(self) -> str:
        """知识库 JSON 目录的绝对路径。"""
        return os.path.join(self.root_dir, self.data_dir)

    @classmethod
    def load(cls, environ: Optional[dict] = None) -> "AppConfig":
        """从环境变量加载配置（前缀 MEDSAFE_）。

        Args:
            environ: 可选的环境变量字典，默认使用 os.environ。

        Returns:
            依据环境变量覆盖后的 AppConfig 实例。
        """
        env = environ or os.environ
        cfg = cls()
        if env.get("MEDSAFE_DATA_DIR"):
            cfg.data_dir = env["MEDSAFE_DATA_DIR"]
        if env.get("MEDSAFE_DB"):
            cfg.db_filename = env["MEDSAFE_DB"]
        if env.get("MEDSAFE_LOG_LEVEL"):
            cfg.log_level = env["MEDSAFE_LOG_LEVEL"].upper()
        if env.get("MEDSAFE_LOG_FILE"):
            cfg.log_filename = env["MEDSAFE_LOG_FILE"]
        return cfg

    def describe(self) -> dict:
        """返回配置摘要（用于启动日志与诊断）。"""
        return {
            "root_dir": self.root_dir,
            "data_dir": self.data_dir,
            "db_path": self.db_path,
            "log_path": self.log_path,
            "log_level": self.log_level,
        }


def bundled_data_dir() -> str:
    """PyInstaller 单文件运行时内置的 ``data/`` 目录；源码运行时返回空串。"""
    base = getattr(sys, "_MEIPASS", "")
    if not base:
        return ""
    path = os.path.join(base, "data")
    return path if os.path.isdir(path) else ""


def _has_json(directory: str) -> bool:
    try:
        return any(name.lower().endswith(".json") for name in os.listdir(directory))
    except OSError:
        return False


def ensure_data_dir(cfg: "AppConfig") -> bool:
    """确保冻结运行时 exe 旁存在可写知识库目录。

    PyInstaller onefile 把 ``data/`` 打进包里，运行时解压到临时目录；临时目录会在
    退出后删除，故写入必须落到 exe 旁边。首次启动时把内置知识库**复制**过去
    （只补缺失文件，绝不覆盖已有的 ``user_kb.json``），此后所有读写都落在 exe 旁。

    Args:
        cfg: 已加载的应用配置（必要时会被就地修正 ``data_dir``）。

    Returns:
        是否存在可用的知识库目录（True 时调用方可继续加载知识库）。
    """
    if not getattr(sys, "frozen", False):
        return True

    target = cfg.knowledge_base_dir
    if os.path.isdir(target) and _has_json(target):
        return True

    source = bundled_data_dir()
    if not source:
        return False

    try:
        os.makedirs(target, exist_ok=True)
        for name in os.listdir(source):
            src = os.path.join(source, name)
            dst = os.path.join(target, name)
            if os.path.isfile(src) and not os.path.exists(dst):
                shutil.copy2(src, dst)
        return _has_json(target)
    except OSError:
        # 目录不可写（如装在 Program Files）：退回包内只读副本，
        # 审查与检索仍可用，写接口会按既有逻辑返回不可写错误。
        cfg.data_dir = source
        return True
