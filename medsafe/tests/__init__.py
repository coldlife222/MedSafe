# -*- coding: utf-8 -*-
"""MedSafe 测试包。

运行（在 medsafe 目录下）：

    python -m unittest discover -s tests -t . -v

性能基准默认跳过，需显式开启：

    $env:MEDSAFE_RUN_BENCH="1"; python -m unittest tests.test_bench -v
"""