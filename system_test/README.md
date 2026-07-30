# ksiemgowy system test

An end-to-end test that runs the real `ksiemgowyd` daemon against real external
services (IMAP, SMTP, git over SSH, a database and a Graphite/carbon endpoint)
in Docker, with no mocks and no changes to the application code. Run it with
`make system-test` from the repository root; `make system-test-clean` tears the
environment down and removes generated state.

**Work in progress** — `run.sh` already generates the environment, builds the
images, brings the whole stack up and waits until the daemon has completed a
full pass; that pass is currently the entire assertion. The pytest suite that
checks the resulting database rows, e-mails, git commits and metrics is added
in the following chunks of the plan.

Set `KEEP_UP=1` to leave the stack running after the test instead of tearing it
down, e.g. `KEEP_UP=1 make system-test`, and clean up afterwards with
`make system-test-clean`.
