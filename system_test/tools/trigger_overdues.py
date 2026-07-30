#!/usr/bin/env python3

"""Drives ksiemgowy's overdue-reminder path for phase 3 of the system test.

``ksiemgowy.__main__.main`` only *schedules* ``notify_about_overdues`` - once
every 77 hours - and never runs it at startup, so a test that simply waited
would never see a reminder. This script therefore calls the real function
itself. It runs **inside the ksiemgowyd container**, which is the only place
where the application and its dependencies are installed:

    docker compose exec ksiemgowyd \\
        python /system_test/tools/trigger_overdues.py

Nothing here is a reimplementation and nothing is patched:

* the configuration is the daemon's own ``/etc/ksiemgowy/config.yaml``, parsed
  by ``ksiemgowy.config.load_config``,
* the database is a real ``ksiemgowy.models.KsiemgowyDB`` on the real
  PostgreSQL, and the overdue member is seeded through its own API and its own
  table objects,
* the account numbers are anonymized with the application's own
  ``ksiemgowy.mbankmail.anonymize``,
* the reminder is sent by ``ksiemgowy.overdues.notify_about_overdues`` over the
  real SMTPS connection to ``smtp.gmail.com:465`` (a network alias of the
  test's postfix container).

The script is idempotent: both seeding steps are skipped when the rows are
already there. That is what lets run.sh invoke it twice and lets the test prove
that the second invocation sends no second reminder - the *only* thing standing
in the way then is the postponement the first invocation persisted.

Exits non-zero on any failure, including the two preconditions that would
otherwise turn into a confusing failure much later:

* the seeded transfer's ``recipient_acc_no`` must be a key of the config's
  ``ACCOUNT_LABELS``, or the next report build dies with a ``KeyError`` in
  ``current_report_builder.apply_positive_transfers``,
* the anonymized account number this script computes must match the one
  ``tools/prepare_env.py`` predicted, or the assertions of phase 3 would be
  looking at a different row than the one that was seeded.
"""

import datetime
import json
import os
import sys
import typing as T

import ksiemgowy.config
import ksiemgowy.mbankmail
import ksiemgowy.models
import ksiemgowy.overdues

# The very file the daemon in this container is running with, and the values
# tools/prepare_env.py computed for this run. Overridable so that the script
# can be exercised outside the compose stack.
CONFIG_PATH = os.environ.get(
    "KSIEMGOWYD_CFG_FILE", "/etc/ksiemgowy/config.yaml"
)
EXPECTED_PATH = os.environ.get(
    "KSIEMGOWY_EXPECTED_JSON", "/system_test/expected.json"
)

# The timestamp format ksiemgowy.mbankmail writes into bank_actions.timestamp.
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M"


def say(message: str) -> None:
    """Prints a progress line. The whole point of running this by hand is to
    see what it did, so it says everything out loud."""
    print(f"trigger_overdues: {message}", flush=True)


def load_expected() -> T.Dict[str, T.Any]:
    """Reads the values tools/prepare_env.py computed for this run."""
    with open(EXPECTED_PATH, encoding="utf-8") as handle:
        return T.cast(T.Dict[str, T.Any], json.load(handle))


def load_config() -> ksiemgowy.config.KsiemgowyConfig:
    """Parses the daemon's own configuration file with the application's own
    parser, so the script cannot drift from the daemon it is driving."""
    with open(CONFIG_PATH, encoding="utf-8") as handle:
        return ksiemgowy.config.load_config(handle)


def find_transfer(
    database: ksiemgowy.models.KsiemgowyDB, sender_acc_no: str
) -> T.Optional[ksiemgowy.mbankmail.MbankAction]:
    """Returns the seeded transfer if it is already in the database."""
    for action in database.list_positive_transfers():
        if action.sender_acc_no == sender_acc_no:
            return action
    return None


def seed_transfer(
    database: ksiemgowy.models.KsiemgowyDB,
    overdue: T.Dict[str, T.Any],
    anonymization_key: bytes,
    sender_acc_no: str,
    recipient_acc_no: str,
) -> None:
    """Books one positive transfer old enough to make its sender overdue.

    Stored through the application's own add_positive_transfer(), with the
    same anonymized shape every other row in the table has - only the fields
    ksiemgowy anonymizes are hashed, and the amount, balance and timestamp are
    plain, exactly as bookkeeping.py would have written them."""
    existing = find_transfer(database, sender_acc_no)
    if existing is not None:
        say(
            f"the overdue member's transfer is already booked "
            f"({existing.amount_pln} PLN, timestamped {existing.timestamp}); "
            f"not seeding it again"
        )
        return

    age = datetime.timedelta(days=int(overdue["transfer_age_days"]))
    timestamp = datetime.datetime.now() - age
    action = ksiemgowy.mbankmail.MbankAction(
        sender_acc_no=sender_acc_no,
        recipient_acc_no=recipient_acc_no,
        amount_pln=float(overdue["amount_pln"]),
        in_person=ksiemgowy.mbankmail.anonymize(
            overdue["in_person_plaintext"], anonymization_key
        ),
        in_desc=ksiemgowy.mbankmail.anonymize(
            overdue["in_desc_plaintext"], anonymization_key
        ),
        balance=float(overdue["balance"]),
        timestamp=timestamp.strftime(TIMESTAMP_FORMAT),
        action_type="in_transfer",
    )
    database.add_positive_transfer(action)
    say(
        f"booked {action.amount_pln} PLN from {sender_acc_no[:12]}... "
        f"timestamped {action.timestamp}, i.e. "
        f"{overdue['transfer_age_days']} days ago "
        f"(notify_about_overdues() reminds about payments 35 to 55 days old)"
    )


