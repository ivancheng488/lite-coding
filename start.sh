#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
if [ ! -f .venv/.dependencies ] || [ requirements.txt -nt .venv/.dependencies ]; then
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/.dependencies
fi
if [ ! -d frontend/node_modules ] || [ frontend/package-lock.json -nt frontend/node_modules/.package-lock.json ]; then
  npm ci --prefix frontend
fi
npm run build --prefix frontend
exec .venv/bin/python -m uvicorn backend.main:create_app --factory --host 127.0.0.1 --port 8765
