"""Shared loading code: upsert stations, bulk-COPY a DataFrame into staging, merge into measurements,
and write data-quality / ETL-run log rows."""
from __future__ import annotations

import io

import pandas as pd
import psycopg

VALUE_COLS = ["pm25", "pm10", "so2", "no2", "co", "o3", "temp_c", "pres_hpa", "dewp_c",
              "rh_pct", "rain_mm", "wind_dir", "wind_dir_deg", "wind_speed_ms"]
STAGING_COLS = ["source", "source_code", "ts_utc"] + VALUE_COLS

# Merge staging -> measurements. GROUP BY removes duplicates inside a batch (e.g. EPA has several
# instruments "POC" per site). ON CONFLICT keeps re-runs idempotent and lets later files (e.g. EPA
# temperature) fill columns of rows that an earlier file (PM2.5) created.
MERGE_SQL = f"""
INSERT INTO measurements (station_id, ts_utc, {", ".join(VALUE_COLS)})
SELECT s.station_id, st.ts_utc,
       {", ".join(f"MAX(st.{c})" if c == "wind_dir" else f"AVG(st.{c})" for c in VALUE_COLS)}
FROM staging_measurements st
JOIN stations s ON s.source = st.source AND s.source_code = st.source_code
GROUP BY s.station_id, st.ts_utc
ON CONFLICT (station_id, ts_utc) DO UPDATE SET
    {", ".join(f"{c} = COALESCE(EXCLUDED.{c}, measurements.{c})" for c in VALUE_COLS)}
"""


def upsert_stations(conn: psycopg.Connection, stations: pd.DataFrame) -> None:
    """stations needs columns: source, source_code, name, latitude, longitude, region, utc_offset_hours."""
    rows = stations[["source", "source_code", "name", "latitude", "longitude", "region",
                     "utc_offset_hours"]].astype(object).where(stations.notna(), None).values.tolist()
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO stations (source, source_code, name, latitude, longitude, region, utc_offset_hours)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (source, source_code) DO UPDATE SET
                   name = COALESCE(EXCLUDED.name, stations.name),
                   latitude = COALESCE(EXCLUDED.latitude, stations.latitude),
                   longitude = COALESCE(EXCLUDED.longitude, stations.longitude),
                   region = COALESCE(EXCLUDED.region, stations.region),
                   utc_offset_hours = COALESCE(EXCLUDED.utc_offset_hours, stations.utc_offset_hours)""",
            rows,
        )


def copy_and_merge(conn: psycopg.Connection, df: pd.DataFrame) -> int:
    """COPY df (any subset of STAGING_COLS) into staging, merge into measurements, return rows merged."""
    if df.empty:
        return 0
    df = df.reindex(columns=STAGING_COLS)
    # CSV text is the fastest way to stream rows into COPY; empty fields become NULL.
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=False, na_rep="")
    buf.seek(0)
    with conn.cursor() as cur:
        cur.execute("TRUNCATE staging_measurements")
        with cur.copy(f"COPY staging_measurements ({', '.join(STAGING_COLS)}) FROM STDIN WITH (FORMAT csv)") as cp:
            while data := buf.read(1 << 20):
                cp.write(data)
        cur.execute(MERGE_SQL)
        merged = cur.rowcount
        cur.execute("TRUNCATE staging_measurements")
    return merged


def quality_rows(df: pd.DataFrame, source: str, stage: str, columns: list[str],
                 out_of_range: dict[str, int] | None = None, n_duplicates: int = 0,
                 notes: str = "") -> list[tuple]:
    n = len(df)
    out = []
    for c in columns:
        if c not in df.columns:
            continue
        miss = int(df[c].isna().sum())
        out.append((source, stage, c, n, miss, round(100 * miss / n, 3) if n else None,
                    (out_of_range or {}).get(c, 0), n_duplicates, notes))
    return out


def log_quality(conn: psycopg.Connection, rows: list[tuple]) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO data_quality_log (source, stage, column_name, n_rows, n_missing, pct_missing,
                                             n_out_of_range, n_duplicates, notes)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""", rows)


def log_run(conn: psycopg.Connection, source: str, file_name: str, rows_read: int,
            rows_after_clean: int, rows_merged: int, seconds: float) -> None:
    conn.execute(
        """INSERT INTO etl_runs (source, file_name, rows_read, rows_after_clean, rows_merged, seconds)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (source, file_name, rows_read, rows_after_clean, rows_merged, round(seconds, 3)))
