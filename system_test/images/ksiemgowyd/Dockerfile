# The system under test: ksiemgowyd itself.
#
# This mirrors the repository's own production Dockerfile line for line and is
# built with the *repository root* as its build context, so the image really is
# built out of the repository's own requirements.txt and ksiemgowy/ package,
# with no copy of the sources and no modification of the checkout.
#
# Three deviations from the production Dockerfile, each unavoidable:
#
#  1. FROM python:3.8 instead of FROM python:3.7. The production image cannot
#     run the application at all: ksiemgowy/current_report_builder.py does
#     `from typing import TypedDict`, which only exists from 3.8 on, so
#     `docker run <production image>` dies with an ImportError before doing any
#     work. (The project's CI tests on 3.8; only the Dockerfile is stuck on
#     3.7.) 3.8 is the oldest interpreter that can start the daemon, so it is
#     the closest possible stand-in for the production base image.
#
#  2. No `ADD ./config.yaml /etc/ksiemgowy/config.yaml`. config.yaml is
#     gitignored and absent from a fresh checkout, so that line cannot be
#     built at all here; the generated configuration is bind-mounted over
#     /etc/ksiemgowy/config.yaml at runtime instead.
#
#  3. `pip install psycopg2-binary` on top of requirements.txt. The test points
#     DATABASE_URI at a real PostgreSQL (that is the flavour production uses,
#     cf. ksiemgowy/views_postgres.sql) and requirements.txt ships no driver.
#
# Everything else - the install order, what is copied, and above all the
# ENTRYPOINT - is the production Dockerfile verbatim.
FROM python:3.8

ADD ./requirements.txt .
RUN python -m pip install -r requirements.txt

# Deviation 3: the PostgreSQL driver, which requirements.txt does not carry.
RUN python -m pip install psycopg2-binary

ADD ./ksiemgowy ksiemgowy

# Deviation 2: no ADD ./config.yaml - it is bind-mounted at runtime.

ENTRYPOINT ["python", "-m", "ksiemgowy"]
