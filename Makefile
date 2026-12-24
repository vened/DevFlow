PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

VALIDATOR := plugins/devflow/skills/planning/scripts/validate-plan.py

.PHONY: test check unit smoke package plan plans complete

test: check unit smoke

plan complete:
	@test -n "$$PLAN" || { echo 'Укажите путь в аргументе PLAN=...' >&2; exit 2; }
	$(PYTHON) -B $(VALIDATOR) $(if $(filter complete,$@),--complete) -- "$$PLAN"

plans:
	@set -e; for file in docs/tasks/*/plan.md; do \
		$(PYTHON) -B $(VALIDATOR) "$$file"; \
	done

check: plans
	$(PYTHON) -B scripts/check.py

unit:
	$(PYTHON) -B -m unittest discover -s tests -v

smoke:
	$(PYTHON) -B scripts/smoke.py

package: plans
	$(PYTHON) -B scripts/package.py
