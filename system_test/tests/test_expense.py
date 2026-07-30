"""Phase 4 of the ksiemgowy system test: what happens when money leaves the
account.

Everything up to here was income. Real bookkeeping also has expenses, and
ksiemgowy claims to handle them: ``bookkeeping.check_for_updates()`` recognises
an ``out_transfer`` whose ``sender_acc_no`` is the organisation's own account
and calls ``models.KsiemgowyDB.add_expense()``, whose result
``current_report_builder`` publishes under ``monthly.Wydatki`` on the homepage.

It does not work. ``add_expense()`` passes the row to
``connection.execute(insert(), **row)``; SQLAlchemy 1.x took bound parameters
as keyword arguments, SQLAlchemy 2.0 does not, and the daemon dies with a
``TypeError`` mid-pass. ``add_positive_transfer()``, seven lines above, already
passes the same dict positionally and is therefore fine - which is exactly why
no other phase ever notices, and why the repository's unit tests do not either:
nothing in ``test/`` ever calls ``add_expense()``.

So this phase is where the suite stops testing and starts *documenting*. Two
things are pinned:

* the behaviour ksiemgowy is supposed to have, as a strict xfail - the moment
  somebody fixes ``add_expense()`` the marker turns the unexpected pass into a
  failure, which is the reminder to delete the marker;
* the behaviour it actually has, as ordinary passing assertions - the daemon
  dies, and the notification it died on is left unhandled, so it will die again
  on the next start, and the next, forever.

run.sh got here by delivering ``mbank-out.eml`` straight into the maildir and
restarting the daemon. It then wrote what ``docker compose ps`` and
``docker compose logs`` say about the daemon into the directory this file reads
below - a container with no docker socket cannot ask those questions itself,
and by now there is no live daemon left to ask anything of.
"""

# A fixture is requested by declaring a parameter of its name, so a test
# shadowing a fixture's name is how pytest is meant to be used.
# pylint: disable=redefined-outer-name

import json
import os
import pathlib
import re
import typing as T

import pytest

# What pytest prints next to an unexpected pass. It has to be enough for
# somebody who has never opened this file to know what to do.
XFAIL_REASON = (
    "known defect: ksiemgowy/models.py:197-199 (KsiemgowyDB.add_expense) "
    "calls connection.execute(self.bank_actions.insert(), "
    "**bank_action.asdict()) - the offending ** is on line 198; "
    "SQLAlchemy 2.0 removed execute()'s **kwargs form of passing bound "
    'parameters, so the daemon dies with "TypeError: execute() got an '
    "unexpected keyword argument 'sender_acc_no'\" instead of booking the "
    "expense. The fix is to pass the dict positionally, the way "
    "add_positive_transfer() already does. If you are reading this because "
    "the test unexpectedly PASSED: the defect is fixed, delete this xfail "
    "marker and the three companion tests below, which pin the broken "
    "behaviour."
)

# docker compose writes an erase-line escape in front of every log line even
# with --no-color and even when its output is a plain file.
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

TRACEBACK_HEADER = "Traceback (most recent call last):"


def _phase4_file(name: str) -> pathlib.Path:
    """Returns one of the files run.sh left for this phase."""
    directory = os.environ.get("KSIEMGOWY_PHASE4_DIR")
    if not directory:
        raise RuntimeError(
            "KSIEMGOWY_PHASE4_DIR is not set; the tests service in "
            "system_test/docker-compose.yml is supposed to set it"
        )
    path = pathlib.Path(directory) / name
    if not path.exists():
        raise RuntimeError(
            f"{path} does not exist; run.sh is supposed to call "
            f"capture_daemon_evidence() before running this phase"
        )
    return path


@pytest.fixture(scope="session")
def daemon_status() -> T.Dict[str, T.Any]:
    """What ``docker compose ps -a --format json ksiemgowyd`` reported after
    the restart: at least ``State`` and ``ExitCode``.

    compose emits one JSON object per line; run.sh asked about a single
    service, so the first non-empty line is the answer."""
    raw = _phase4_file("daemon-ps.json").read_text(encoding="utf-8")
    for line in raw.splitlines():
        if line.strip():
            return T.cast(T.Dict[str, T.Any], json.loads(line))
    raise RuntimeError(
        "docker compose reported no container for the daemon at all, which "
        f"means run.sh never started it; the captured output was {raw!r}"
    )


