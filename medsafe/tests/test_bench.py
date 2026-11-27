# -*- coding: utf-8 -*-
"""性能基准：验证响应时间与并发吞吐是否满足目标。

目标（需求）：单请求响应 < 300ms，并发处理能力 > 100 QPS。

方法论（刻意保守，避免自欺）：
- **报告 p50/p95/p99/max，不用均值做主判据**——300ms 是尾延迟目标；
- **预热 50 次请求**，避免首次请求的 import/缓存开销污染结果；
- **固定并声明并发度**，不使用「1/平均延迟」估算 QPS；
- **读写分开断言**：写请求按设计被单锁串行化，与读吞吐不是一回事；
- QPS 用「固定窗口内完成请求数 / 窗口秒数」计算。

默认跳过（CI/负载机器上必然抖动），需显式开启：

    $env:MEDSAFE_RUN_BENCH="1"; python -m unittest tests.test_bench -v

阈值可用环境变量覆盖：MEDSAFE_BENCH_MIN_QPS / MEDSAFE_BENCH_MAX_P95_MS。
"""

from __future__ import annotations

import http.client
import json
import os
import platform
import sys
import threading
import time
import unittest

from .support import ServerFixture, TempWorkspace

RUN_BENCH = os.environ.get("MEDSAFE_RUN_BENCH") == "1"

# 读混合负载：列表 / 多药组合 / 前端主接口 / 审查
READ_MIX = [
    ("GET", "/api/v1/drugs?limit=50", None, 7),
    ("GET", "/api/v1/interactions/query?drugs=aspirin%2Cwarfarin%2Csimvastatin", None, 1),
    ("GET", "/api/kb?mode=all", None, 1),
    ("GET", "/api/v1/stats", None, 1),
]
REVIEW_BODY = {"patient": {"name": "基准", "age": "70", "weight_kg": "60"},
               "rx": "阿司匹林 100 1\n华法林 5 1\n辛伐他汀 80 1\n布洛芬 400 3"}
WRITE_BODY = {"id": "bench_drug", "name": "基准药", "category": "基准类"}

CONCURRENCY = 8
DURATION = 3.0
WARMUP = 50


def quantile(sorted_values, q):
    if not sorted_values:
        return 0.0
    idx = min(int(len(sorted_values) * q), len(sorted_values) - 1)
    return sorted_values[idx]


class BenchBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not RUN_BENCH:
            raise unittest.SkipTest("默认跳过性能基准；设 MEDSAFE_RUN_BENCH=1 开启")
        cls.ws = TempWorkspace()
        cls.srv = ServerFixture(cls.ws)
        cls.port = cls.srv.port
        cls._warmup()

    @classmethod
    def tearDownClass(cls):
        if RUN_BENCH:
            cls.srv.close()
            cls.ws.cleanup()

    @classmethod
    def _warmup(cls):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=30)
        for _ in range(WARMUP):
            conn.request("GET", "/api/v1/drugs?limit=10")
            conn.getresponse().read()
        conn.close()

    def _pick(self, mix, counter_box):
        total = sum(w for _, _, _, w in mix)
        pos = counter_box[0] % total
        counter_box[0] += 1
        acc = 0
        for method, path, body, weight in mix:
            acc += weight
            if pos < acc:
                return method, path, body
        return mix[0][0], mix[0][1], mix[0][2]

    def _run_load(self, mix, concurrency=CONCURRENCY, duration=DURATION):
        latencies = []
        errors = []
        lock = threading.Lock()
        stop_at = time.perf_counter() + duration

        def worker():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
            counter = [0]
            local_lat, local_err = [], []
            try:
                while time.perf_counter() < stop_at:
                    method, path, body = self._pick(mix, counter)
                    payload = None
                    headers = {}
                    if body is not None:
                        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                        headers["Content-Type"] = "application/json"
                    t0 = time.perf_counter()
                    try:
                        conn.request(method, path, payload, headers)
                        resp = conn.getresponse()
                        resp.read()
                        if resp.status >= 400:
                            local_err.append(f"{method} {path} -> {resp.status}")
                    except Exception as exc:  # noqa: BLE001
                        local_err.append(repr(exc))
                        conn.close()
                        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
                    local_lat.append((time.perf_counter() - t0) * 1000)
            finally:
                conn.close()
                with lock:
                    latencies.extend(local_lat)
                    errors.extend(local_err)

        threads = [threading.Thread(target=worker) for _ in range(concurrency)]
        started = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.perf_counter() - started

        latencies.sort()
        return {
            "qps": len(latencies) / elapsed if elapsed > 0 else 0.0,
            "count": len(latencies),
            "errors": errors,
            "p50": quantile(latencies, 0.50),
            "p95": quantile(latencies, 0.95),
            "p99": quantile(latencies, 0.99),
            "max": latencies[-1] if latencies else 0.0,
        }

    def _report(self, title, res, extra=""):
        print(f"\n[{title}] 并发 {CONCURRENCY} · 时长 {DURATION}s · "
              f"Python {platform.python_version()} · {platform.system()}")
        print(f"  请求数 {res['count']} · QPS {res['qps']:.0f} · "
              f"p50 {res['p50']:.1f}ms · p95 {res['p95']:.1f}ms · "
              f"p99 {res['p99']:.1f}ms · max {res['max']:.1f}ms")
        if extra:
            print(f"  {extra}")
        if res["errors"]:
            print(f"  错误 {len(res['errors'])} 例，示例：{res['errors'][:3]}")


