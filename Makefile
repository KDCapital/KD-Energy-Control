.PHONY: install test lint type check run docker ha-app clean

install:
	uv sync --extra dev

test:
	uv run pytest -q

lint:
	uv run ruff check hems tests

type:
	uv run mypy hems

check: lint type test

run:
	HEMS_DATA_DIR=./data/dev uv run hems

docker:
	docker compose up -d --build

ha-app:
	scripts/stage_ha_app.sh dist/kd_energy_control

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache dist
