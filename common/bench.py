"""Tiny benchmarking helper used by every member: wall-clock time and peak process memory (RSS).

Peak RSS is sampled every 50 ms by a background thread (cheap). Python's tracemalloc gives exact
Python-object peaks but slows pandas code about 4x, so it is OFF unless you pass trace_python=True.

Usage:
    from common.bench import measure
    with measure("etl_beijing", stations=12, years=4) as m:
        ... work ...
        m["rows"] = 420768          # optional extra fields, e.g. for throughput
Each run appends one row to results/benchmarks.csv.
"""
from __future__ import annotations

import csv
import threading
import time
import tracemalloc
from contextlib import contextmanager
from datetime import datetime, timezone

import psutil

from common.db import RESULTS


class _PeakRSS(threading.Thread):
    def __init__(self, interval: float = 0.05):
        super().__init__(daemon=True)
        self.proc, self.interval, self.peak = psutil.Process(), interval, 0
        self._stop_evt = threading.Event()

    def run(self):
        while not self._stop_evt.is_set():
            self.peak = max(self.peak, self.proc.memory_info().rss)
            self._stop_evt.wait(self.interval)

    def stop(self) -> int:
        self._stop_evt.set()
        self.join()
        return max(self.peak, self.proc.memory_info().rss)


@contextmanager
def measure(label: str, trace_python: bool = False, **tags):
    RESULTS.mkdir(parents=True, exist_ok=True)
    record: dict = {"label": label, **tags}
    sampler = _PeakRSS()
    sampler.start()
    if trace_python:
        tracemalloc.start()
    t0 = time.perf_counter()
    try:
        yield record
    finally:
        elapsed = time.perf_counter() - t0
        peak_rss = sampler.stop()
        if trace_python:
            record["peak_python_mb"] = round(tracemalloc.get_traced_memory()[1] / 1e6, 2)
            tracemalloc.stop()
        record.update(
            timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            seconds=round(elapsed, 4),
            peak_rss_mb=round(peak_rss / 1e6, 2),
        )
        if record.get("rows"):
            record["rows_per_sec"] = round(record["rows"] / elapsed, 1) if elapsed else None
        out = RESULTS / "benchmarks.csv"
        new_file = not out.exists()
        # Keep a stable column order; extra tags go at the end.
        fields = ["timestamp", "label", "seconds", "peak_rss_mb", "rows", "rows_per_sec"]
        fields += [k for k in record if k not in fields]
        if not new_file:
            with out.open(newline="") as f:
                existing = next(csv.reader(f), [])
            fields = existing + [k for k in fields if k not in existing]
            if fields != existing:  # new column appeared: rewrite header
                rows = list(csv.DictReader(out.open(newline="")))
                with out.open("w", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=fields)
                    w.writeheader()
                    w.writerows(rows)
        with out.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            if new_file:
                w.writeheader()
            w.writerow(record)
        print(f"[bench] {label}: {record['seconds']} s, peak memory {record['peak_rss_mb']} MB")
