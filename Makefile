PYTHON ?= python3
# The project name comes from `name:` inside the compose file itself, so it
# stays the same no matter where compose is invoked from.
COMPOSE = docker compose -f system_test/docker-compose.yml

.PHONY: test system-test system-test-clean

# Unit tests, same invocation the CI workflow uses.
test:
	$(PYTHON) -m unittest -v

# End-to-end test against real services. See system_test/README.md.
system-test:
	bash system_test/run.sh

# Removes the containers, the named volume and the generated environment.
# Safe to run when nothing is up, and safe to run twice: the compose file's
# env_file entries are declared optional, so `down` works even after .tmp has
# already been deleted.
system-test-clean:
	$(COMPOSE) down -v --remove-orphans
	rm -rf system_test/.tmp
