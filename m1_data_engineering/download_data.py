"""Download the raw datasets into data/raw/. Files that already exist are skipped.

    python -m m1_data_engineering.download_data --beijing
    python -m m1_data_engineering.download_data --epa-years 2024
    python -m m1_data_engineering.download_data --epa-years 2020 2021 2022 2023 2024 --epa-params 88101 TEMP WIND

If a download fails (network, firewall), download the same URL in your browser and save it
with the file name printed below into the folder printed below.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import requests

from common.db import DATA_RAW

BEIJING_URL = "https://archive.ics.uci.edu/static/public/501/beijing+multi+site+air+quality+data.zip"
EPA_BASE = "https://aqs.epa.gov/aqsweb/airdata/"
HEADERS = {"User-Agent": "SENG550-student-project (University of Calgary)"}


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        print(f"  already have {dest.relative_to(DATA_RAW.parent.parent)} - skipping")
        return
    print(f"  downloading {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with requests.get(url, stream=True, timeout=120, headers=HEADERS) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length", 0))
            done = 0
            with tmp.open("wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        print(f"\r    {done / 1e6:7.1f} / {total / 1e6:.1f} MB", end="", flush=True)
        print()
        tmp.rename(dest)
    except Exception as exc:  # show a beginner-friendly message
        if tmp.exists():
            tmp.unlink()
        print(f"\n  FAILED: {exc}\n  Manual fix: open {url} in a browser and save it as:\n    {dest}")
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--beijing", action="store_true", help="download the UCI Beijing Multi-Site dataset (7.8 MB)")
    ap.add_argument("--epa-years", nargs="*", type=int, default=[], help="EPA years, e.g. 2020 2021")
    ap.add_argument("--epa-params", nargs="*", default=["88101"],
                    help="EPA hourly file codes: 88101 (PM2.5), TEMP, WIND, RH_DP, PRESS")
    args = ap.parse_args()

    if not args.beijing and not args.epa_years:
        ap.print_help()
        return

    if args.beijing:
        print("UCI Beijing Multi-Site Air Quality:")
        download(BEIJING_URL, DATA_RAW / "beijing.zip")

    if args.epa_years:
        print("US EPA AirData pre-generated hourly files:")
        download(EPA_BASE + "aqs_sites.zip", DATA_RAW / "epa" / "aqs_sites.zip")
        for year in args.epa_years:
            for p in args.epa_params:
                name = f"hourly_{p}_{year}.zip"
                download(EPA_BASE + name, DATA_RAW / "epa" / name)
    print("Done.")


if __name__ == "__main__":
    main()
