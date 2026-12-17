install:
	uv sync

run:
	uv run uvicorn app.main:app --host 0.0.0.0 --port 8000

test:
	uv run pytest -q

smoke:
	uv run python scripts/smoke.py
