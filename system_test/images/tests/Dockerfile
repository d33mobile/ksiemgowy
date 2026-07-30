# The container the system test's assertions run in.
#
# It is not part of the stack under test: nothing depends on it and it
# publishes nothing. run.sh starts it once, as a one-shot
# `docker compose run --rm tests pytest ...`, after the daemon has completed a
# pass, and it observes the very same services the daemon just talked to -
# PostgreSQL over psycopg2, dovecot over IMAPS, the bare repository over SSH
# and the carbon sink's log over a shared volume.
#
# A recent Python (rather than the 3.8 the daemon is stuck on) because nothing
# here shares code with the application: the assertions only ever look at the
# outside of the running system.
FROM python:3.11-slim

# git and openssh-client are what makes the git assertions honest: the tests
# clone the bare repository over SSH with the same deploy key the daemon
# pushes with, instead of peeking into the server's filesystem.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git \
        openssh-client \
    && rm -rf /var/lib/apt/lists/*

# Pinned so that rebuilding this image a year from now still installs the
# versions the suite was written against; a system test that starts failing
# because of an unrelated dependency release is worse than no system test.
RUN python -m pip install --no-cache-dir \
        pytest==8.3.4 \
        psycopg2-binary==2.9.10 \
        python-dateutil==2.9.0.post0 \
        PyYAML==6.0.2

# The test code is bind-mounted read-only, so keep the interpreter from trying
# to write .pyc files next to it, and keep pytest's output unbuffered so that
# a hanging test still shows what it got through.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Writable, and the parent of the mounted tests/ directory: pytest's rootdir.
WORKDIR /system_test
