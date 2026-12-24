PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: test check unit smoke package

test: check unit smoke

check:
	$(PYTHON) -B scripts/check.py

unit:
	$(PYTHON) -B -m unittest discover -s tests -v

smoke:
	$(PYTHON) -B scripts/smoke.py

package:
	$(PYTHON) -B scripts/package.py
