-- =====================================================================
-- SENG 550 Topic 25 - core schema (PostgreSQL 16)
-- Safe to run more than once (IF NOT EXISTS everywhere).
-- To start completely fresh run: python -m m1_data_engineering.init_db --reset
-- =====================================================================

-- 1. Monitoring stations (one row per physical site, from any source)
CREATE TABLE IF NOT EXISTS stations (
    station_id        SERIAL PRIMARY KEY,
    source            TEXT NOT NULL CHECK (source IN ('beijing', 'epa')),
    source_code       TEXT NOT NULL,          -- Beijing: station name; EPA: SS-CCC-NNNN site id
    name              TEXT,
    latitude          DOUBLE PRECISION,       -- NULL for Beijing (not in the dataset)
    longitude         DOUBLE PRECISION,
    region            TEXT,                   -- EPA state name / 'Beijing'
    utc_offset_hours  REAL,                   -- local standard time minus UTC
    UNIQUE (source, source_code)
);

-- 2. Hourly observations: pollutants + weather, one row per station per hour (UTC).
--    Range-partitioned by month so time-window queries touch only the months they need.
CREATE TABLE IF NOT EXISTS measurements (
    station_id     INT         NOT NULL REFERENCES stations (station_id),
    ts_utc         TIMESTAMPTZ NOT NULL,
    pm25           REAL,   -- ug/m3
    pm10           REAL,   -- ug/m3
    so2            REAL,   -- ug/m3 (Beijing)
    no2            REAL,   -- ug/m3 (Beijing)
    co             REAL,   -- ug/m3 (Beijing)
    o3             REAL,   -- ug/m3 (Beijing)
    temp_c         REAL,   -- degrees C
    pres_hpa       REAL,   -- hPa (= millibar)
    dewp_c         REAL,   -- degrees C
    rh_pct         REAL,   -- percent
    rain_mm        REAL,   -- mm in the hour
    wind_dir       TEXT,   -- compass text, e.g. 'NNW' (Beijing)
    wind_dir_deg   REAL,   -- degrees from north
    wind_speed_ms  REAL,   -- m/s
    PRIMARY KEY (station_id, ts_utc)
) PARTITION BY RANGE (ts_utc);

-- Monthly partitions 2013-01 .. 2026-12, plus a DEFAULT partition as a safety net.
DO $$
DECLARE
    d DATE := DATE '2013-01-01';
BEGIN
    WHILE d < DATE '2027-01-01' LOOP
        EXECUTE format(
            'CREATE TABLE IF NOT EXISTS %I PARTITION OF measurements FOR VALUES FROM (%L) TO (%L)',
            'measurements_' || to_char(d, 'YYYY_MM'),
            to_char(d, 'YYYY-MM-DD') || ' 00:00:00+00',
            to_char((d + INTERVAL '1 month')::date, 'YYYY-MM-DD') || ' 00:00:00+00');
        d := (d + INTERVAL '1 month')::date;
    END LOOP;
END $$;
CREATE TABLE IF NOT EXISTS measurements_default PARTITION OF measurements DEFAULT;

-- 3. Staging table for bulk COPY (UNLOGGED = faster, not crash-safe, fine for staging)
CREATE UNLOGGED TABLE IF NOT EXISTS staging_measurements (
    source         TEXT,
    source_code    TEXT,
    ts_utc         TIMESTAMPTZ,
    pm25 REAL, pm10 REAL, so2 REAL, no2 REAL, co REAL, o3 REAL,
    temp_c REAL, pres_hpa REAL, dewp_c REAL, rh_pct REAL, rain_mm REAL,
    wind_dir TEXT, wind_dir_deg REAL, wind_speed_ms REAL
);

-- 4. ETL run log (feeds the ETL time / throughput columns of the scalability tables)
CREATE TABLE IF NOT EXISTS etl_runs (
    run_id            BIGSERIAL PRIMARY KEY,
    run_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    source            TEXT NOT NULL,
    file_name         TEXT,
    rows_read         BIGINT,
    rows_after_clean  BIGINT,
    rows_merged       BIGINT,
    seconds           REAL
);

-- 5. Data-quality log (before/after statistics for Section III.B of the report)
CREATE TABLE IF NOT EXISTS data_quality_log (
    log_id          BIGSERIAL PRIMARY KEY,
    run_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    source          TEXT NOT NULL,
    stage           TEXT NOT NULL CHECK (stage IN ('raw', 'clean')),
    column_name     TEXT NOT NULL,
    n_rows          BIGINT,
    n_missing       BIGINT,
    pct_missing     REAL,
    n_out_of_range  BIGINT,
    n_duplicates    BIGINT,
    notes           TEXT
);

-- 6. Tunable analysis parameters used by the views (change here, not in code)
CREATE TABLE IF NOT EXISTS analysis_params (
    name   TEXT PRIMARY KEY,
    value  DOUBLE PRECISION NOT NULL,
    note   TEXT
);
INSERT INTO analysis_params (name, value, note) VALUES
    ('pm25_daily_threshold', 27,  'ug/m3 daily mean; CAAQS 2020 24-h value used as operational exceedance rule'),
    ('min_hours_per_day',    18,  'a day counts as valid only with >= 18 of 24 hourly values (75%)'),
    ('hotspot_min_share',    0.10,'station is a recurring hotspot if >= 10% of valid days exceed the threshold')
ON CONFLICT (name) DO NOTHING;

-- 7. Hotspot results written by M3's clustering scripts
CREATE TABLE IF NOT EXISTS hotspot_results (
    run_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    method         TEXT NOT NULL,
    station_id     INT  NOT NULL REFERENCES stations (station_id),
    cluster_label  INT,
    is_hotspot     BOOLEAN,
    PRIMARY KEY (run_at, method, station_id)
);