def read_member_row(
    database: ksiemgowy.models.KsiemgowyDB, sender_acc_no: str
) -> T.Optional[T.Dict[str, T.Any]]:
    """Reads the member's sender_acc_no_to_email row, or None.

    Uses the table object the application itself declared, rather than a
    hand-written query against a schema this script would then have to keep in
    sync."""
    table = database.sender_acc_no_to_email
    with database.connection.begin():
        row = (
            database.connection.execute(
                table.select().where(table.c.sender_acc_no == sender_acc_no)
            )
            .mappings()
            .fetchone()
        )
    return dict(row) if row is not None else None


def seed_member(
    database: ksiemgowy.models.KsiemgowyDB,
    sender_acc_no: str,
    email: str,
) -> None:
    """Registers the overdue member's e-mail address, opted in to reminders.

    notify_overdue_no_earlier_than is left NULL, which
    get_potentially_overdue_accounts() reads as "may be notified now". The row
    is inserted only when it is missing: overwriting it on a second run would
    reset the postponement the first run persisted and destroy the very thing
    phase 3 is there to prove."""
    existing = read_member_row(database, sender_acc_no)
    if existing is not None:
        say(
            f"the overdue member is already registered as {existing['email']} "
            f"(notify_overdue={existing['notify_overdue']!r}, "
            f"notify_overdue_no_earlier_than="
            f"{existing['notify_overdue_no_earlier_than']!r}); "
            f"not seeding it again"
        )
        return

    table = database.sender_acc_no_to_email
    with database.connection.begin():
        database.connection.execute(
            table.insert(),
            {
                "sender_acc_no": sender_acc_no,
                "email": email,
                "notify_arrived": "y",
                "notify_overdue": "y",
                "notify_overdue_no_earlier_than": None,
                "is_member": "y",
            },
        )
    say(
        f"registered the overdue member as {email} with notify_overdue='y' "
        f"and no postponement"
    )


def check(condition: bool, message: str) -> None:
    """Aborts with a non-zero exit status and an explanation."""
    if not condition:
        raise SystemExit(f"trigger_overdues: {message}")


def main() -> None:
    """Seeds one overdue member if needed and runs the real notifier."""
    expected = load_expected()
    overdue = expected["overdue"]
    config = load_config()

    account = config.get_account_for_overdue_notifications()
    anonymization_key = config.mbank_anonymization_key

    sender_acc_no = ksiemgowy.mbankmail.anonymize(
        overdue["sender_acc_no_plaintext"], anonymization_key
    )
    check(
        sender_acc_no == overdue["sender_acc_no"],
        f"the application anonymizes "
        f"{overdue['sender_acc_no_plaintext']!r} to {sender_acc_no!r}, while "
        f"{EXPECTED_PATH} predicts {overdue['sender_acc_no']!r}; "
        f"tools/prepare_env.py and ksiemgowy.mbankmail.anonymize() disagree",
    )

    recipient_acc_no = ksiemgowy.mbankmail.anonymize(
        account.acc_number, anonymization_key
    )
    account_labels = config.report_builder_config.account_labels
    check(
        recipient_acc_no in account_labels,
        f"the seeded transfer's recipient_acc_no {recipient_acc_no!r} is not "
        f"a key of ACCOUNT_LABELS ({sorted(account_labels)}); booking it "
        f"would make the daemon's next report build die with a KeyError in "
        f"current_report_builder.apply_positive_transfers",
    )

    database = ksiemgowy.models.KsiemgowyDB(config.database_uri)
    seed_transfer(
        database, overdue, anonymization_key, sender_acc_no, recipient_acc_no
    )
    seed_member(database, sender_acc_no, overdue["member_email"])

    say(
        f"calling ksiemgowy.overdues.notify_about_overdues() - it will send "
        f"through {account.mail_config.login} over the real SMTPS connection "
        f"smtplib.SMTP_SSL('smtp.gmail.com', 465) opens"
    )
    ksiemgowy.overdues.notify_about_overdues(database, account.mail_config)

    row = read_member_row(database, sender_acc_no)
    check(
        row is not None,
        "the member's row disappeared while the notifier was running",
    )
    assert row is not None  # for mypy; check() has already exited otherwise
    say(
        f"done; notify_overdue_no_earlier_than is now "
        f"{row['notify_overdue_no_earlier_than']!r}"
    )


if __name__ == "__main__":
    sys.exit(main())
