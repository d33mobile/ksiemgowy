PYTHON ?= python3
COMPOSE = docker compose -p ksiemgowy-systemtest -f system_test/docker-compose.yml

.PHONY: test system-test system-test-clean

# Unit tests, same invocation the CI workflow uses.
test:
	$(PYTHON) -m unittest -v

# End-to-end test against real services. See system_test/README.md.
system-test:
	bash system_test/run.sh

system-test-clean:
	if [ -f system_test/docker-compose.yml ]; then $(COMPOSE) down -v --remove-orphans; fi
	rm -rf system_test/.tmp
