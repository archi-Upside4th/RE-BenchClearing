.PHONY: install lint format test clean sync-evmbench docker-runner docker-squid docker-chain docker-all

install:
	uv sync --all-extras

lint:
	uv run ruff check bench_clear tests
	uv run ruff format --check bench_clear tests

format:
	uv run ruff format bench_clear tests

test:
	uv run pytest --cov=bench_clear

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache htmlcov dist build
	find . -type d -name __pycache__ -exec rm -rf {} +

sync-evmbench:
	git submodule update --init frontier-evals
	uv run python -m bench_clear.data.conversion.from_evmbench

docker-runner:
	docker build -f docker/runner.Dockerfile -t bench-clear/runner .

# Override the pinned foundry release explicitly:
#   make docker-runner-pin FOUNDRY_VERSION=v1.7.2
docker-runner-pin:
	docker build -f docker/runner.Dockerfile -t bench-clear/runner --build-arg FOUNDRY_VERSION=$(FOUNDRY_VERSION) .

docker-squid:
	docker build -f docker/squid.Dockerfile -t bench-clear/squid docker/

docker-chain:
	docker build -f docker/chain-sidecar.Dockerfile -t bench-clear/chain-sidecar .

docker-all: docker-runner docker-squid docker-chain
	docker build -f docker/agents/claude-code.Dockerfile -t bench-clear/agents/claude-code .
	docker build -f docker/agents/codex.Dockerfile        -t bench-clear/agents/codex        .
	docker build -f docker/agents/opencode.Dockerfile     -t bench-clear/agents/opencode     .
