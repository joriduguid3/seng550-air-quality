"""First baseline forecasts for PM2.5 (data foundation phase). These are the numbers every later
model (Random Forest, XGBoost, SARIMAX) must beat.

    python -m m2_forecasting.baseline_forecast                       # Beijing, all 12 stations
    python -m m2_forecasting.baseline_forecast --source epa --max-stations 50

Baselines, for horizons h = 1, 6, 24 hours ahead:
  persistence    : forecast(t+h) = pm25(t)
  seasonal_naive : forecast(t+h) = pm25 at the same hour on the most recent day available at time t
                   (identical to persistence when h = 24)
  climatology    : forecast(t+h) = training-period mean for that station and local hour of day
Split is by time, never random: training < --train-end, test >= --test-start.
Outputs: results/forecast_baselines.csv, results/forecast_baselines_by_station.csv,
         results/fig_baseline_forecast.png
"""
from __future__ import annotations

import argparse
import math

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from common.bench import measure  # noqa: E402
from common.db import RESULTS, read_sql  # noqa: E402

HORIZONS = [1, 6, 24]


def load(source: str, max_stations: int | None) -> pd.DataFrame:
    df = read_sql("""SELECT station_id, source_code, ts_utc, ts_local, pm25
                     FROM v_hourly WHERE source = %s ORDER BY station_id, ts_utc""", (source,))
    if df.empty:
        raise SystemExit(f"No rows for source '{source}'. Load the data first (Phase 2 steps).")
    if max_stations:
        keep = df.groupby("station_id")["pm25"].count().nlargest(max_stations).index
        df = df[df["station_id"].isin(keep)]
    df["ts_utc"] = pd.to_datetime(df["ts_utc"], utc=True)
    df["ts_local"] = pd.to_datetime(df["ts_local"])
    df["pm25"] = df["pm25"].astype(float)
    return df


def forecasts_for_station(g: pd.DataFrame, train_end: pd.Timestamp) -> pd.DataFrame:
    """Return one row per (forecast origin t, horizon h) with actual and baseline forecasts."""
    s = g.set_index("ts_local")["pm25"].sort_index()
    s = s[~s.index.duplicated()]
    s = s.asfreq("h")  # complete hourly grid: gaps become NaN, so shifts are true hour shifts
    clim = s[s.index < train_end].groupby(s[s.index < train_end].index.hour).mean()
    out = []
    for h in HORIZONS:
        target = s.shift(-h)  # value h hours after origin t
        lag = 24 * math.ceil(h / 24)
        seasonal = s.shift(lag - h)  # same hour, most recent day known at t
        frame = pd.DataFrame({
            "origin": s.index, "valid_time": s.index + pd.Timedelta(hours=h), "horizon_h": h,
            "actual": target.values, "persistence": s.values, "seasonal_naive": seasonal.values,
        })
        frame["climatology"] = frame["valid_time"].dt.hour.map(clim).values
        out.append(frame)
    res = pd.concat(out, ignore_index=True)
    res["station_id"] = g["station_id"].iloc[0]
    res["source_code"] = g["source_code"].iloc[0]
    return res


def metrics(y: np.ndarray, yhat: np.ndarray) -> dict:
    ok = ~(np.isnan(y) | np.isnan(yhat))
    y, yhat = y[ok], yhat[ok]
    err = yhat - y
    ss_res, ss_tot = float((err ** 2).sum()), float(((y - y.mean()) ** 2).sum())
    return {"n": int(ok.sum()), "MAE": float(np.abs(err).mean()), "RMSE": float(np.sqrt((err ** 2).mean())),
            "R2": 1 - ss_res / ss_tot if ss_tot else float("nan")}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="beijing", choices=["beijing", "epa"])
    ap.add_argument("--max-stations", type=int, default=None)
    ap.add_argument("--train-end", default=None, help="local date, default 2016-03-01 for Beijing, else 70%% point")
    ap.add_argument("--test-start", default=None, help="local date, default 2016-09-01 for Beijing, else 85%% point")
    args = ap.parse_args()

    with measure("baseline_forecast", source=args.source) as m:
        df = load(args.source, args.max_stations)
        t_min, t_max = df["ts_local"].min(), df["ts_local"].max()
        default_train = "2016-03-01" if args.source == "beijing" else t_min + 0.70 * (t_max - t_min)
        default_test = "2016-09-01" if args.source == "beijing" else t_min + 0.85 * (t_max - t_min)
        train_end = pd.Timestamp(args.train_end or default_train)
        test_start = pd.Timestamp(args.test_start or default_test)
        print(f"{df['station_id'].nunique()} stations, {len(df):,} rows; train < {train_end:%Y-%m-%d}, "
              f"test >= {test_start:%Y-%m-%d}")

        allf = pd.concat([forecasts_for_station(g, train_end) for _, g in df.groupby("station_id")],
                         ignore_index=True)
        test = allf[allf["origin"] >= test_start]

        rows, by_station = [], []
        for h, gh in test.groupby("horizon_h"):
            for model in ["persistence", "seasonal_naive", "climatology"]:
                rows.append({"horizon_h": h, "model": model, **metrics(gh["actual"].values, gh[model].values)})
                for sc, gs in gh.groupby("source_code"):
                    by_station.append({"horizon_h": h, "model": model, "station": sc,
                                       **metrics(gs["actual"].values, gs[model].values)})
        res = pd.DataFrame(rows).round(3)
        RESULTS.mkdir(parents=True, exist_ok=True)
        res.to_csv(RESULTS / "forecast_baselines.csv", index=False)
        pd.DataFrame(by_station).round(3).to_csv(RESULTS / "forecast_baselines_by_station.csv", index=False)
        print("\nTest-set accuracy, all stations pooled (PM2.5, ug/m3):")
        print(res.to_string(index=False))

        # Figure: two weeks of the test period at the first station, 24 h ahead.
        sc = sorted(test["source_code"].unique())[0]
        w = test[(test["source_code"] == sc) & (test["horizon_h"] == 24)].sort_values("valid_time")
        w = w[w["valid_time"] < w["valid_time"].min() + pd.Timedelta(days=14)]
        fig, ax = plt.subplots(figsize=(10, 3.5))
        ax.plot(w["valid_time"], w["actual"], label="Observed", lw=1.6, color="black")
        ax.plot(w["valid_time"], w["persistence"], label="Persistence (24 h ahead)", lw=1)
        ax.plot(w["valid_time"], w["climatology"], label="Climatology", lw=1)
        ax.set_ylabel("PM2.5 (ug/m3)")
        ax.set_xlabel("Local time")
        ax.set_title(f"Baseline 24 h-ahead forecasts, station {sc}")
        ax.legend(loc="upper right", fontsize=8)
        fig.tight_layout()
        fig.savefig(RESULTS / "fig_baseline_forecast.png", dpi=200)
        m["rows"] = len(df)
    print(f"\nSaved results/forecast_baselines.csv and results/fig_baseline_forecast.png")


if __name__ == "__main__":
    main()
