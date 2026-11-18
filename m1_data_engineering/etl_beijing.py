"""ETL for the UCI Beijing Multi-Site Air Quality dataset (12 stations, hourly, 2013-03 to 2017-02).

    python -m m1_data_engineering.etl_beijing                    # uses data/raw/beijing.zip
    python -m m1_data_engineering.etl_beijing --zip path/to/file.zip

Extract : read every PRSA_Data_<Station>_*.csv inside the ZIP (handles the ZIP-inside-a-ZIP layout).
Transform: local Beijing time (UTC+8, no daylight saving) -> UTC; rename columns; negative or
           impossible values -> missing; wind direction text -> degrees; drop duplicate hours.
Load    : stations upsert, then COPY + merge into measurements (idempotent: safe to re-run).
"""
from __future__ import annotations

import argparse
import io
import time
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from common.bench import measure
from common.db import DATA_RAW, connect
from m1_data_engineering.load_utils import (copy_and_merge, log_quality, log_run, quality_rows,
                                            upsert_stations)

SOURCE = "beijing"
RENAME = {"PM2.5": "pm25", "PM10": "pm10", "SO2": "so2", "NO2": "no2", "CO": "co", "O3": "o3",
          "TEMP": "temp_c", "PRES": "pres_hpa", "DEWP": "dewp_c", "RAIN": "rain_mm",
          "wd": "wind_dir", "WSPM": "wind_speed_ms", "station": "source_code"}
NUMERIC = ["pm25", "pm10", "so2", "no2", "co", "o3", "temp_c", "pres_hpa", "dewp_c", "rain_mm", "wind_speed_ms"]
# Plausibility limits (documented in the report). Outside -> set to missing.
LIMITS = {"pm25": (0, 1500), "pm10": (0, 3000), "so2": (0, 1000), "no2": (0, 1000), "co": (0, 20000),
          "o3": (0, 1500), "temp_c": (-40, 50), "pres_hpa": (950, 1060), "dewp_c": (-50, 40),
          "rain_mm": (0, 200), "wind_speed_ms": (0, 60)}
COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
COMPASS_DEG = {d: i * 22.5 for i, d in enumerate(COMPASS)}


def iter_csvs(zip_bytes: bytes):
    """Yield (name, bytes) for every PRSA_Data_*.csv, descending into nested ZIPs."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            base = Path(info.filename).name
            if base.lower().endswith(".zip"):
                yield from iter_csvs(zf.read(info))
            elif base.startswith("PRSA_Data_") and base.lower().endswith(".csv"):
                yield base, zf.read(info)


def extract(zip_path: Path) -> pd.DataFrame:
    frames = []
    for name, data in iter_csvs(zip_path.read_bytes()):
        frames.append(pd.read_csv(io.BytesIO(data), na_values=["NA", ""]))
        print(f"  read {name}: {len(frames[-1]):,} rows")
    if not frames:
        raise SystemExit(f"No PRSA_Data_*.csv files found inside {zip_path}")
    return pd.concat(frames, ignore_index=True)


def transform(raw: pd.DataFrame) -> tuple[pd.DataFrame, dict, int]:
    df = raw.rename(columns=RENAME)
    local = pd.to_datetime(df[["year", "month", "day", "hour"]])
    # China Standard Time is a fixed UTC+8 with no daylight saving, so subtract 8 hours.
    df["ts_utc"] = (local - pd.Timedelta(hours=8)).dt.tz_localize("UTC")
    df["source"] = SOURCE
    out_of_range = {}
    for c in NUMERIC:
        df[c] = pd.to_numeric(df[c], errors="coerce")
        lo, hi = LIMITS[c]
        bad = df[c].notna() & ((df[c] < lo) | (df[c] > hi))
        out_of_range[c] = int(bad.sum())
        df.loc[bad, c] = np.nan
    df["wind_dir_deg"] = df["wind_dir"].map(COMPASS_DEG)
    before = len(df)
    df = df.drop_duplicates(subset=["source_code", "ts_utc"], keep="first")
    n_dupes = before - len(df)
    keep = ["source", "source_code", "ts_utc"] + NUMERIC + ["wind_dir", "wind_dir_deg"]
    return df[keep].sort_values(["source_code", "ts_utc"]), out_of_range, n_dupes


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--zip", type=Path, default=DATA_RAW / "beijing.zip")
    args = ap.parse_args()
    if not args.zip.exists():
        raise SystemExit(f"{args.zip} not found. Run: python -m m1_data_engineering.download_data --beijing")

    with measure("etl_beijing", source=SOURCE) as m:
        t0 = time.perf_counter()
        print("Extract ...")
        raw = extract(args.zip)
        raw_q = raw.rename(columns=RENAME)
        print("Transform ...")
        clean, oor, n_dupes = transform(raw)

        stations = pd.DataFrame({"source_code": sorted(clean["source_code"].unique())})
        stations = stations.assign(source=SOURCE, name=stations["source_code"], latitude=None,
                                   longitude=None, region="Beijing", utc_offset_hours=8.0)
        print(f"Load {len(clean):,} rows for {len(stations)} stations ...")
        with connect() as conn:
            upsert_stations(conn, stations)
            merged = copy_and_merge(conn, clean)
            cols = NUMERIC + ["wind_dir"]
            log_quality(conn, quality_rows(raw_q, SOURCE, "raw", cols, notes=args.zip.name))
            log_quality(conn, quality_rows(clean, SOURCE, "clean", cols, out_of_range=oor,
                                           n_duplicates=n_dupes, notes="after range checks + dedupe"))
            log_run(conn, SOURCE, args.zip.name, len(raw), len(clean), merged, time.perf_counter() - t0)
            conn.commit()
        m["rows"] = len(clean)
        m["stations"] = len(stations)
    print(f"Done: {merged:,} rows merged into measurements. Duplicates removed: {n_dupes}. "
          f"Out-of-range values set to missing: {sum(oor.values())}.")


if __name__ == "__main__":
    main()
