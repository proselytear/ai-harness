PYTHON ?= python3
export PYTHONDONTWRITEBYTECODE = 1

.PHONY: doctor demo test task prepare itest repair-test
doctor demo prepare:
	$(PYTHON) -m runner $@

task:
	@$(PYTHON) -m runner task

test:
	$(PYTHON) -m unittest discover -s tests -v

itest: prepare
	F01_DOCKER_TESTS=1 $(PYTHON) -m unittest discover -s tests -v

repair-test: prepare
	REPAIR_DOCKER=1 $(PYTHON) -m unittest -v tests.test_repair_docker
