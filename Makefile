PYTHON ?= python3
export PYTHONDONTWRITEBYTECODE = 1

.PHONY: doctor demo test task
doctor demo:
	$(PYTHON) -m runner $@

task:
	@$(PYTHON) -m runner task

test:
	$(PYTHON) -m unittest discover -s tests -v
