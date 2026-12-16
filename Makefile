# Everything CI runs, runnable locally. `make check` before a pull request.
# Python tools run through uv (https://docs.astral.sh/uv/); `make setup` once.
FRONTEND := webapp/frontend

.PHONY: setup check lint format typecheck test frontend-check lock

setup:
	uv sync
	cd $(FRONTEND) && npm ci

check: lint typecheck test frontend-check

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .
	cd $(FRONTEND) && npx oxfmt && npx oxlint --type-aware --fix

typecheck:
	uv run ty check

test:
	uv run pytest

frontend-check:
	cd $(FRONTEND) && npm run format:check && npm run typecheck && npm run lint && npm test && npx vite build

# After changing a dependency in webapp/ or recorder/pyproject.toml: relock and
# export the hash-pinned requirements.txt the Docker images install.
lock:
	uv lock
	uv export --frozen --package openring-webapp --no-dev --no-emit-workspace --no-header -o webapp/requirements.txt
	uv export --frozen --package openring-recorder --no-dev --no-emit-workspace --no-header -o recorder/requirements.txt
