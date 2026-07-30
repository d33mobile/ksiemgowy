"""Phase 3b of the ksiemgowy system test: running the notifier again must be a
no-op.

run.sh has just executed ``tools/trigger_overdues.py`` a *second* time inside
the ksiemgowyd container. The script's seeding steps are skipped when the rows
already exist, so this second run does nothing but call the real
``ksiemgowy.overdues.notify_about_overdues`` against a database that already
records that this member was reminded a moment ago.

Splitting this off into its own file - rather than triggering twice and then
asserting once - is deliberate: phase 3a already proved that the reminder *was*
sent and counted the copies, so a failure here can only mean the suppression
broke, never that the reminder never worked in the first place. That
distinction is the whole value of the assertion.

What is being protected: the notifier is scheduled every 77 hours forever, and
a member whose last payment stays 35 to 55 days old stays overdue for twenty
days. If ``notify_overdue_no_earlier_than`` stopped suppressing, everyone in
that window would be nagged on every run.
"""

import typing as T


def test_no_second_reminder_is_sent(
    count_reminders: T.Callable[[], T.Tuple[int, T.List[str]]],
    expected: T.Dict[str, T.Any],
) -> None:
    """Proves the mailbox did not grow: two runs of the notifier left exactly
    as many reminders behind as one run did."""
    overdue = expected["overdue"]
    count, subjects = count_reminders()
    assert count == overdue["deliveries_per_run"], (
        f"the notifier ran twice, but only the first run was allowed to send: "
        f"the mailbox should still hold {overdue['deliveries_per_run']} "
        f"copies of {overdue['subject']!r}, it holds {count}. "
        f"{2 * overdue['deliveries_per_run']} would mean "
        f"notify_overdue_no_earlier_than no longer suppresses a member who "
        f"was just reminded. The whole mailbox is: {subjects}"
    )


def test_the_postponement_is_not_applied_twice(
    overdue_member_row: T.Callable[[], T.Dict[str, T.Any]],
    observed_postponement: str,
) -> None:
    """Proves the second run did not even touch the member's row.

    The comparison is against the exact timestamp *phase 3a read out of this
    very column*, handed over by run.sh - not against a window recomputed from
    the current time. That distinction is the whole assertion. A window
    anchored on now accepts anything roughly three days and five hours out, so
    it cannot tell "untouched since 3a" from "cleared and postponed again a
    moment ago" - and the latter is precisely what a broken suppression looks
    like, because postpone_next_notification() adds its interval to
    ``datetime.now()`` whenever the column is NULL. Requiring the timestamp to
    be unchanged to the microsecond leaves the second run nowhere to hide: any
    write at all, whether it lands further out or right back where it was,
    changes the value."""
    row = overdue_member_row()
    postponed_to = row["notify_overdue_no_earlier_than"]

    assert postponed_to is not None, (
        "notify_overdue_no_earlier_than is NULL after two runs of the "
        "notifier; the postponement phase 3a observed has been lost"
    )

    assert postponed_to.isoformat() == observed_postponement, (
        f"the second run of the notifier must leave "
        f"notify_overdue_no_earlier_than exactly as phase 3a found it, "
        f"{observed_postponement}; it now reads {postponed_to.isoformat()}. "
        f"A different value means the row was written again, i.e. the member "
        f"was reminded a second time"
    )
