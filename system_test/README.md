# ksiemgowy system test

An end-to-end test that runs the real `ksiemgowyd` daemon against real external
services (IMAP, SMTP, git over SSH, a database and a Graphite/carbon endpoint)
in Docker, with no mocks and no changes to the application code. Run it with
`make system-test` from the repository root; `make system-test-clean` tears the
environment down and removes generated state.

**Work in progress** — `run.sh` generates the environment, builds the images,
brings the whole stack up, waits until the daemon has completed a full pass and
then runs the phase 1 assertions (`tests/test_first_pass.py`) in a throwaway
`tests` container: the booked and anonymized database rows, the confirmation
e-mail read back over IMAP, the commit pushed to the git remote and the metrics
received by the carbon sink. The later phases (restart idempotency, overdue
reminders, outgoing transfers) are added in the following chunks of the plan.

Set `KEEP_UP=1` to leave the stack running after the test instead of tearing it
down, e.g. `KEEP_UP=1 make system-test`, and clean up afterwards with
`make system-test-clean`.
