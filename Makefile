PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

VALIDATOR := plugins/devflow/skills/planning/scripts/validate-plan.py

.PHONY: test check unit smoke package plan plans complete backlog

test: check unit smoke

backlog:
	$(PYTHON) -B plugins/devflow/skills/backlog/scripts/backlog.py docs/backlog.md

plan complete:
	@test -n "$$PLAN" || { echo 'Укажите путь в аргументе PLAN=...' >&2; exit 2; }
	$(PYTHON) -B $(VALIDATOR) $(if $(filter complete,$@),--complete) -- "$$PLAN"

plans:
	$(PYTHON) -B scripts/check_plans.py
	$(PYTHON) -B plugins/devflow/skills/backlog/scripts/backlog.py docs/backlog.md --check

check: plans
# package.py already checks the source tree before checking the ZIP.
ifeq ($(filter package,$(MAKECMDGOALS)),)
	$(PYTHON) -B scripts/check.py
endif

unit:
	$(PYTHON) -B -m unittest discover -s tests

smoke:
	$(PYTHON) -B scripts/smoke.py

package: plans $(filter test unit smoke,$(MAKECMDGOALS))
	$(PYTHON) -B scripts/package.py