@pytest.fixture(scope="session")
def daemon_log_lines() -> T.List[str]:
    """Everything the daemon has ever written, one line per entry, stripped of
    escape sequences and of blank lines."""
    raw = _phase4_file("daemon.log").read_text(encoding="utf-8")
    return [
        line.rstrip()
        for line in ANSI_ESCAPE_RE.sub("", raw).splitlines()
        if line.strip()
    ]


@pytest.mark.xfail(strict=True, reason=XFAIL_REASON)
def test_the_outgoing_transfer_is_booked_as_an_expense(
    db_rows: T.Callable[..., T.List[T.Dict[str, T.Any]]],
    expected: T.Dict[str, T.Any],
) -> None:
    """The behaviour ksiemgowy is supposed to have, and does not.

    The mailbox holds an mBank notification about 150 PLN leaving the
    organisation's account, and the daemon has been restarted since it was
    delivered. ``bank_actions`` should therefore hold an expense row for it:
    the same anonymized account numbers as every other row, and a *negative*
    amount, because ``add_expense()`` negates before inserting and
    ``list_expenses()`` negates back when reading - that sign is how the two
    kinds of transfer are told apart, ``list_positive_transfers()`` simply
    selects ``amount_pln > 0``.

    Marked ``xfail(strict=True)``, so an unexpected pass fails the phase. That
    is deliberate: this phase must never be able to go quiet. Either the row is
    missing, in which case the known defect is still there and the three tests
    below describe it, or the row is present, in which case the defect is fixed
    and somebody has to come here and remove the marker."""
    out_transfer = expected["out_transfer"]
    rows = db_rows(
        "SELECT * FROM bank_actions WHERE action_type = %s ORDER BY id",
        out_transfer["action_type"],
    )
    assert len(rows) == 1, (
        f"the outgoing notification should have produced exactly one "
        f"{out_transfer['action_type']!r} row in bank_actions, there are "
        f"{len(rows)}: {rows}"
    )
    row = rows[0]
    assert row["amount_pln"] == expected["expense_row_amount_pln"], (
        f"add_expense() stores expenses negated, so the row for a "
        f"{expected['amount_out']} PLN expense must read "
        f"{expected['expense_row_amount_pln']}; it reads {row['amount_pln']}"
    )
    assert row["sender_acc_no"] == out_transfer["sender_acc_no"], (
        f"the money left our own account, so the row's sender_acc_no must be "
        f"the anonymized {out_transfer['sender_acc_no']}; it is "
        f"{row['sender_acc_no']!r}"
    )
    assert row["recipient_acc_no"] == out_transfer["recipient_acc_no"], (
        f"the counterparty's anonymized account number should be "
        f"{out_transfer['recipient_acc_no']}; it is "
        f"{row['recipient_acc_no']!r}"
    )
    assert row["timestamp"] == out_transfer["timestamp"], (
        f"the row should carry the notification's own timestamp "
        f"{out_transfer['timestamp']!r}; it carries {row['timestamp']!r}"
    )


def test_the_daemon_died_on_the_outgoing_transfer(
    daemon_status: T.Dict[str, T.Any]
) -> None:
    """Pins the first consequence: the process does not survive the pass.

    This is not a crash in a worker thread that some supervisor retries. The
    very first thing ``__main__.main()`` does is call ``check_for_updates()``
    synchronously, before it schedules anything, so the exception unwinds
    straight out of ``main()`` and the interpreter exits non-zero. In
    production the container would be restarted by the orchestrator and would
    die again immediately - see the last test in this file for why it can never
    get past it.

    Fails if the daemon is alive, which would mean the defect is fixed; the
    strict xfail above says the same thing more loudly."""
    state = daemon_status.get("State")
    exit_code = daemon_status.get("ExitCode")
    assert state != "running", (
        f"the daemon should have died on the outgoing transfer, it is "
        f"{state!r}. If add_expense() has been fixed, this test and its two "
        f"companions no longer describe reality and should be removed "
        f"together with the xfail marker above; compose reported "
        f"{daemon_status.get('Status')!r}"
    )
    assert exit_code not in (0, None), (
        f"the daemon should have exited non-zero after failing to book the "
        f"expense, compose reports exit code {exit_code!r} "
        f"({daemon_status.get('Status')!r})"
    )


