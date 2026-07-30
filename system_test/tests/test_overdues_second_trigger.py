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
    postponement_window: T.Callable[[], T.Tuple[T.Any, T.Any]],
) -> None:
    """Proves the second run did not even touch the member's row.

    postpone_next_notification() adds its three days and five hours to the
    *existing* value rather than to the current time, so a second reminder
    would leave a moment roughly twice as far in the future - which is exactly
    what the upper bound of the window rules out."""
    row = overdue_member_row()
    postponed_to = row["notify_overdue_no_earlier_than"]

    assert postponed_to is not None, (
        "notify_overdue_no_earlier_than is NULL after two runs of the "
        "notifier; the postponement phase 3a observed has been lost"
    )

    lower, upper = postponement_window()
    assert lower < postponed_to < upper, (
        f"after two runs of the notifier the member should still be "
        f"postponed exactly once, i.e. to a moment between {lower} and "
        f"{upper}; it is {postponed_to}. Roughly twice as far out would mean "
        f"the second run sent a reminder too"
    )
