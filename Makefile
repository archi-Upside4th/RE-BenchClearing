.PHONY: install lint format test clean sync-evmbench docker-runner docker-squid docker-chain docker-all

install:
	uv sync --all-extras

lint:
	uv run ruff check secbench tests
	uv run ruff format --check secbench tests

format:
	uv run ruff format secbench tests

test:
	uv run pytest --cov=secbench

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache htmlcov dist build
	find . -type d -name __pycache__ -exec rm -rf {} +

sync-evmbench:
	git submodule update --init frontier-evals
	uv run python -m secbench.data.conversion.from_evmbench

docker-runner:
	docker build -f docker/runner.Dockerfile -t secbench/runner --build-arg FOUNDRY_SHA= .

docker-squid:
	docker build -f docker/squid.Dockerfile -t secbench/squid docker/

docker-chain:
	docker build -f docker/chain-sidecar.Dockerfile -t secbench/chain-sidecar .

docker-all: docker-runner docker-squid docker-chain
	docker build -f docker/agents/claude-code.Dockerfile -t secbench/agents/claude-code .
	docker build -f docker/agents/codex.Dockerfile        -t secbench/agents/codex        .
	docker build -f docker/agents/opencode.Dockerfile     -t secbench/agents/opencode     .
