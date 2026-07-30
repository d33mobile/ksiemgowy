# ksiemgowy system test

An end-to-end test that runs the real `ksiemgowyd` daemon against real external
services (IMAP, SMTP, git over SSH, a database and a Graphite/carbon endpoint)
in Docker, with no mocks and no changes to the application code. Run it with
`make system-test` from the repository root; `make system-test-clean` tears the
environment down and removes generated state.

**Work in progress** — at the moment `run.sh` only builds the base image
(`ksiemgowy-systemtest-base`) from the repository's own production
`Dockerfile`. The services, fixtures and assertions are added in the following
chunks of the plan.
