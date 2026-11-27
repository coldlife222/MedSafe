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
from core.config import AppConfig


def main():
    # 初始化日志与配置（离线，仅写本地文件）
    cfg = AppConfig.load()
    setup_logging(log_file=cfg.log_path, level=getattr(logging, cfg.log_level, logging.INFO))
    logger = logging.getLogger("medsafe")
    logger.info("MedSafe 启动 | 配置: %s", cfg.describe())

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
