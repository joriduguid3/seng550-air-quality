# SENG 550 Topic 25: Urban Air Quality Prediction and Pollution Hotspot Analytics

A scalable pipeline: raw air-quality files go through Python ETL into PostgreSQL 16 (partitioned and indexed). SQL views then feed PM2.5 forecasting and hotspot clustering, and a benchmark harness measures each step.

| Folder | Owner | Contents |
| --- | --- | --- |
| `m1_data_engineering/` | M1 | download, schema setup, ETL for Beijing + EPA, data-quality report |
| `m2_forecasting/` | M2 | forecasting (baselines so far) |
| `m3_hotspots/` | M3 | hotspot definition and clustering |
| `m4_scalability/` | M4 | station subsets, benchmark runs |
| `common/` | all | `db.py` (connection), `bench.py` (time + memory measurement) |
| `sql/` | M1 | `01_schema.sql`, `02_views.sql`, `03_indexes.sql` |
| `scripts/check_setup.py` | all | checks that your setup works |

## Data sources
- Chen, S. (2017). *Beijing Multi-Site Air Quality* [Dataset]. UCI Machine Learning Repository. https://doi.org/10.24432/C5RK5G (CC BY 4.0)
- US EPA, Air Quality System Data Mart, AirData pre-generated hourly files, https://aqs.epa.gov/aqsweb/airdata/download_files.html (public domain)

## One-time setup
```bash
cp .env.example .env              # Windows: copy .env.example .env
docker compose up -d              # starts PostgreSQL on localhost:5433
python -m venv .venv              # Windows: py -3.12 -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m scripts.check_setup     # every line should say PASS
```

## Run order (reproduces every number)
Run these from this folder, with the virtual environment active.
```bash
python -m m1_data_engineering.download_data --beijing
python -m m1_data_engineering.download_data --epa-years 2020 2021 2022 2023 2024 --epa-params 88101 TEMP WIND
python -m m1_data_engineering.init_db
python -m m1_data_engineering.etl_beijing
python -m m1_data_engineering.etl_epa --years 2020 2021 2022 2023 2024 --params 88101 TEMP WIND --max-stations 500
python -m m1_data_engineering.init_db --indexes
python -m m1_data_engineering.quality_report
python -m m2_forecasting.baseline_forecast
python -m m3_hotspots.cluster_prototype
python -m m4_scalability.bench_smoke_test
```
Outputs go to `results/`. Random seed: 550 everywhere.

To reset the database: `python -m m1_data_engineering.init_db --reset` (this deletes the loaded data). To delete the Docker volume as well: `docker compose down -v`.

## AI-use note
The starter version of this repository was drafted with AI assistance (Claude, Anthropic). It was then reviewed and tested by the team. Record it in Appendix B of the report.