class TestReadPerformance(BenchBase):
    """读接口：目标 p95 < 50ms、QPS ≥ 500（远严于 300ms/100QPS 的要求）。"""

    def test_read_throughput_and_latency(self):
        res = self._run_load(READ_MIX)
        self._report("读混合负载", res,
                     "含 GET /api/kb?mode=all（约 300KB JSON）与 /api/v1/stats（每请求建库连接）")
        min_qps = float(os.environ.get("MEDSAFE_BENCH_MIN_QPS", "500"))
        max_p95 = float(os.environ.get("MEDSAFE_BENCH_MAX_P95_MS", "50"))
        self.assertFalse(res["errors"], res["errors"][:3])
        self.assertGreaterEqual(res["qps"], min_qps, f"读 QPS 未达标：{res['qps']:.0f}")
        self.assertLessEqual(res["p95"], max_p95, f"读 p95 未达标：{res['p95']:.1f}ms")
        # 需求硬指标：单请求 < 300ms、并发 > 100 QPS
        self.assertGreaterEqual(res["qps"], 100)
        self.assertLessEqual(res["max"], 300)

    def test_review_endpoint_latency(self):
        """五维审查（写报告不在此列，单独看）。"""
        res = self._run_load([("POST", "/api/review", REVIEW_BODY, 1)])
        self._report("处方审查 POST /api/review", res)
        self.assertFalse(res["errors"], res["errors"][:3])
        self.assertLessEqual(res["p95"], 300)
        self.assertGreaterEqual(res["qps"], 100)


class TestWritePerformance(BenchBase):
    """写接口：目标 p95 < 300ms、写 QPS ≥ 100。

    写请求被单写者锁串行化（设计如此：一次锁、一次 JSON 原子替换、
    一次知识库重建），因此其吞吐上限天然低于读接口。
    """

    def test_write_throughput_and_latency(self):
        mix = [("POST", "/api/v1/drugs", None, 1)]
        shared = {"n": 0}
        lock = threading.Lock()

        def worker():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
            lat, errs = [], []
            stop_at = time.perf_counter() + 2.0
            while time.perf_counter() < stop_at:
                with lock:
                    shared["n"] += 1
                    idx = shared["n"]
                body = {"id": f"bench_{idx}", "name": f"基准药{idx}", "category": "基准"}
                payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                t0 = time.perf_counter()
                try:
                    conn.request("POST", "/api/v1/drugs", payload,
                                 {"Content-Type": "application/json"})
                    resp = conn.getresponse()
                    resp.read()
                    if resp.status >= 400:
                        errs.append(resp.status)
                except Exception as exc:  # noqa: BLE001
                    errs.append(repr(exc))
                lat.append((time.perf_counter() - t0) * 1000)
            conn.close()
            return lat, errs

        results = []
        threads = [threading.Thread(target=lambda: results.append(worker()))
                   for _ in range(4)]
        started = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.perf_counter() - started

        lat = sorted(x for r in results for x in r[0])
        errs = [e for r in results for e in r[1]]
        res = {"count": len(lat), "qps": len(lat) / elapsed, "errors": errs,
               "p50": quantile(lat, .50), "p95": quantile(lat, .95),
               "p99": quantile(lat, .99), "max": lat[-1] if lat else 0.0}
        print(f"\n[写负载 POST /api/v1/drugs] 并发 4 · 写请求按设计串行化")
        print(f"  请求数 {res['count']} · QPS {res['qps']:.0f} · "
              f"p50 {res['p50']:.1f}ms · p95 {res['p95']:.1f}ms · "
              f"p99 {res['p99']:.1f}ms · max {res['max']:.1f}ms")
        print("  注：写路径含 fsync（0.2~2ms，偶发 10~30ms），是抖动主要来源；"
              "批量场景应使用 POST /api/v1/import（一次锁、一次落盘、一次重载）。")
        self.assertFalse(errs, errs[:3])
        self.assertLessEqual(res["p95"], 300, f"写 p95 未达标：{res['p95']:.1f}ms")
        self.assertGreaterEqual(res["qps"], 100, f"写 QPS 未达标：{res['qps']:.0f}")


if __name__ == "__main__":
    unittest.main()