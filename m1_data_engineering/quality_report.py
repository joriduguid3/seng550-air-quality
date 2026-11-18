"""Print and save the numbers the report needs from the data foundation phase:
row counts, stations, date ranges, missing-value percentages, storage size, ETL timings.

    python -m m1_data_engineering.quality_report

Outputs (folder results/): dataset_summary.csv, missing_by_column.csv, data_quality_log.csv, etl_runs.csv
"""
from __future__ import annotations

import pandas as pd

from common.db import RESULTS, read_sql

VALUE_COLS = ["pm25", "pm10", "so2", "no2", "co", "o3", "temp_c", "pres_hpa", "dewp_c", "rh_pct",
              "rain_mm", "wind_dir_deg", "wind_speed_ms"]


def main() -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    pd.set_option("display.width", 160)

    summary = read_sql("""
        SELECT s.source,
               COUNT(DISTINCT m.station_id)           AS stations,
               COUNT(*)                               AS station_hours,
               MIN(m.ts_utc)                          AS first_utc,
               MAX(m.ts_utc)                          AS last_utc
        FROM measurements m JOIN stations s USING (station_id)
        GROUP BY s.source ORDER BY s.source""")
    print("\n=== Dataset summary (Table II) ===")
    print(summary.to_string(index=False))
    summary.to_csv(RESULTS / "dataset_summary.csv", index=False)

    pct = ", ".join(f"ROUND(100.0 * (COUNT(*) - COUNT({c})) / COUNT(*), 2) AS {c}" for c in VALUE_COLS)
    missing = read_sql(f"""SELECT s.source, {pct}
                           FROM measurements m JOIN stations s USING (station_id) GROUP BY s.source""")
    missing = missing.set_index("source").T
    missing.index.name = "column (% missing)"
    print("\n=== Missing values after cleaning, % of station-hours (Veracity) ===")
    print(missing.to_string())
    missing.to_csv(RESULTS / "missing_by_column.csv")

    size = read_sql("""SELECT pg_size_pretty(SUM(pg_total_relation_size(inhrelid))) AS measurements_size,
                              SUM(pg_total_relation_size(inhrelid)) AS bytes
                       FROM pg_inherits WHERE inhparent = 'measurements'::regclass""")
    print(f"\n=== Storage: measurements incl. indexes = {size.iloc[0, 0]} (Volume) ===")

    dq = read_sql("SELECT * FROM data_quality_log ORDER BY log_id")
    dq.to_csv(RESULTS / "data_quality_log.csv", index=False)
    runs = read_sql("SELECT * FROM etl_runs ORDER BY run_id")
    runs.to_csv(RESULTS / "etl_runs.csv", index=False)
    if not runs.empty:
        runs["rows_per_sec"] = (runs["rows_merged"] / runs["seconds"]).round(0)
        print("\n=== ETL runs (time and throughput) ===")
        print(runs[["source", "file_name", "rows_read", "rows_merged", "seconds", "rows_per_sec"]].to_string(index=False))
    print(f"\nSaved CSVs to {RESULTS}")


if __name__ == "__main__":
    main()
