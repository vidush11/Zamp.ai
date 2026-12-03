#!/usr/bin/env bash
# One-command local start: venv, deps, database, sample invoices, server on http://localhost:8000
set -e
cd "$(dirname "$0")"
export PATH="/Applications/Postgres.app/Contents/Versions/latest/bin:$PATH"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
psql -h localhost -d postgres -tc "select 1 from pg_database where datname='zamp_ap'" | grep -q 1 || psql -h localhost -d postgres -c "create database zamp_ap"
psql -h localhost -d postgres -tc "select 1 from pg_database where datname='zamp_ap_test'" | grep -q 1 || psql -h localhost -d postgres -c "create database zamp_ap_test"
cd backend
../.venv/bin/python generate_samples.py >/dev/null
echo "Open http://localhost:8000"
exec ../.venv/bin/uvicorn app.main:app --port 8000
