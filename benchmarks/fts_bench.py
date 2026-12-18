"""Reproduce the historical SAG-Wiki chunk_fts test on a read-only copy."""

import argparse
import sqlite3
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

queries = [
    "CoreS3 主控",
    "CoreS3 屏幕",
    "StickS3 IMU",
    "Core2 屏幕",
    "CoreS3 AXP2101",
    "Cardputer 按键",
    "Unit CamS3 麦克风",
    "CoreS3 Core2 屏幕",
    "Core 系列 主控",
    "UIFlow2 IMU 加速度",
    "ESP32 S3 Wi Fi",
    "MSM261 灵敏度",
    "CoreInk 主控",
]
N = 200


def worker(uri, idx):
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as con:
        con.execute("PRAGMA query_only=1")
        lat = []
        for i in range(N):
            t0 = time.perf_counter()
            con.execute(
                "select rowid, bm25(chunk_fts,2,2,1) as s from chunk_fts where chunk_fts match ? order by s limit 5",
                (queries[(i + idx) % len(queries)],),
            ).fetchall()
            lat.append((time.perf_counter() - t0) * 1000)
        return lat


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("copy", type=Path, help="Authorized SAG-Wiki SQLite copy containing chunk_fts")
    args = parser.parse_args()
    if not args.copy.is_file():
        parser.error("Expected a readable database copy")
    uri = args.copy.resolve().as_uri() + "?mode=ro"
    for th in (1, 4, 8, 16):
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=th) as pool:
            futures = [pool.submit(worker, uri, i) for i in range(th)]
            try:
                allat = sorted(x for f in futures for x in f.result())
            except sqlite3.Error:
                parser.error(
                    "Read failed. Check the copy, its chunk_fts table and SQLite FTS5 support."
                )
        dt = time.perf_counter() - t0
        qps = len(allat) / dt
        print(
            f"threads={th:2d} n={len(allat)} qps={qps:.1f} "
            f"p50={statistics.median(allat):.1f}ms p95={allat[int(len(allat) * 0.95)]:.1f}ms "
            f"p99={allat[int(len(allat) * 0.99)]:.1f}ms max={max(allat):.1f}ms"
        )


if __name__ == "__main__":
    main()