def test_the_daemon_log_ends_in_the_add_expense_type_error(
    daemon_log_lines: T.List[str], expected: T.Dict[str, T.Any]
) -> None:
    """Pins *why* it died, so that this phase can never be satisfied by some
    unrelated crash.

    The last traceback in the log has to run from ``check_for_updates()``
    through ``add_expense()`` and end in the exact ``TypeError`` SQLAlchemy 2.0
    raises when bound parameters are passed as keyword arguments. Nothing may
    follow it except the line ``ksiemgowy.__main__``'s atexit handler writes on
    the way down - the daemon does not recover, does not retry and does not go
    on to the rest of the pass."""
    bug = expected["add_expense_bug"]
    headers = [
        index
        for index, line in enumerate(daemon_log_lines)
        if line.strip() == TRACEBACK_HEADER
    ]
    assert headers, (
        f"the daemon's log should end in a traceback from "
        f"{bug['source_location']}; it holds none. Its last lines are:\n"
        + "\n".join(daemon_log_lines[-15:])
    )
    last_traceback = headers[-1]
    traceback_lines = daemon_log_lines[last_traceback:]

    for frame in bug["traceback_frames"]:
        assert any(frame in line for line in traceback_lines), (
            f"the traceback should go through {frame!r}, proving this is the "
            f"known add_expense() defect and not some other failure. The "
            f"traceback is:\n" + "\n".join(traceback_lines)
        )

    exception_indexes = [
        index
        for index, line in enumerate(traceback_lines)
        if line.strip() == bug["exception_line"]
    ]
    assert exception_indexes, (
        f"the traceback should end in {bug['exception_line']!r}. It is:\n"
        + "\n".join(traceback_lines)
    )

    after_exception = exception_indexes[-1] + 1
    after = traceback_lines[after_exception:]
    unexpected = [
        line for line in after if bug["last_log_line_fragment"] not in line
    ]
    assert not unexpected, (
        f"nothing should follow the TypeError except the atexit handler's "
        f"{bug['last_log_line_fragment']!r} line - the daemon neither "
        f"recovers nor finishes the pass. It also logged:\n"
        + "\n".join(unexpected)
    )


def test_the_outgoing_notification_was_never_marked_as_handled(
    db_rows: T.Callable[..., T.List[T.Dict[str, T.Any]]],
    expected: T.Dict[str, T.Any],
) -> None:
    """Pins the operational consequence, which is worse than a single crash.

    ``gen_unseen_mbank_emails()`` is a generator: it yields the message and
    only calls ``mark_imap_id_already_handled()`` *after* the consumer's loop
    body comes back. The consumer never comes back here - it raises - so the
    outgoing notification is still unhandled, and it is not going anywhere
    either, because ksiemgowy never deletes mail from the mailbox.

    The daemon is therefore wedged for good: every start re-reads the same
    notification, re-raises the same TypeError and exits, and no transfer that
    arrives afterwards will ever be booked. One unbookable e-mail takes the
    whole service down permanently."""
    fixtures = expected["fixtures"]
    rows = db_rows("SELECT * FROM observed_email_ids ORDER BY id")
    handled = [row["imap_id"] for row in rows]
    assert fixtures["out_imap_id"] not in handled, (
        f"the outgoing notification ({fixtures['out_imap_id']!r}) is recorded "
        f"as handled, so the daemon got past add_expense() and the defect "
        f"this phase documents is gone; observed_email_ids holds {handled}"
    )
    assert handled == [fixtures["in_imap_id"]], (
        f"only the incoming notification of phase 1 should ever have been "
        f"marked as handled, observed_email_ids holds {handled}"
    )
