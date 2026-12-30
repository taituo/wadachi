"""Measure find against a converted store using a disposable private index."""

import argparse
import os
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from wadachi.dump import default_store
from wadachi.search import boundary, find, index_path, query


def elapsed(operation):
    start = time.perf_counter()
    operation()
    return (time.perf_counter() - start) * 1000


def measure(label, operation, runs):
    samples = sorted(elapsed(operation) for _ in range(runs))
    p95 = samples[(95 * runs - 1) // 100]
    print(f"{label} median {statistics.median(samples):.2f} ms, p95 {p95:.2f} ms")


def benchmark(store, runs):
    # Fixed workload. A store with no matching events measures the miss path.
    words = ["the", "and"]
    date = "2020-01-01"
    harness = "opencode"

    def cli(*args):
        subprocess.run([sys.executable, "-m", "wadachi", "find", "--store", str(store),
                        "--json", "--include-current", *args], stdout=subprocess.DEVNULL, check=True)

    def search():
        cli(*words, "--harness", harness, "--since", date)

    def read(db):
        return find(db, words, harness=harness, since=boundary(date))

    print(platform.system(), platform.machine(), "Python", platform.python_version(), "SQLite", sqlite3.sqlite_version)
    print(f"Fresh index and first CLI search {elapsed(search) / 1000:.2f} s")
    count = query(store, lambda db: db.execute("SELECT count(*) FROM sessions WHERE harness IS NOT NULL").fetchone()[0])
    print(f"{count} sessions, {index_path(store).stat().st_size} index bytes, {len(query(store, read))} sessions returned")
    measure("Refresh", lambda: query(store, lambda db: None), runs)
    measure("Search including refresh", lambda: query(store, read), runs)
    measure("Full CLI search", search, runs)
    measure("Full CLI listing", cli, runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", default=default_store(), type=Path)
    parser.add_argument("--runs", default=31, type=int)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    with tempfile.TemporaryDirectory(prefix="wadachi-bench-") as directory:
        os.environ["XDG_DATA_HOME"] = directory
        benchmark(args.store, args.runs)


if __name__ == "__main__":
    main()
