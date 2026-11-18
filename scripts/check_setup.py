"""Phase 1 self-check. Run from the repo folder with the virtual environment active:

    python -m scripts.check_setup

Prints PASS/FAIL for Python version, packages, the .env file and the database connection.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ok = True


def report(name: str, passed: bool, hint: str = "") -> None:
    global ok
    ok &= passed
    print(f"[{'PASS' if passed else 'FAIL'}] {name}" + ("" if passed or not hint else f"\n       -> {hint}"))


report(f"Python {sys.version.split()[0]} (need 3.11 or newer)", sys.version_info >= (3, 11),
       "Install Python 3.12 from python.org and recreate the .venv")
report("running inside the project virtual environment", sys.prefix != sys.base_prefix,
       "Activate it first: Windows .venv\\Scripts\\activate   macOS/Linux source .venv/bin/activate")

for pkg in ["pandas", "numpy", "psycopg", "dotenv", "requests", "sklearn", "xgboost", "statsmodels",
            "matplotlib", "psutil"]:
    try:
        mod = importlib.import_module(pkg)
        report(f"package {pkg} {getattr(mod, '__version__', '')}", True)
    except Exception as exc:  # noqa: BLE001
        report(f"package {pkg}", False, f"pip install -r requirements.txt   ({exc})")

report(".env file exists", (ROOT / ".env").exists(), "Copy .env.example to .env")

try:
    from common.db import connect
    with connect() as conn:
        version = conn.execute("SHOW server_version").fetchone()[0]
    report(f"database connection (PostgreSQL {version})", True)
except Exception as exc:  # noqa: BLE001
    report("database connection", False,
           f"Is Docker Desktop running and did you run 'docker compose up -d'?  ({str(exc).splitlines()[0]})")

print("\nAll checks passed - setup is complete." if ok else "\nFix the FAIL lines above, then run this again.")
sys.exit(0 if ok else 1)
