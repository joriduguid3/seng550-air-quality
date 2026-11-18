"""M4 data-foundation deliverables: (1) fixed, nested station subsets for the scaling runs,
(2) a smoke test of the benchmark tools on one query.

    python -m m4_scalability.bench_smoke_test
    python -m m4_scalability.bench_smoke_test --sizes 10 50 100 500 --seed 550

(1) Writes results/station_subsets.json: lists of EPA station_ids for each size. Subsets are NESTED
    (the 10 are inside the 50, the 50 inside the 100 ...) so growth is the only thing that changes.
(2) Runs "Q1: monthly mean PM2.5 per station" with EXPLAIN (ANALYZE, BUFFERS) for every subset and
    records the latency with common.bench.measure -> results/benchmarks.csv.
"""
from __future__ import annotations

import argparse
import json
import re

import numpy as np

from common.bench import measure
from common.db import RESULTS, connect, read_sql

Q1 = """
SELECT station_id, date_trunc('month', ts_utc) AS month, AVG(pm25) AS pm25_mean
FROM measurements
WHERE station_id = ANY(%s)
GROUP BY station_id, date_trunc('month', ts_utc)
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sizes", nargs="+", type=int, default=[10, 50, 100, 500])
    ap.add_argument("--seed", type=int, default=550)
    args = ap.parse_args()

    ids = read_sql("SELECT station_id FROM stations WHERE source = 'epa' ORDER BY station_id")["station_id"].tolist()
    if not ids:
        raise SystemExit("No EPA stations loaded yet - run etl_epa first.")
    rng = np.random.default_rng(args.seed)
    order = [int(i) for i in rng.permutation(ids)]
    subsets = {str(n): sorted(order[:n]) for n in args.sizes if n <= len(order)}
    skipped = [n for n in args.sizes if n > len(order)]
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "station_subsets.json").write_text(json.dumps({"seed": args.seed, "subsets": subsets}, indent=1))
    print(f"{len(ids)} EPA stations available. Saved subsets {list(subsets)} to results/station_subsets.json"
          + (f" (skipped {skipped}: not enough stations loaded)" if skipped else ""))

    with connect() as conn:
        for n, sids in subsets.items():
            with measure("Q1_monthly_mean", stations=int(n)) as m:
                plan = conn.execute("EXPLAIN (ANALYZE, BUFFERS) " + Q1, (sids,)).fetchall()
                text = "\n".join(r[0] for r in plan)
                exec_ms = float(re.search(r"Execution Time: ([\d.]+) ms", text).group(1))
                m["db_execution_ms"] = exec_ms
            print(f"  {n:>4} stations: PostgreSQL execution time {exec_ms:.1f} ms")
    print("Benchmark tools work. Full scaling experiments come in the core analytics phase.")


if __name__ == "__main__":
    main()
