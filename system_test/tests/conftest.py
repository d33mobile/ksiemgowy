"""Fixtures shared by the ksiemgowy system test's assertions.

Everything here observes the *real* services the daemon has just been talking
to: PostgreSQL through psycopg2, dovecot through imaplib over IMAPS, the bare
repository through a real `git clone` over SSH, and the carbon sink through
the log file it shares with this container. Nothing in this directory imports
or patches the application - the assertions look at the running system strictly
from the outside, the way a human would.

Every input is read from the environment the daemon itself was handed:

* ``config.yaml`` - the very file bind-mounted into the daemon, so the tests
  log into exactly the mailbox the daemon polls,
* ``expected.json`` - the values ``tools/prepare_env.py`` computed for this
  run (anonymized hashes, today's date, subjects, endpoints),
* the container's environment - where the two files above are mounted.

No literal is spelled out a second time here; a test that hardcoded, say, the
mailbox password would keep passing after prepare_env.py stopped agreeing with
the daemon.
"""

# A fixture is requested by declaring a parameter of its name, so fixtures
# shadowing each other's names is how pytest is meant to be used.
# pylint: disable=redefined-outer-name

import collections
import datetime
import email
import email.header
import email.message
import imaplib
import json
import os
import pathlib
import subprocess
import time
import typing as T

import psycopg2
import psycopg2.extras
import pytest
import yaml

# How long a fixture waits for something the daemon does asynchronously (mail
# delivery through postfix, the carbon sink writing its log). Long enough for a
# loaded machine, short enough that a broken run reports rather than hangs.
#
# Overridable with KSIEMGOWY_POLL_TIMEOUT_S (seconds), which run.sh forwards
# into this container through docker-compose.yml. The effective value and the
# default are printed in pytest's header on every run, so a report can never be
# read without knowing how patient the run was.
DEFAULT_POLL_TIMEOUT_S = 60.0
POLL_TIMEOUT_ENV_VAR = "KSIEMGOWY_POLL_TIMEOUT_S"
DEFAULT_TIMEOUT_S = float(
    os.environ.get(POLL_TIMEOUT_ENV_VAR) or DEFAULT_POLL_TIMEOUT_S
)
POLL_INTERVAL_S = 0.5


def pytest_report_header() -> str:
    """Reports the one knob this suite has, next to pytest's own header."""
    return (
        f"poll_until timeout: {DEFAULT_TIMEOUT_S:g}s (default "
        f"{DEFAULT_POLL_TIMEOUT_S:g}s, override with {POLL_TIMEOUT_ENV_VAR})"
    )


# A single carbon plaintext line: "metric value timestamp".
GraphiteLine = collections.namedtuple(
    "GraphiteLine", ["metric", "value", "timestamp"]
)


