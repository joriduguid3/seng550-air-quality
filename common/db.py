"""Shared database helpers. Every script connects through here so settings live in one place (.env)."""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA_RAW = ROOT / "data" / "raw"
DATA_PROCESSED = ROOT / "data" / "processed"
RESULTS = ROOT / "results"
SQL_DIR = ROOT / "sql"

load_dotenv(ROOT / ".env")


def connect(autocommit: bool = False) -> psycopg.Connection:
    """Open a connection using the values in .env (with safe defaults)."""
    return psycopg.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5433")),
        user=os.getenv("DB_USER", "aq"),
        password=os.getenv("DB_PASSWORD", "aq_password"),
        dbname=os.getenv("DB_NAME", "airquality"),
        autocommit=autocommit,
        options="-c timezone=UTC",  # show and interpret timestamps in UTC everywhere
    )


def run_sql_file(path: Path) -> None:
    """Execute a whole .sql file (several statements) in one go."""
    sql = Path(path).read_text(encoding="utf-8")
    with connect(autocommit=True) as conn:
        conn.execute(sql)


def read_sql(query: str, params: tuple | dict | None = None) -> pd.DataFrame:
    """Run a SELECT and return a pandas DataFrame."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        cols = [d.name for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)
