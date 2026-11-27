# -*- coding: utf-8 -*-
"""日志模块：为 MedSafe 提供统一的本地日志输出。

审查台运行于离线环境，所有日志仅写入本地文件并可选回显控制台，
不采集、不上传任何患者或处方数据，满足医疗隐私要求。
"""
from __future__ import annotations

import logging
import os
from typing import Optional

_DEFAULT_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def setup_logging(
    name: str = "medsafe",
    level: int = logging.INFO,
    log_file: Optional[str] = None,
    to_console: bool = True,
) -> logging.Logger:
    """初始化并返回一个命名 logger。

    Args:
        name: logger 名称，通常取模块名。
        level: 日志级别（如 logging.INFO / logging.DEBUG）。
        log_file: 本地日志文件路径；为 None 时不写文件。
        to_console: 是否同时输出到控制台。

    Returns:
        配置完成的 logging.Logger 实例。
    """
    logger = logging.getLogger(name)
    if logger.handlers:
        # 避免重复添加 handler（多次调用 setup_logging 时）
        return logger
    logger.setLevel(level)
    formatter = logging.Formatter(_DEFAULT_FORMAT)

    if log_file:
        abs_path = os.path.abspath(log_file)
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)
        fh = logging.FileHandler(abs_path, encoding="utf-8")
        fh.setFormatter(formatter)
        logger.addHandler(fh)

    if to_console:
        sh = logging.StreamHandler()
        sh.setFormatter(formatter)
        logger.addHandler(sh)
    return logger


def get_logger(name: str = "medsafe") -> logging.Logger:
    """获取已初始化的 logger；若尚未初始化则使用默认配置创建。"""
    logger = logging.getLogger(name)
    if not logger.handlers:
        return setup_logging(name)
    return logger