def _env_path(name: str) -> pathlib.Path:
    """Returns a path handed to this container through the environment.

    Failing loudly here beats every test failing later with a confusing
    FileNotFoundError."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"the {name} environment variable is not set; the tests service "
            f"in system_test/docker-compose.yml is supposed to set it"
        )
    return pathlib.Path(value)


def poll_until(
    description: str,
    probe: T.Callable[[], T.Any],
    timeout: float = DEFAULT_TIMEOUT_S,
    on_timeout: T.Optional[T.Callable[[], str]] = None,
) -> T.Any:
    """Polls ``probe`` until it returns something truthy and returns that.

    Fails the test - never hangs, never sleeps blindly - once ``timeout``
    seconds have passed, quoting ``on_timeout()`` so that the report says what
    the world looked like instead of only what was hoped for."""
    deadline = time.monotonic() + timeout
    while True:
        result = probe()
        if result:
            return result
        if time.monotonic() >= deadline:
            detail = f"\n{on_timeout()}" if on_timeout is not None else ""
            pytest.fail(
                f"timed out after {timeout:g}s waiting for "
                f"{description}{detail}"
            )
        time.sleep(POLL_INTERVAL_S)


# --------------------------------------------------------------------------
# Handing an observation from one phase to the next
# --------------------------------------------------------------------------
#
# Every phase runs in its own throwaway container and remembers nothing, so a
# later phase can only compare against what an earlier one saw if the value
# travels through run.sh: the earlier phase writes it into the observations
# directory (the one writable mount this container has), run.sh reads the file
# and passes the value to the later phase's container as an environment
# variable. That is the same route KSIEMGOWY_PRE_RESTART_HEAD takes in phase 2,
# except that there it is run.sh itself that makes the observation.


@pytest.fixture(scope="session")
def record_observation() -> T.Callable[[str, str], None]:
    """Returns a helper that persists a value this phase observed, under the
    given name, for run.sh to hand to a later phase."""

    def _record(name: str, value: str) -> None:
        directory = _env_path("KSIEMGOWY_OBSERVATIONS_DIR")
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(value, encoding="utf-8")

    return _record


@pytest.fixture(scope="session")
def observed_postponement() -> str:
    """The ``notify_overdue_no_earlier_than`` value phase 3a read out of the
    database, as phase 3a itself rendered it (``datetime.isoformat()``).

    Handed to this container by run.sh. Missing means the phase was started by
    hand rather than by run.sh, which is worth saying plainly - the alternative
    is an assertion that compares against an empty string."""
    value = os.environ.get("KSIEMGOWY_POSTPONED_TO")
    if not value:
        raise RuntimeError(
            "KSIEMGOWY_POSTPONED_TO is not set; run.sh is supposed to read "
            "the value phase 3a recorded and pass it to this phase with "
            "`docker compose run -e KSIEMGOWY_POSTPONED_TO=...`"
        )
    return value


# --------------------------------------------------------------------------
# The two files that describe this run
# --------------------------------------------------------------------------


@pytest.fixture(scope="session")
def expected() -> T.Dict[str, T.Any]:
    """Everything tools/prepare_env.py computed for this run: the anonymized
    hashes the database should contain, today's date, the subjects the
    application emits, the endpoints of every service."""
    return json.loads(
        _env_path("KSIEMGOWY_EXPECTED_JSON").read_text(encoding="utf-8")
    )


@pytest.fixture(scope="session")
def daemon_config() -> T.Dict[str, T.Any]:
    """The configuration file the daemon under test is running with, read from
    the same bind mount. Credentials taken from here are, by construction, the
    ones the daemon uses."""
    return yaml.safe_load(
        _env_path("KSIEMGOWY_CONFIG_YAML").read_text(encoding="utf-8")
    )


@pytest.fixture(scope="session")
def mail_account(daemon_config: T.Dict[str, T.Any]) -> T.Dict[str, T.Any]:
    """The single mail account the daemon polls, as configured."""
    accounts = daemon_config["ACCOUNTS"]
    assert len(accounts) == 1, (
        f"the system test assumes exactly one configured account, "
        f"config.yaml has {len(accounts)}"
    )
    return accounts[0]


# --------------------------------------------------------------------------
# PostgreSQL
# --------------------------------------------------------------------------


@pytest.fixture(scope="session")
def db(expected: T.Dict[str, T.Any]) -> T.Iterator[T.Any]:
    """A psycopg2 connection to the real PostgreSQL the daemon writes to."""
    database = expected["database"]
    connection = psycopg2.connect(
        host=database["host"],
        port=database["port"],
        user=database["user"],
        password=database["password"],
        dbname=database["name"],
    )
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture(scope="session")
def db_rows(db: T.Any) -> T.Callable[..., T.List[T.Dict[str, T.Any]]]:
    """Runs a query against the real database and returns its rows as
    dictionaries keyed by column name."""

    def _rows(query: str, *params: T.Any) -> T.List[T.Dict[str, T.Any]]:
        with db.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(query, params or None)
            return [dict(row) for row in cur.fetchall()]

    return _rows


@pytest.fixture(scope="session")
def overdue_member_row(
    db_rows: T.Callable[..., T.List[T.Dict[str, T.Any]]],
    expected: T.Dict[str, T.Any],
) -> T.Callable[[], T.Dict[str, T.Any]]:
    """Returns a helper that reads the sender_acc_no_to_email row that
    tools/trigger_overdues.py seeded, straight out of the real database.

    Phase 3 asserts on ``notify_overdue_no_earlier_than`` in this row: it is
    where models.KsiemgowyDB.postpone_next_notification() records that a
    reminder has just gone out and must not go out again for a few days."""

    def _row() -> T.Dict[str, T.Any]:
        sender_acc_no = expected["overdue"]["sender_acc_no"]
        rows = db_rows(
            "SELECT * FROM sender_acc_no_to_email WHERE sender_acc_no = %s",
            sender_acc_no,
        )
        assert len(rows) == 1, (
            f"tools/trigger_overdues.py should have registered exactly one "
            f"member under the anonymized account number {sender_acc_no!r}, "
            f"the database holds {len(rows)} such rows: {rows}"
        )
        return rows[0]

    return _row


@pytest.fixture(scope="session")
def postponement_window(
    expected: T.Dict[str, T.Any]
) -> T.Callable[[], T.Tuple[datetime.datetime, datetime.datetime]]:
    """Returns a helper computing the interval that
    ``notify_overdue_no_earlier_than`` must fall into after **exactly one**
    postponement.

    models.KsiemgowyDB.postpone_next_notification() adds three days and five
    hours to the moment the reminder went out, which is a little before now.
    An hour of slack at the lower end covers a slow phase and a little clock
    skew between the containers; it is still an order of magnitude less than
    the distance to where a second postponement would have landed, so the
    window really does tell one reminder from two."""

    def _window() -> T.Tuple[datetime.datetime, datetime.datetime]:
        overdue = expected["overdue"]
        postponement = datetime.timedelta(
            days=overdue["postpone_days"], hours=overdue["postpone_hours"]
        )
        now = datetime.datetime.now()
        return (
            now + postponement - datetime.timedelta(hours=1),
            now + postponement + datetime.timedelta(minutes=1),
        )

    return _window


# --------------------------------------------------------------------------
# IMAP
# --------------------------------------------------------------------------


def _decode_header(raw: T.Optional[str]) -> str:
    """Decodes a possibly RFC 2047-encoded header into plain text."""
    if raw is None:
        return ""
    parts = []
    for chunk, charset in email.header.decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts)


def _fetch_mailbox(
    imap: imaplib.IMAP4_SSL,
) -> T.List[email.message.Message]:
    """Returns every message currently in the mailbox, parsed.

    Goes through IMAP SEARCH/FETCH rather than through the maildir on purpose:
    the daemon's own FETCH moves the fixture from ``new/`` to ``cur/``, so any
    assertion that walked one of those directories would miss half the mail.
    The re-SELECT is what makes newly delivered messages visible."""
    status, _ = imap.select("inbox")
    assert status == "OK", f"IMAP SELECT inbox failed: {status}"
    status, data = imap.search(None, "ALL")
    assert status == "OK", f"IMAP SEARCH ALL failed: {status}"
    messages = []
    for message_id in data[0].split():
        status, parts = imap.fetch(message_id, "(RFC822)")
        assert status == "OK", f"IMAP FETCH {message_id!r} failed: {status}"
        for part in parts:
            if isinstance(part, tuple):
                messages.append(email.message_from_bytes(part[1]))
    return messages


@pytest.fixture(scope="session")
def imap(
    mail_account: T.Dict[str, T.Any], expected: T.Dict[str, T.Any]
) -> T.Iterator[imaplib.IMAP4_SSL]:
    """A real IMAPS session with the real dovecot, logged in as the account the
    daemon is configured with. A self-signed certificate is fine here for the
    same reason it is fine for the application: imaplib.IMAP4_SSL builds its
    context with ssl._create_stdlib_context(), which verifies neither the chain
    nor the hostname."""
    connection = imaplib.IMAP4_SSL(
        mail_account["IMAP_SERVER"], int(expected["mail"]["imap_port"])
    )
    connection.login(mail_account["IMAP_LOGIN"], mail_account["IMAP_PASSWORD"])
    try:
        yield connection
    finally:
        try:
            connection.logout()
        except OSError:
            pass


@pytest.fixture(scope="session")
def mailbox_subjects(
    imap: imaplib.IMAP4_SSL,
) -> T.Callable[[], T.List[str]]:
    """Lists the subjects currently in the mailbox; used to explain a failure
    to find a particular one."""

    def _subjects() -> T.List[str]:
        return [_decode_header(msg["Subject"]) for msg in _fetch_mailbox(imap)]

    return _subjects


@pytest.fixture(scope="session")
def wait_for_message(
    imap: imaplib.IMAP4_SSL, mailbox_subjects: T.Callable[[], T.List[str]]
) -> T.Callable[..., email.message.Message]:
    """Returns a helper that polls the mailbox over IMAP until a message with
    the given subject shows up, and returns it parsed."""

    def _wait(
        subject: str, timeout: float = DEFAULT_TIMEOUT_S
    ) -> email.message.Message:
        def probe() -> T.Optional[email.message.Message]:
            for message in _fetch_mailbox(imap):
                if _decode_header(message["Subject"]) == subject:
                    return message
            return None

        def report() -> str:
            return f"the mailbox currently holds: {mailbox_subjects()}"

        return poll_until(
            f"an e-mail with subject {subject!r}", probe, timeout, report
        )

    return _wait


@pytest.fixture(scope="session")
def decode_body() -> T.Callable[[email.message.Message], str]:
    """Returns a helper that decodes the text parts of a (possibly multipart)
    message into one string, honouring the transfer encoding and charset the
    application picked."""

    def _decode(message: email.message.Message) -> str:
        chunks = []
        for part in message.walk():
            if part.get_content_maintype() != "text":
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            chunks.append(payload.decode(charset, errors="replace"))
        return "\n".join(chunks)

    return _decode


@pytest.fixture(scope="session")
def count_reminders(
    wait_for_message: T.Callable[..., email.message.Message],
    mailbox_subjects: T.Callable[[], T.List[str]],
    expected: T.Dict[str, T.Any],
) -> T.Callable[[], T.Tuple[int, T.List[str]]]:
    """Returns a helper counting the overdue reminders in the mailbox, and
    handing back the whole subject list for the failure message.

    It waits for the first reminder before counting: polling for an *absence*
    can never terminate, so the honest way to assert that no second reminder
    was sent is to establish that the first one has arrived and only then
    count. Otherwise a delivery that was merely slow would look exactly like
    successful suppression."""

    def _count() -> T.Tuple[int, T.List[str]]:
        subject = expected["overdue"]["subject"]
        wait_for_message(subject)
        subjects = mailbox_subjects()
        return subjects.count(subject), subjects

    return _count


# --------------------------------------------------------------------------
# git over SSH
# --------------------------------------------------------------------------


class Checkout:
    """A working copy of the repository the daemon pushes to, cloned over real
    SSH with the daemon's own deploy key."""

    def __init__(self, path: pathlib.Path, env: T.Dict[str, str]) -> None:
        self.path = path
        self._env = env

    def git(self, *args: str) -> str:
        """Runs a git command in the checkout and returns its stdout."""
        result = subprocess.run(
            ["git", "-C", str(self.path), *args],
            env=self._env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (
            f"`git {' '.join(args)}` failed with exit code "
            f"{result.returncode}:\n{result.stderr}"
        )
        return result.stdout

    def log(self, *args: str) -> str:
        """Reads the history, e.g. log('-1', '--format=%s')."""
        return self.git("log", *args)

    def commit_count(self) -> int:
        """How many commits the checked out branch has."""
        return int(self.git("rev-list", "--count", "HEAD").strip())

    def read(self, relative_path: str, revision: str = "HEAD") -> str:
        """Returns the contents of a tracked file at a given revision."""
        return self.git("show", f"{revision}:{relative_path}")


@pytest.fixture(scope="session")
def clone_homepage(
    expected: T.Dict[str, T.Any], tmp_path_factory: pytest.TempPathFactory
) -> T.Callable[[], Checkout]:
    """Returns a helper that clones the bare repository into a fresh temporary
    directory over SSH, using the same deploy key and the same host key policy
    the daemon uses (homepage_updater.git_cloned), and hands back a Checkout.
    """

    def _clone() -> Checkout:
        destination = tmp_path_factory.mktemp("homepage")
        key_path = _env_path("KSIEMGOWY_DEPLOY_KEY")
        env = dict(os.environ)
        env["GIT_SSH_COMMAND"] = (
            f"ssh -i {key_path} -o IdentitiesOnly=yes "
            f"-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"
        )
        url = expected["git"]["url"]
        result = subprocess.run(
            ["git", "clone", url, str(destination)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (
            f"cloning {url} with the deploy key {key_path} failed with exit "
            f"code {result.returncode}:\n{result.stderr}"
        )
        return Checkout(destination, env)

    return _clone


@pytest.fixture(scope="session")
def homepage(clone_homepage: T.Callable[[], Checkout]) -> Checkout:
    """One clone of the repository the daemon pushed to, shared by the tests
    that only read it."""
    return clone_homepage()


# --------------------------------------------------------------------------
# The carbon sink
# --------------------------------------------------------------------------


@pytest.fixture(scope="session")
def graphite_lines() -> T.Callable[[], T.List[GraphiteLine]]:
    """Returns a helper that parses everything the carbon sink has recorded so
    far into (metric, value, timestamp) triples.

    Never assert on the order of lines belonging to *different* metrics: the
    application opens one connection per metric and the sink handles each in
    its own thread, so a later metric can perfectly well be written first.
    Look metrics up by name instead (see metric_lines below)."""

    def _lines() -> T.List[GraphiteLine]:
        path = _env_path("KSIEMGOWY_GRAPHITE_LOG")
        if not path.exists():
            return []
        parsed = []
        for number, raw in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if not raw.strip():
                continue
            fields = raw.split()
            assert len(fields) == 3, (
                f"{path}:{number}: expected a carbon plaintext line "
                f"'metric value timestamp', got {raw!r}"
            )
            metric, value, timestamp = fields
            try:
                parsed.append(
                    GraphiteLine(metric, float(value), int(timestamp))
                )
            except ValueError as error:
                pytest.fail(
                    f"{path}:{number}: unparseable line {raw!r}: {error}"
                )
        return parsed

    return _lines


@pytest.fixture(scope="session")
def wait_for_metric(
    graphite_lines: T.Callable[[], T.List[GraphiteLine]]
) -> T.Callable[..., T.List[GraphiteLine]]:
    """Returns a helper that polls the carbon sink's log until a metric of the
    given name has been recorded, and returns every line carrying that name.

    Polling is needed even after the daemon logged the end of a pass: the
    metrics are uploaded by maybe_update() *after* maybe_update_dues() logged
    'done', so the two can be a moment apart."""

    def _wait(
        metric: str, timeout: float = DEFAULT_TIMEOUT_S
    ) -> T.List[GraphiteLine]:
        def probe() -> T.List[GraphiteLine]:
            return [line for line in graphite_lines() if line.metric == metric]

        def report() -> str:
            return (
                f"the carbon sink has recorded: "
                f"{[line.metric for line in graphite_lines()]}"
            )

        return poll_until(
            f"the metric {metric!r} to reach the carbon sink",
            probe,
            timeout,
            report,
        )

    return _wait
