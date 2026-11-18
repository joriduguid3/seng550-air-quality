"""ETL for US EPA AirData pre-generated hourly files (PM2.5 + optional weather), read in chunks.

    # 1 year, the 500 most complete PM2.5 sites (default):
    python -m m1_data_engineering.etl_epa --years 2024
    # 5 years, PM2.5 + temperature + wind:
    python -m m1_data_engineering.etl_epa --years 2020 2021 2022 2023 2024 --params 88101 TEMP WIND
    # small test on one state:
    python -m m1_data_engineering.etl_epa --years 2024 --states Alberta California --max-stations 50

Station selection: the first run counts PM2.5 rows per site in the FIRST year given and keeps the
--max-stations most complete sites. The list is saved to data/processed/epa_selected_sites.csv and
re-used by later runs, so every year/parameter loads the same stations. Use --reselect to redo it.

Transform: timestamps from the "Date GMT"/"Time GMT" columns (already UTC); several instruments
(POCs) at one site and hour are averaged; deg F -> deg C, knots/mph -> m/s; PM2.5 below 0 or
above 1000 ug/m3 -> missing. Loading is idempotent (re-running never duplicates rows).
"""
from __future__ import annotations

import argparse
import time
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from common.bench import measure
from common.db import DATA_PROCESSED, DATA_RAW, connect
from m1_data_engineering.load_utils import copy_and_merge, log_quality, log_run, upsert_stations

SOURCE = "epa"
EPA_DIR = DATA_RAW / "epa"
SELECTED = DATA_PROCESSED / "epa_selected_sites.csv"
CHUNK = 1_000_000
USECOLS = ["State Code", "County Code", "Site Num", "Parameter Code", "Latitude", "Longitude",
           "Date GMT", "Time GMT", "Sample Measurement", "Units of Measure", "State Name"]
DTYPES = {"State Code": str, "County Code": str, "Site Num": str, "Parameter Code": str,
          "Units of Measure": str, "State Name": str}

# EPA parameter code -> our column
PARAM_MAP = {"88101": "pm25", "62101": "temp_c", "61101": "wind_speed_ms", "61103": "wind_speed_ms",
             "61104": "wind_dir_deg", "62201": "rh_pct", "62103": "dewp_c", "64101": "pres_hpa"}


def site_key(df: pd.DataFrame, site_col: str = "Site Num") -> pd.Series:
    return (df["State Code"].str.zfill(2) + "-" + df["County Code"].str.zfill(3) + "-"
            + df[site_col].str.zfill(4))


def open_csv(zip_path: Path, usecols=USECOLS, chunksize=CHUNK):
    zf = zipfile.ZipFile(zip_path)
    name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
    return pd.read_csv(zf.open(name), usecols=usecols, dtype=DTYPES, chunksize=chunksize, low_memory=False)


def convert_units(values: pd.Series, units: pd.Series, column: pd.Series) -> pd.Series:
    v = values.astype(float).copy()
    u = units.fillna("").str.lower()
    f = u.str.contains("fahrenheit")
    v[f] = (v[f] - 32) * 5 / 9
    v[u.str.contains("knot")] *= 0.514444
    v[u.str.contains("miles per hour")] *= 0.44704
    v[u.str.contains("kilometers per hour")] /= 3.6
    v[u.str.contains("inches") & (column == "pres_hpa")] *= 33.8639
    return v


def select_sites(first_year: int, max_stations: int, states: list[str] | None, reselect: bool) -> pd.DataFrame:
    if SELECTED.exists() and not reselect:
        sel = pd.read_csv(SELECTED, dtype={"source_code": str})
        print(f"Re-using {len(sel)} selected sites from {SELECTED.name} (use --reselect to change).")
        return sel
    path = EPA_DIR / f"hourly_88101_{first_year}.zip"
    if not path.exists():
        raise SystemExit(f"{path} not found. Run: python -m m1_data_engineering.download_data --epa-years {first_year}")
    print(f"Selecting sites from {path.name} (counting rows per site) ...")
    parts = []
    cols = ["State Code", "County Code", "Site Num", "Latitude", "Longitude", "State Name", "Sample Measurement"]
    for ch in open_csv(path, usecols=cols):
        if states:
            ch = ch[ch["State Name"].isin(states)]
        ch = ch[ch["Sample Measurement"].notna()]
        ch = ch.assign(source_code=site_key(ch))
        parts.append(ch.groupby("source_code").agg(n_hours=("Sample Measurement", "size"),
                                                    latitude=("Latitude", "first"),
                                                    longitude=("Longitude", "first"),
                                                    region=("State Name", "first")))
    if not parts:
        raise SystemExit("No rows matched. Check --states spelling (e.g. 'California').")
    counts = pd.concat(parts).groupby(level=0).agg(n_hours=("n_hours", "sum"), latitude=("latitude", "first"),
                                                   longitude=("longitude", "first"), region=("region", "first"))
    counts = counts.sort_values(["n_hours"], ascending=False).reset_index()
    if max_stations:
        counts = counts.head(max_stations)
    DATA_PROCESSED.mkdir(parents=True, exist_ok=True)
    counts.to_csv(SELECTED, index=False)
    print(f"Selected {len(counts)} sites (most complete first); saved to {SELECTED}.")
    return counts


