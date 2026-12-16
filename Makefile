PYTHON ?= python3
export PYTHONDONTWRITEBYTECODE = 1

.PHONY: doctor demo test task prepare itest
doctor demo prepare:
	$(PYTHON) -m runner $@

task:
	@$(PYTHON) -m runner task

test:
	$(PYTHON) -m unittest discover -s tests -v

itest: prepare
	F01_DOCKER_TESTS=1 $(PYTHON) -m unittest discover -s tests -v
