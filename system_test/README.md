# ksiemgowy system test

An end-to-end test that runs the real `ksiemgowyd` daemon against real external
services (IMAP, SMTP, git over SSH, a database and a Graphite/carbon endpoint)
in Docker, with no mocks and no changes to the application code. Run it with
`make system-test` from the repository root; `make system-test-clean` tears the
environment down and removes generated state.

**Work in progress** — `run.sh` generates the environment, builds the images,
brings the whole stack up and then walks through the test phases, each one a
throwaway `tests` container running one pytest file. It stops at the first
failure, dumps every service's log and tears the stack down.

| Phase | File | What it observes |
|---|---|---|
| 1 | `tests/test_first_pass.py` | one full pass of the daemon: the booked and anonymized database rows, the confirmation e-mail read back over IMAP, the commit pushed to the git remote, the metrics received by the carbon sink |
| 2 | `tests/test_second_pass.py` | after `docker compose restart ksiemgowyd` and a second pass: still one booked transfer, still one confirmation e-mail, and the git remote's HEAD untouched |
| 3a | `tests/test_overdues.py` | the overdue reminder, after `tools/trigger_overdues.py` called `ksiemgowy.overdues.notify_about_overdues` inside the daemon's container |
| 3b | `tests/test_overdues_second_trigger.py` | the same script run again sends nothing more |

The outgoing-transfer phase is added in a following chunk of the plan.

`tools/trigger_overdues.py` exists because `ksiemgowy.__main__.main` only
*schedules* the overdue notifier, every 77 hours, and never runs it at startup.
The script seeds one member with a 40-day-old payment and calls the real
notifier; it is idempotent, which is what lets phase 3b prove that the
suppression works.

Set `KEEP_UP=1` to leave the stack running after the test instead of tearing it
down, e.g. `KEEP_UP=1 make system-test`, and clean up afterwards with
`make system-test-clean`.
