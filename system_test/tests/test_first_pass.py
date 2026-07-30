"""Phase 1 of the ksiemgowy system test: what one pass of the real daemon did
to the real world.

By the time these tests run, ksiemgowyd has started against a mailbox holding
a single mBank notification and has logged the end of a full pass. Each test
below picks one of the five things the daemon promises to do with such a
notification and checks it against the service that would have to have been
touched for the promise to be kept - not against a mock, and not against the
daemon's own log output.
"""

import time
import typing as T

import pytest
import yaml


def test_transfer_is_booked_anonymized(
    db_rows: T.Callable[..., T.List[T.Dict[str, T.Any]]],
    expected: T.Dict[str, T.Any],
) -> None:
    """Proves that the daemon read the mBank notification off a real IMAP
    server, recognised it as an incoming transfer to the account it watches,
    and wrote it to a real PostgreSQL - with every personal field replaced by
    its sha256 hash, which is the anonymization promise the README makes.
    """
    rows = db_rows("SELECT * FROM bank_actions ORDER BY id")
    assert len(rows) == 1, (
        f"expected the single fixture transfer to produce exactly one "
        f"bank_actions row, got {len(rows)}: {rows}"
    )
    row = rows[0]
    transfer = expected["in_transfer"]

    assert row["action_type"] == transfer["action_type"], (
        f"the fixture is an incoming transfer, but it was booked as "
        f"{row['action_type']!r}"
    )
    assert row["amount_pln"] == pytest.approx(expected["amount_in"]), (
        f"expected the transfer's amount {expected['amount_in']} PLN, got "
        f"{row['amount_pln']}"
    )
    for column in ("sender_acc_no", "recipient_acc_no", "in_person"):
        assert row[column] == transfer[column], (
            f"{column} should be the anonymized value "
            f"{transfer[column]!r} (sha256 of the plaintext plus the "
            f"configured pepper), got {row[column]!r}"
        )

    # The other half of the promise: not merely that the hashes are right, but
    # that the plaintext is nowhere in the row at all.
    for name, secret in expected["plaintext"].items():
        for column, value in row.items():
            assert secret not in str(value), (
                f"the plaintext {name} {secret!r} leaked into "
                f"bank_actions.{column} = {value!r}; the database must only "
                f"ever hold anonymized values"
            )


def test_email_is_marked_as_handled(
    db_rows: T.Callable[..., T.List[T.Dict[str, T.Any]]]
) -> None:
    """Proves that the daemon recorded the notification it consumed, which is
    what keeps the next pass from booking the same transfer twice."""
    rows = db_rows("SELECT * FROM observed_email_ids ORDER BY id")
    assert len(rows) == 1, (
        f"exactly one e-mail was there to be handled, so exactly one "
        f"observed_email_ids row should exist, got {len(rows)}: {rows}"
    )


def test_confirmation_mail_is_delivered(
    wait_for_message: T.Callable[..., T.Any],
    decode_body: T.Callable[[T.Any], str],
    expected: T.Dict[str, T.Any],
    mail_account: T.Dict[str, T.Any],
) -> None:
    """Proves the whole outgoing mail path really works: the daemon
    authenticated against a real SMTP server over implicit TLS on 465, the
    server accepted and delivered the message, and it can be read back over a
    real IMAP session as the configured user."""
    subject = expected["mail"]["confirmation_subject"]
    message = wait_for_message(subject)

    login = mail_account["IMAP_LOGIN"]
    assert message["From"] == login, (
        f"the confirmation should be sent from the configured login "
        f"{login!r}, its From is {message['From']!r}"
    )
    assert message["To"] == login, (
        f"nobody registered an address for this sender account, so the "
        f"confirmation should go back to {login!r}, its To is "
        f"{message['To']!r}"
    )

    body = decode_body(message)
    amount = str(expected["amount_in"])
    assert amount in body, (
        f"the confirmation should tell the sender which amount was booked "
        f"({amount}), its body is:\n{body}"
    )


def test_report_is_pushed_to_the_git_remote(
    homepage: T.Any, expected: T.Dict[str, T.Any]
) -> None:
    """Proves that the daemon cloned the real repository over SSH with its
    deploy key, regenerated the financial report from what it had just booked,
    and pushed exactly one commit back - the update the homepage renders."""
    git_expected = expected["git"]

    assert homepage.commit_count() == 2, (
        f"the seeded repository had one commit and the daemon should have "
        f"added exactly one, so HEAD should be the second commit; the log "
        f"is:\n{homepage.log('--format=%h %an <%ae> %s')}"
    )
    seed = yaml.safe_load(
        homepage.read(git_expected["dues_file_path"], revision="HEAD~1")
    )
    assert (
        seed["dues_last_updated"] == git_expected["seed_dues_last_updated"]
    ), (
        "the commit below HEAD should be the untouched seed, but its report "
        f"is dated {seed['dues_last_updated']!r}"
    )

    subject = homepage.log("-1", "--format=%s").strip()
    assert subject == git_expected["commit_message"], (
        f"expected the commit message {git_expected['commit_message']!r}, "
        f"got {subject!r}"
    )
    author = homepage.log("-1", "--format=%an <%ae>").strip()
    expected_author = (
        f"{git_expected['author_name']} <{git_expected['author_email']}>"
    )
    assert author == expected_author, (
        f"expected the commit to be authored by {expected_author!r}, got "
        f"{author!r}"
    )

    report = yaml.safe_load(homepage.read(git_expected["dues_file_path"]))
    for key, wanted in expected["report"].items():
        assert report[key] == wanted, (
            f"{git_expected['dues_file_path']}: expected {key} to be "
            f"{wanted!r}, got {report[key]!r}; the whole pushed report is:\n"
            f"{report}"
        )


def test_metrics_reach_the_carbon_sink(
    wait_for_metric: T.Callable[..., T.List[T.Any]],
    expected: T.Dict[str, T.Any],
) -> None:
    """Proves that the daemon also reported the pass to a real Graphite
    endpoint, speaking the carbon plaintext protocol over a plain TCP socket.

    Metrics are looked up by name, never by position: each one is sent on its
    own connection and the sink handles connections in separate threads, so
    their order in the log is not defined.
    """
    graphite = expected["graphite"]
    wanted = {
        graphite["metric_total_lastmonth"]: expected["report"][
            "dues_total_lastmonth"
        ],
        graphite["metric_num_subscribers"]: expected["report"][
            "dues_num_subscribers"
        ],
    }
    now = int(time.time())

    for metric, value in wanted.items():
        lines = wait_for_metric(metric)
        assert len(lines) == 1, (
            f"one pass of the daemon should report {metric} exactly once, "
            f"the carbon sink recorded it {len(lines)} times: {lines}"
        )
        line = lines[0]
        assert line.value == pytest.approx(value), (
            f"expected {metric} to be reported as {value}, the carbon sink "
            f"received {line.value}"
        )
        # A plausible unix timestamp: this pass happened within the last day
        # and cannot be in the future by more than clock jitter between the
        # containers.
        assert now - 86400 <= line.timestamp <= now + 60, (
            f"{metric} was reported with timestamp {line.timestamp}, which "
            f"is not a plausible unix time for a pass that just happened "
            f"(now is {now})"
        )
