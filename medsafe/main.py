"""MedSafe 处方智能审查台 —— 程序入口。

默认启动桌面 GUI；
    --web [端口]  启动本地 Web 服务；
    --selftest    不开界面，仅输出运行环境自检报告后退出。
"""

from __future__ import annotations

import logging
import os
import sys

# 确保项目根目录在搜索路径中
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# 统一日志与配置（离线，仅写本地文件）
from core.logger import setup_logging
from core.config import AppConfig, ensure_data_dir


def _bootstrap_mirror(cfg: AppConfig, logger: logging.Logger) -> None:
    """冻结运行时，首次启动把 JSON 主本镜像进 SQLite（只做一次）。"""
    if not getattr(sys, "frozen", False):
        return
    try:
        from db import MedSafeDB

        db = MedSafeDB(cfg.db_path)
        empty = db.count_drugs() == 0
        db.close()
        if not empty:
            return
        from store import get_store

        result = get_store().resync_db(actor="bootstrap")
        logger.info("首次启动：已把知识库镜像到 SQLite %s", result.get("drugs"))
    except Exception as exc:  # 镜像失败不影响审查，仅记录
        logger.warning("首次启动镜像数据库失败：%s", exc)


def main():
    # 初始化日志与配置（离线，仅写本地文件）
    cfg = AppConfig.load()
    if not ensure_data_dir(cfg):
        # 冻结包内既没有 data/ 也无法释放到 exe 旁：尽早暴露，避免界面空白无从排查
        print("知识库目录缺失：请确认 MedSafe.exe 完整，或在同目录放置 data/ 后重试。")
        sys.exit(2)
    setup_logging(log_file=cfg.log_path, level=getattr(logging, cfg.log_level, logging.INFO))
    logger = logging.getLogger("medsafe")
    logger.info("MedSafe 启动 | 配置: %s", cfg.describe())
    _bootstrap_mirror(cfg, logger)

    if "--selftest" in sys.argv:
        # 无界面自检：输出环境与知识库状态，便于排查「知识库为空 / 数据库缺失」等问题
        from core.diagnostics import collect

        report = collect(cfg)
        print("=" * 60)
        print(f"{report.items.get('软件版本', 'MedSafe')} 运行环境自检")
        print("=" * 60)
        for line in report.lines():
            print(line)
        # 知识库加载失败时以非零码退出，便于脚本判断
        return 0 if report.items.get("知识库加载") == "成功" else 1

    if "--web" in sys.argv:
        # 启动本地 Web 服务，把五维引擎 + 知识库 + 数据库接到浏览器
        import web.serve as srv
        idx = sys.argv.index("--web")
        port = 8000
        if idx + 1 < len(sys.argv) and sys.argv[idx + 1].isdigit():
            port = int(sys.argv[idx + 1])
        srv.run(port=port)
        return

    # 启动 GUI。若当前 Python 环境未安装 tkinter（如精简版解释器），提示改用 Web 模式。
    try:
        import tkinter  # noqa: F401
    except ModuleNotFoundError as exc:
        logger.error("当前环境缺少 tkinter，无法启动桌面 GUI：%s", exc)
        print("\n当前 Python 环境未安装 tkinter，桌面界面不可用。")
        print("请使用 Web 模式启动：python main.py --web [端口]  或  medsafe/start_web.bat")
        print("浏览器访问 http://localhost:8000/\n")
        sys.exit(1)

    import ui.app as app

    app.main()


if __name__ == "__main__":
    main()
