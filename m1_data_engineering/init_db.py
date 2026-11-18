"""Create (or reset) the database objects.

    python -m m1_data_engineering.init_db            # create tables + views (safe to repeat)
    python -m m1_data_engineering.init_db --reset    # DROP everything first, then create
    python -m m1_data_engineering.init_db --indexes  # add BRIN/B-tree indexes (run after loading)
"""
from __future__ import annotations

import argparse

from common.db import SQL_DIR, connect, run_sql_file

DROP_SQL = """
DROP VIEW IF EXISTS v_station_exceedance, v_daily_station, v_pm25_lags, v_hourly CASCADE;
DROP TABLE IF EXISTS hotspot_results, measurements, staging_measurements, etl_runs,
                     data_quality_log, analysis_params, stations CASCADE;
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reset", action="store_true", help="drop all project tables first (DELETES DATA)")
    ap.add_argument("--indexes", action="store_true", help="create the extra indexes in sql/03_indexes.sql")
    args = ap.parse_args()

    if args.reset:
        with connect(autocommit=True) as conn:
            conn.execute(DROP_SQL)
        print("Dropped existing project tables and views.")

    if args.indexes:
        run_sql_file(SQL_DIR / "03_indexes.sql")
        print("Created indexes and refreshed statistics (sql/03_indexes.sql).")
        return

    run_sql_file(SQL_DIR / "01_schema.sql")
    print("Schema ready (sql/01_schema.sql).")
    run_sql_file(SQL_DIR / "02_views.sql")
    print("Views ready (sql/02_views.sql).")

    with connect() as conn:
        n_parts = conn.execute(
            "SELECT count(*) FROM pg_inherits WHERE inhparent = 'measurements'::regclass"
        ).fetchone()[0]
    print(f"measurements has {n_parts} partitions.")


if __name__ == "__main__":
    main()
