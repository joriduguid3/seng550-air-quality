-- =====================================================================
-- Shared SQL views: the hand-off from M1 (data) to M2 (forecasting) and M3 (hotspots).
-- Re-runnable: CREATE OR REPLACE.
-- =====================================================================

-- Hourly rows with station details attached.
CREATE OR REPLACE VIEW v_hourly AS
SELECT s.source, s.source_code, s.name AS station_name, s.latitude, s.longitude, s.region,
       s.utc_offset_hours, m.*,
       ((m.ts_utc AT TIME ZONE 'UTC') + make_interval(hours => COALESCE(s.utc_offset_hours, 0)::int)) AS ts_local  -- local standard time, no time zone
FROM measurements m
JOIN stations s USING (station_id);

-- Example SQL feature view for M2: lags and a 24-row rolling mean via window functions.
-- CAUTION: LAG counts rows, not hours. It equals "1 h / 24 h earlier" only where there are no gaps.
-- The Python baseline re-indexes to a complete hourly grid, which is the safe way.
CREATE OR REPLACE VIEW v_pm25_lags AS
SELECT station_id, ts_utc, pm25,
       LAG(pm25, 1)  OVER w AS pm25_lag1,
       LAG(pm25, 24) OVER w AS pm25_lag24,
       AVG(pm25)     OVER (PARTITION BY station_id ORDER BY ts_utc ROWS BETWEEN 23 PRECEDING AND CURRENT ROW) AS pm25_roll24
FROM measurements
WINDOW w AS (PARTITION BY station_id ORDER BY ts_utc);

-- Daily PM2.5 per station, by the station's LOCAL day, with completeness check.
CREATE OR REPLACE VIEW v_daily_station AS
WITH p AS (SELECT value AS min_hours FROM analysis_params WHERE name = 'min_hours_per_day')
SELECT h.station_id, h.source, h.source_code, h.station_name, h.latitude, h.longitude,
       h.ts_local::date              AS day_local,
       COUNT(h.pm25)                 AS n_hours,
       AVG(h.pm25)                   AS pm25_mean,
       MAX(h.pm25)                   AS pm25_max,
       COUNT(h.pm25) >= (SELECT min_hours FROM p) AS is_valid_day
FROM v_hourly h
GROUP BY h.station_id, h.source, h.source_code, h.station_name, h.latitude, h.longitude, h.ts_local::date;

-- One row per station: how often it exceeds the threshold. Main input for hotspot clustering.
CREATE OR REPLACE VIEW v_station_exceedance AS
WITH t AS (SELECT value AS thr FROM analysis_params WHERE name = 'pm25_daily_threshold'),
     s AS (SELECT value AS share FROM analysis_params WHERE name = 'hotspot_min_share')
SELECT d.station_id, d.source, d.source_code, d.station_name, d.latitude, d.longitude,
       COUNT(*)                                             AS n_valid_days,
       COUNT(*) FILTER (WHERE d.pm25_mean > (SELECT thr FROM t)) AS n_exceed_days,
       ROUND((COUNT(*) FILTER (WHERE d.pm25_mean > (SELECT thr FROM t)))::numeric
             / NULLIF(COUNT(*), 0), 4)                      AS share_exceed,
       ROUND(AVG(d.pm25_mean)::numeric, 2)                  AS pm25_mean,
       ROUND(percentile_cont(0.98) WITHIN GROUP (ORDER BY d.pm25_mean)::numeric, 2) AS pm25_p98_daily,
       ((COUNT(*) FILTER (WHERE d.pm25_mean > (SELECT thr FROM t)))::numeric
             / NULLIF(COUNT(*), 0)) >= (SELECT share FROM s)  AS is_recurring_hotspot
FROM v_daily_station d
WHERE d.is_valid_day
GROUP BY d.station_id, d.source, d.source_code, d.station_name, d.latitude, d.longitude;
