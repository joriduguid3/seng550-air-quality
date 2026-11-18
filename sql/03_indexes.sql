-- =====================================================================
-- Extra indexes, created AFTER bulk loading (loading is faster without them).
-- The primary key (station_id, ts_utc) already gives a B-tree index.
-- M1 drops/re-creates these during the Table VI query benchmarks.
-- =====================================================================

-- BRIN: tiny index that stores min/max time per block range. Works well because rows
-- arrive roughly in time order.
CREATE INDEX IF NOT EXISTS measurements_ts_brin ON measurements USING BRIN (ts_utc);

-- B-tree on time alone, for "all stations in a time window" queries (compare with BRIN).
CREATE INDEX IF NOT EXISTS measurements_ts_btree ON measurements (ts_utc);

-- Refresh planner statistics after a big load.
ANALYZE stations;
ANALYZE measurements;