def station_table(sel: pd.DataFrame) -> pd.DataFrame:
    st = sel.assign(source=SOURCE, name=None, utc_offset_hours=None)
    meta_path = EPA_DIR / "aqs_sites.zip"
    if meta_path.exists():
        zf = zipfile.ZipFile(meta_path)
        meta = pd.read_csv(zf.open(next(n for n in zf.namelist() if n.lower().endswith(".csv"))),
                           dtype={"State Code": str, "County Code": str, "Site Number": str}, low_memory=False)
        meta["source_code"] = site_key(meta, "Site Number")
        meta = meta.drop_duplicates("source_code").set_index("source_code")
        st["name"] = st["source_code"].map(meta["Local Site Name"])
        st["utc_offset_hours"] = st["source_code"].map(meta["GMT Offset"])
    return st


def load_file(conn, path: Path, sites: set[str]) -> None:
    t0 = time.perf_counter()
    rows_read = rows_kept = merged = 0
    oor = 0
    missing_pm25 = 0
    units_warned: set = set()
    for ch in open_csv(path):
        rows_read += len(ch)
        ch = ch.assign(source_code=site_key(ch))
        ch = ch[ch["source_code"].isin(sites) & ch["Parameter Code"].isin(PARAM_MAP)]
        if ch.empty:
            continue
        col = ch["Parameter Code"].map(PARAM_MAP)
        val = convert_units(ch["Sample Measurement"], ch["Units of Measure"], col)
        pm = col == "pm25"
        bad = pm & ((val < 0) | (val > 1000))
        oor += int(bad.sum())
        missing_pm25 += int((pm & val.isna()).sum())
        val[bad] = np.nan
        for u in ch.loc[col == "temp_c", "Units of Measure"].unique():
            if "fahrenheit" not in str(u).lower() and "celsius" not in str(u).lower() and u not in units_warned:
                print(f"  WARNING: unexpected temperature unit '{u}' - check convert_units()")
                units_warned.add(u)
        ts = pd.to_datetime(ch["Date GMT"] + " " + ch["Time GMT"], format="%Y-%m-%d %H:%M", utc=True)
        long = pd.DataFrame({"source_code": ch["source_code"].values, "ts_utc": ts.values,
                             "col": col.values, "value": val.values})
        # Average across instruments (POCs); wind direction cannot be averaged naively -> take first.
        is_dir = long["col"] == "wind_dir_deg"
        agg = pd.concat([
            long[~is_dir].groupby(["source_code", "ts_utc", "col"])["value"].mean(),
            long[is_dir].groupby(["source_code", "ts_utc", "col"])["value"].first(),
        ])
        wide = agg.unstack("col").reset_index()
        wide["ts_utc"] = pd.to_datetime(wide["ts_utc"], utc=True)
        wide["source"] = SOURCE
        rows_kept += len(wide)
        merged += copy_and_merge(conn, wide)
        conn.commit()
        print(f"  {path.name}: read {rows_read:,} rows, merged {merged:,} station-hours so far", flush=True)
    secs = time.perf_counter() - t0
    log_run(conn, SOURCE, path.name, rows_read, rows_kept, merged, secs)
    if "88101" in path.name:
        log_quality(conn, [(SOURCE, "clean", "pm25", rows_kept, missing_pm25 + oor,
                            round(100 * (missing_pm25 + oor) / rows_kept, 3) if rows_kept else None,
                            oor, 0, f"{path.name}: PM2.5 <0 or >1000 set missing; POCs averaged")])
    conn.commit()
    print(f"  {path.name}: done in {secs:.1f} s")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--years", nargs="+", type=int, required=True)
    ap.add_argument("--params", nargs="+", default=["88101"], help="88101 TEMP WIND RH_DP PRESS")
    ap.add_argument("--max-stations", type=int, default=500, help="0 = all sites")
    ap.add_argument("--states", nargs="*", help="limit to these 'State Name' values")
    ap.add_argument("--reselect", action="store_true", help="recompute the selected site list")
    args = ap.parse_args()

    sel = select_sites(args.years[0], args.max_stations, args.states, args.reselect)
    sites = set(sel["source_code"])
    with measure("etl_epa", source=SOURCE, stations=len(sites), years=len(args.years),
                 params="+".join(args.params)) as m:
        with connect() as conn:
            upsert_stations(conn, station_table(sel))
            conn.commit()
            total = 0
            for year in args.years:
                for p in args.params:
                    path = EPA_DIR / f"hourly_{p}_{year}.zip"
                    if not path.exists():
                        print(f"  MISSING {path.name} - download it first; skipping")
                        continue
                    before = conn.execute("SELECT COALESCE(SUM(rows_merged),0) FROM etl_runs").fetchone()[0]
                    load_file(conn, path, sites)
                    total += conn.execute("SELECT COALESCE(SUM(rows_merged),0) FROM etl_runs").fetchone()[0] - before
        m["rows"] = int(total)
    print("EPA load finished.")


if __name__ == "__main__":
    main()
