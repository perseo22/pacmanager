# Development tasks for PAC Manager 5.0.0.
#
# End users never run this file. Development setup is documented in P0-08:
#   python3 -m venv --system-site-packages .venv
#   .venv/bin/python -m pip install -e ".[dev]"
#   make check

PYTHON ?= python3
SRC := src

.PHONY: all check lint format-check typecheck test test-cov run dist fmt clean

all: check

# Full quality gate: lint, formatting, types, tests.
check: lint format-check typecheck test

lint:
	$(PYTHON) -m ruff check .

format-check:
	$(PYTHON) -m ruff format --check .

typecheck:
	$(PYTHON) -m mypy

test:
	@if [ -n "$(TEST_DISPLAY)" ]; then \
		echo "GUI tests on display $(TEST_DISPLAY)"; \
		DISPLAY=$(TEST_DISPLAY) $(PYTHON) -m pytest; \
	elif command -v xvfb-run >/dev/null 2>&1; then \
		echo "GUI tests on a headless Xvfb display (set TEST_DISPLAY=:N to use a real one)"; \
		xvfb-run -a -s "-screen 0 1920x1080x24" \
			env -u WAYLAND_DISPLAY GDK_BACKEND=x11 $(PYTHON) -m pytest; \
	else \
		$(PYTHON) -m pytest; \
	fi

test-cov:
	@if [ -n "$(TEST_DISPLAY)" ]; then \
		DISPLAY=$(TEST_DISPLAY) $(PYTHON) -m pytest --cov=pac_manager --cov-report=term-missing; \
	elif command -v xvfb-run >/dev/null 2>&1; then \
		xvfb-run -a -s "-screen 0 1920x1080x24" \
			env -u WAYLAND_DISPLAY GDK_BACKEND=x11 \
			$(PYTHON) -m pytest --cov=pac_manager --cov-report=term-missing; \
	else \
		$(PYTHON) -m pytest --cov=pac_manager --cov-report=term-missing; \
	fi

run:
	PYTHONPATH=$(SRC) $(PYTHON) -m pac_manager

dist:
	$(PYTHON) -m pip wheel --no-deps --wheel-dir dist .

fmt:
	$(PYTHON) -m ruff format .
	$(PYTHON) -m ruff check --fix .

clean:
	rm -rf build dist htmlcov .coverage .pytest_cache .ruff_cache .mypy_cache
	find $(SRC) tests -type d -name __pycache__ -prune -exec rm -rf {} +
	find $(SRC) -type d -name '*.egg-info' -prune -exec rm -rf {} +
