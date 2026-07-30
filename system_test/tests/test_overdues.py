"""Phase 3a of the ksiemgowy system test: the overdue reminder, sent over the
real SMTP server by the real application code.

Before this file runs, run.sh has executed ``tools/trigger_overdues.py`` once
inside the ksiemgowyd container. That script seeds one member whose last
payment is 40 days old and then calls
``ksiemgowy.overdues.notify_about_overdues`` - the production function, against
the production configuration, the production database and the production
``smtplib.SMTP_SSL("smtp.gmail.com", 465)`` connection, which the compose
network points at the test's postfix.

The assertions below therefore observe a message that really travelled through
SMTP AUTH over implicit TLS, was really accepted and locally delivered by
postfix, and is really readable back over IMAPS. Phase 3b
(``test_overdues_second_trigger.py``) then proves that a second run of the very
same script sends nothing more.
"""

import typing as T


def test_reminder_is_delivered_to_the_member(
    wait_for_message: T.Callable[..., T.Any],
    expected: T.Dict[str, T.Any],
    mail_account: T.Dict[str, T.Any],
) -> None:
    """Proves the whole reminder path works end to end: the daemon's own code
    built the message, authenticated against the real SMTP server, and the
    member's address really received it."""
    overdue = expected["overdue"]
    message = wait_for_message(overdue["subject"])

    assert message["To"] == overdue["member_email"], (
        f"the reminder should be addressed to the address registered for the "
        f"overdue member, {overdue['member_email']!r}; its To is "
        f"{message['To']!r}"
    )
    login = mail_account["IMAP_LOGIN"]
    assert message["From"] == login, (
        f"overdues.send_overdue_email() sends as the configured account "
        f"{login!r}, the delivered message says {message['From']!r}"
    )
    # send_overdue_email() does set a Bcc header, but smtplib.send_message()
    # turns it into an envelope recipient and deletes it from the message it
    # actually transmits - a blind copy that arrived with a visible Bcc header
    # would not be blind. That the copy was nevertheless delivered is what
    # test_the_sending_account_is_blind_copied below checks.
    assert message["Bcc"] is None, (
        f"the transmitted message must not carry the Bcc header, it says "
        f"{message['Bcc']!r}"
    )


def test_reminder_body_asks_for_the_right_account(
    wait_for_message: T.Callable[..., T.Any],
    decode_body: T.Callable[[T.Any], str],
    expected: T.Dict[str, T.Any],
) -> None:
    """Proves the member actually got something actionable: the text that
    survived the trip names the account number they are asked to pay into, and
    its Polish diacritics decoded cleanly, i.e. the UTF-8 body was not mangled
    anywhere between MIMEText and IMAP FETCH."""
    overdue = expected["overdue"]
    message = wait_for_message(overdue["subject"])
    body = decode_body(message)

    assert overdue["payment_acc_no"] in body, (
        f"a reminder that does not say where to pay is useless; the body "
        f"should contain the account number {overdue['payment_acc_no']!r} "
        f"but reads:\n{body}"
    )
    assert overdue["body_phrase"] in body, (
        f"expected the body to contain {overdue['body_phrase']!r} - a line "
        f"with Polish diacritics, so this also proves the UTF-8 round trip; "
        f"the body reads:\n{body}"
    )


def test_the_sending_account_is_blind_copied(
    count_reminders: T.Callable[[], T.Tuple[int, T.List[str]]],
    expected: T.Dict[str, T.Any],
) -> None:
    """Proves the operator's blind copy really was delivered.

    ``send_overdue_email`` blind-copies the sending account, so one call hands
    postfix two envelope recipients: the member's plus-addressed mailbox and
    the account's own address. Both resolve to the same maildir here, so the
    mailbox must hold exactly two copies of the reminder after one run - no
    more (that would mean the notifier fired twice) and no fewer (that would
    mean nobody is keeping an eye on what the daemon writes to members)."""
    overdue = expected["overdue"]
    count, subjects = count_reminders()
    assert count == overdue["deliveries_per_run"], (
        f"one call of notify_about_overdues() should leave "
        f"{overdue['deliveries_per_run']} copies of {overdue['subject']!r} in "
        f"the mailbox (one for the member, one for the blind copy), the "
        f"mailbox holds {count}; the whole mailbox is: {subjects}"
    )


def test_the_next_reminder_is_postponed(
    overdue_member_row: T.Callable[[], T.Dict[str, T.Any]],
    postponement_window: T.Callable[[], T.Tuple[T.Any, T.Any]],
    record_observation: T.Callable[[str, str], None],
) -> None:
    """Proves the postponement really persisted to the real database.

    Without it the daemon would remind the same member on every run of the
    notifier. models.KsiemgowyDB.postpone_next_notification() pushes
    notify_overdue_no_earlier_than three days and five hours into the
    future.

    The observed value is also recorded for phase 3b, which asserts that the
    second run of the notifier left the column at exactly this moment. Phase 3b
    cannot recompute it: a window derived from *its* idea of now would happily
    accept a column that was cleared and written afresh in between."""
    row = overdue_member_row()
    postponed_to = row["notify_overdue_no_earlier_than"]

    assert postponed_to is not None, (
        "notify_overdue_no_earlier_than is still NULL, so the reminder was "
        "sent without recording that it was sent; the member would be "
        "reminded again on every single run of the notifier"
    )

    lower, upper = postponement_window()
    assert lower < postponed_to < upper, (
        f"notify_overdue_no_earlier_than should have moved into the future, "
        f"to a moment between {lower} and {upper}; it is {postponed_to}"
    )

    record_observation(
        "notify_overdue_no_earlier_than", postponed_to.isoformat()
    )
