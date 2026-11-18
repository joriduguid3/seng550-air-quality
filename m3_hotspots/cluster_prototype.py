"""First hotspot clustering prototype (data foundation phase).

    python -m m3_hotspots.cluster_prototype                 # EPA stations (have coordinates)
    python -m m3_hotspots.cluster_prototype --source beijing  # no coordinates: K-Means on pollution only
    python -m m3_hotspots.cluster_prototype --eps-km 75 --min-samples 3 --k 5

Input: view v_station_exceedance (one row per station: share of valid days above the threshold in
table analysis_params, mean PM2.5, 98th percentile, coordinates).
  1. Recurring hotspots = stations with share_exceed >= hotspot_min_share (rule lives in the database).
  2. DBSCAN with the haversine (great-circle) distance groups hotspot stations that lie within
     --eps-km of each other into spatial hotspot regions; isolated ones are labelled noise (-1).
  3. K-Means on standardized [mean PM2.5, share_exceed, p98 (+ lat, lon)] for ALL stations, as the
     baseline the report compares DBSCAN against. Silhouette and Davies-Bouldin are printed.
Outputs: results/hotspot_stations.csv, results/cluster_metrics.csv, results/fig_hotspot_map.png,
         and rows in table hotspot_results.
"""
from __future__ import annotations

import argparse

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from sklearn.cluster import DBSCAN, KMeans  # noqa: E402
from sklearn.metrics import davies_bouldin_score, silhouette_score  # noqa: E402
from sklearn.preprocessing import StandardScaler  # noqa: E402

from common.bench import measure  # noqa: E402
from common.db import RESULTS, connect, read_sql  # noqa: E402

EARTH_RADIUS_KM = 6371.0


def cluster_scores(X: np.ndarray, labels: np.ndarray, metric: str = "euclidean") -> dict:
    mask = labels != -1
    k = len(set(labels[mask]))
    if k < 2 or mask.sum() <= k:
        return {"clusters": k, "noise": int((~mask).sum()), "silhouette": np.nan, "davies_bouldin": np.nan}
    return {"clusters": k, "noise": int((~mask).sum()),
            "silhouette": round(float(silhouette_score(X[mask], labels[mask], metric=metric)), 4),
            "davies_bouldin": round(float(davies_bouldin_score(X[mask], labels[mask])), 4)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="epa", choices=["epa", "beijing"])
    ap.add_argument("--eps-km", type=float, default=100.0, help="DBSCAN neighbourhood radius in km")
    ap.add_argument("--min-samples", type=int, default=3, help="DBSCAN minimum stations per region")
    ap.add_argument("--k", type=int, default=4, help="number of K-Means clusters")
    ap.add_argument("--seed", type=int, default=550)
    args = ap.parse_args()

    with measure("cluster_prototype", source=args.source) as m:
        st = read_sql("SELECT * FROM v_station_exceedance WHERE source = %s", (args.source,))
        if st.empty:
            raise SystemExit("No stations with valid days. Load data first (Phase 2).")
        for c in ["share_exceed", "pm25_mean", "pm25_p98_daily", "latitude", "longitude"]:
            st[c] = pd.to_numeric(st[c], errors="coerce")
        has_coords = st["latitude"].notna().all()
        print(f"{len(st)} stations, {int(st['is_recurring_hotspot'].sum())} recurring hotspots "
              f"(rule from table analysis_params)")

        metrics_rows = []
        st["dbscan_label"] = -1
        if has_coords:
            hot = st[st["is_recurring_hotspot"]].copy()
            if len(hot) >= args.min_samples:
                coords = np.radians(hot[["latitude", "longitude"]].to_numpy())
                db = DBSCAN(eps=args.eps_km / EARTH_RADIUS_KM, min_samples=args.min_samples,
                            metric="haversine").fit(coords)
                st.loc[hot.index, "dbscan_label"] = db.labels_
                metrics_rows.append({"method": f"DBSCAN haversine eps={args.eps_km}km min={args.min_samples}",
                                     "stations": len(hot), **cluster_scores(coords, db.labels_, "haversine")})
            else:
                print("Too few hotspot stations for DBSCAN; lower the threshold or hotspot_min_share.")
        else:
            print("No coordinates for this source: skipping spatial DBSCAN.")

        feats = ["pm25_mean", "share_exceed", "pm25_p98_daily"] + (["latitude", "longitude"] if has_coords else [])
        X = StandardScaler().fit_transform(st[feats].fillna(0).to_numpy())
        k = min(args.k, len(st) - 1)
        km = KMeans(n_clusters=k, n_init=10, random_state=args.seed).fit(X)
        st["kmeans_label"] = km.labels_
        metrics_rows.append({"method": f"K-Means k={k} on {'+'.join(feats)}", "stations": len(st),
                             **cluster_scores(X, km.labels_)})

        met = pd.DataFrame(metrics_rows)
        RESULTS.mkdir(parents=True, exist_ok=True)
        met.to_csv(RESULTS / "cluster_metrics.csv", index=False)
        st.to_csv(RESULTS / "hotspot_stations.csv", index=False)
        print("\nCluster quality (Table IV draft):")
        print(met.to_string(index=False))
        print("\nTop 10 stations by share of exceedance days:")
        print(st.nlargest(10, "share_exceed")[["source_code", "station_name", "n_valid_days", "share_exceed",
                                               "pm25_mean", "dbscan_label"]].to_string(index=False))

        with connect() as conn, conn.cursor() as cur:
            run_at = conn.execute("SELECT now()").fetchone()[0]
            cur.executemany(
                "INSERT INTO hotspot_results (run_at, method, station_id, cluster_label, is_hotspot) "
                "VALUES (%s, %s, %s, %s, %s)",
                [(run_at, meth, int(r.station_id), int(lab), bool(r.is_recurring_hotspot))
                 for r in st.itertuples()
                 for meth, lab in (("dbscan", r.dbscan_label), ("kmeans", r.kmeans_label))])
            conn.commit()

        if has_coords:
            fig, ax = plt.subplots(figsize=(9, 5.5))
            base = st[~st["is_recurring_hotspot"]]
            ax.scatter(base["longitude"], base["latitude"], s=8, c="lightgrey", label="Not a hotspot")
            hot = st[st["is_recurring_hotspot"]]
            sc = ax.scatter(hot["longitude"], hot["latitude"], s=22, c=hot["dbscan_label"], cmap="tab10",
                            edgecolor="black", linewidth=0.3)
            ax.set_xlabel("Longitude")
            ax.set_ylabel("Latitude")
            ax.set_title("Recurring PM2.5 hotspot stations, coloured by DBSCAN region (-1 = isolated)")
            ax.legend(*sc.legend_elements(), title="DBSCAN label", fontsize=7, loc="lower left")
            fig.tight_layout()
            fig.savefig(RESULTS / "fig_hotspot_map.png", dpi=200)
            print("\nSaved results/fig_hotspot_map.png")
        m["rows"] = len(st)


if __name__ == "__main__":
    main()
