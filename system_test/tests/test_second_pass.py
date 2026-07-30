"""Phase 2 of the ksiemgowy system test: what a *second* pass of the real
daemon must not do.

Between phase 1 and this file, run.sh restarted the ksiemgowyd container and
waited until it had logged the end of a second full pass. The daemon therefore
polled the same real IMAP server again, found the same mBank notification still
sitting in the mailbox, rebuilt the same report and talked to the same git
remote - all with a fresh process, a fresh database connection and a fresh
clone.

Everything below is an assertion about something that must have stayed
*unchanged*. Together they are the idempotency guarantee the daemon lives or
dies by: it runs unattended every hour against a mailbox it never empties, so
a pass that is not a no-op means double bookkeeping, a mailbox full of
duplicate confirmations and a homepage history full of noise.
"""

# A fixture is requested by declaring a parameter of its name, so a test
# shadowing a fixture's name is how pytest is meant to be used.
# pylint: disable=redefined-outer-name

import os
import typing as T

import pytest

# tools/prepare_env.py seeds the bare repository with exactly one commit (the
# deliberately stale report), and phase 1 asserted that the daemon's first pass
# added exactly one on top of it. Nothing since then may have added another.
EXPECTED_COMMIT_COUNT = 2


@pytest.fixture(scope="session")
def pre_restart_head() -> str:
    """The commit the bare repository's HEAD pointed at just before ksiemgowyd
    was restarted.

    run.sh reads it straight from the git server (``git rev-parse HEAD`` in the
    bare repository) and passes it in, because every phase runs in its own
    throwaway container and so cannot remember anything phase 1 saw."""
    value = os.environ.get("KSIEMGOWY_PRE_RESTART_HEAD", "").strip()
    if not value:
        raise RuntimeError(
            "KSIEMGOWY_PRE_RESTART_HEAD is not set; run.sh is supposed to "
            "capture the git server's HEAD before restarting the daemon and "
            "hand it to this phase with `docker compose run -e`"
        )
    return value


def test_the_transfer_is_not_booked_twice(
    db_rows: T.Callable[..., T.List[T.Dict[str, T.Any]]],
    expected: T.Dict[str, T.Any],
) -> None:
    """Proves that the dedup really works against a real IMAP server across a
    process restart.

    The notification was never deleted from the mailbox, so the restarted
    daemon saw it again; only the observed_email_ids row written during the
    first pass - looked up in a real PostgreSQL by the message's Date header -
    keeps it from being booked a second time."""
    rows = db_rows("SELECT * FROM bank_actions ORDER BY id")
    assert len(rows) == 1, (
        f"after the restart the mailbox still held the one notification the "
        f"daemon had already booked, so bank_actions must still have exactly "
        f"one row; it has {len(rows)}: {rows}. More than one means "
        f"observed_email_ids no longer suppresses an already handled e-mail, "
        f"i.e. every restart would inflate the organisation's books"
    )
    assert (
        rows[0]["recipient_acc_no"]
        == expected["in_transfer"]["recipient_acc_no"]
    ), (
        f"the single remaining row should still be the fixture transfer to "
        f"our own (anonymized) account, it is {rows[0]!r}"
    )


def test_the_handled_email_is_recorded_once(
    db_rows: T.Callable[..., T.List[T.Dict[str, T.Any]]]
) -> None:
    """Proves the dedup table itself did not grow: one e-mail was handled, so
    one row records it, no matter how many passes have run."""
    rows = db_rows("SELECT * FROM observed_email_ids ORDER BY id")
    assert len(rows) == 1, (
        f"exactly one e-mail has ever been handled, so observed_email_ids "
        f"should still hold exactly one row; it holds {len(rows)}: {rows}"
    )


def test_no_second_confirmation_mail_is_sent(
    wait_for_message: T.Callable[..., T.Any],
    mailbox_subjects: T.Callable[[], T.List[str]],
    expected: T.Dict[str, T.Any],
) -> None:
    """Proves the restarted daemon sent nothing: the mailbox still holds
    exactly one confirmation.

    The messages are counted rather than merely looked up - "a confirmation
    exists" would keep passing while the daemon spammed the sender once per
    restart. Waiting for the first one before counting is what makes the count
    meaningful: it proves the mailbox is readable and already contains
    everything the two passes produced (the daemon sends its confirmations
    during check_for_updates, which finished before the 'maybe_update_dues:
    done' marker run.sh waited for)."""
    subject = expected["mail"]["confirmation_subject"]
    wait_for_message(subject)

    subjects = mailbox_subjects()
    count = subjects.count(subject)
    assert count == 1, (
        f"one booked transfer must produce exactly one confirmation e-mail, "
        f"the mailbox holds {count} with the subject {subject!r}; the whole "
        f"mailbox is: {subjects}"
    )


def test_no_new_commit_is_pushed(
    homepage: T.Any, pre_restart_head: str, expected: T.Dict[str, T.Any]
) -> None:
    """Proves the second pass left the homepage repository alone.

    The daemon rebuilt the report from an unchanged database, so
    homepage_updater.do_states_differ() found the freshly computed report equal
    to the one already committed and skipped the push (and even had it
    differed, is_local_state_newer() would have refused a push carrying the
    same dues_last_updated date). A regression here - a third commit, or a
    different sha - would mean the daemon rewrites and re-pushes the homepage
    on every single hourly pass, turning the site's git history into an endless
    stream of identical 'dues: autoupdate' commits and a push storm against the
    real remote."""
    count = homepage.commit_count()
    assert count == EXPECTED_COMMIT_COUNT, (
        f"the repository should still hold the seed commit plus the one the "
        f"first pass pushed, i.e. {EXPECTED_COMMIT_COUNT} commits; it holds "
        f"{count}. The daemon pushed again even though nothing changed. The "
        f"log is:\n{homepage.log('--format=%h %an <%ae> %s')}"
    )

    head = homepage.git("rev-parse", "HEAD").strip()
    assert head == pre_restart_head, (
        f"the bare repository's HEAD was {pre_restart_head} before the "
        f"restart and is {head} now, so the second pass rewrote the report "
        f"even though the database it was built from had not changed. The "
        f"log is:\n{homepage.log('--format=%h %an <%ae> %s')}"
    )

    report_path = expected["git"]["dues_file_path"]
    changed = homepage.git("show", "--stat", "--format=", "HEAD").strip()
    assert report_path in changed, (
        f"sanity check on the checkout itself: HEAD should still be the "
        f"commit that introduced {report_path}, its diffstat is:\n{changed}"
    )
