#!/usr/bin/env python3
"""Pings a healthcheck URL whenever mBank reports a transfer matching a rule.

Meant to be run periodically, e.g. from cron. Needs Python 3.11+ and nothing
outside of the standard library. Example configuration:

    state_path = "/var/lib/transfer_pinger/state.sqlite"

    [imap]
    server = "imap.gmail.com"
    login = "me@example.com"
    password = "secret"          # for GMail, use an app password:
                                 # https://myaccount.google.com/apppasswords
    filter = '(FROM "kontakt@mbank.pl")'

    [[rules]]
    name = "rent"
    direction = "out"
    account = "81089394"         # your own account, as shown in the e-mails
    amount = "800.00"
    person = '^SPOLDZIELNIA'     # optional regex
    title = '^CZYNSZ'            # optional regex; mBank truncates titles
    ping_url = "https://hc-ping.com/your-uuid"
"""

import argparse
import contextlib
import dataclasses
import datetime
import email
import email.message
import html.parser
import imaplib
import logging
import re
import sqlite3
import ssl
import sys
import tomllib
import typing as T
import urllib.request
from decimal import Decimal

LOGGER = logging.getLogger("transfer_pinger")

# Older e-mails are ignored: pinging for them would make a payment that has
# stopped arriving look healthy.
MAX_EMAIL_AGE_DAYS = 7
NETWORK_TIMEOUT_SECONDS = 30

ENTRY_PREFIX = "mBank: "
TRANSFER_PREFIX = "Przelew "
AMOUNT = r"-?\d[\d ]*,\d{2}"
TRANSFER_RE = re.compile(
    r"Przelew (?P<direction>przych|wych)\."
    r" z rach\. (?P<sender>[0-9.]+)"
    r" na rach\. (?P<recipient>[0-9.]+)"
    rf" kwota (?P<amount>{AMOUNT}) PLN"
    r" (?:od|dla) (?P<person>[^;]+);"
    r"(?: (?P<title>.*?);)?"
    rf" Dost\. {AMOUNT} PLN"
)

Direction = T.Literal["in", "out"]
DIRECTIONS: dict[str, Direction] = {"przych": "in", "wych": "out"}


@dataclasses.dataclass(frozen=True)
class Transfer:
    """A single transfer, `account` being the user's own side of it."""

    direction: Direction
    account: str
    amount: Decimal
    person: str
    title: str


@dataclasses.dataclass(frozen=True)
class Rule:
    """Describes which transfers should ping a given URL."""

    name: str
    direction: Direction
    account: str
    amount: Decimal
    ping_url: str
    person: str = ""
    title: str = ""

    def __post_init__(self) -> None:
        if self.direction not in DIRECTIONS.values():
            raise ValueError(f"{self.name}: direction must be in or out")

    def matches(self, transfer: Transfer) -> bool:
        """Checks whether the transfer meets all of the criteria."""
        return (
            self.direction == transfer.direction
            and self.account == transfer.account
            and self.amount == transfer.amount
            and re.search(self.person, transfer.person) is not None
            and re.search(self.title, transfer.title) is not None
        )


class TextExtractor(html.parser.HTMLParser):
    """Collects the text of an HTML document, ignoring its structure."""

    def __init__(self) -> None:
        super().__init__()
        self.chunks: list[str] = []

    def handle_data(self, data: str) -> None:
        self.chunks.append(data)


def parse_transfer(entry: str) -> Transfer:
    """Parses a transfer description, raising ValueError if it's unknown."""
    match = TRANSFER_RE.match(entry)
    if not match:
        raise ValueError(f"unrecognized transfer format: {entry[:200]!r}")
    direction = DIRECTIONS[match["direction"]]
    return Transfer(
        direction=direction,
        account=match["recipient" if direction == "in" else "sender"],
        amount=Decimal(match["amount"].replace(" ", "").replace(",", ".")),
        person=match["person"],
        title=match["title"] or "",
    )


def find_transfer_entries(html_text: str) -> list[str]:
    """Returns raw descriptions of all transfers mentioned in the document."""
    extractor = TextExtractor()
    extractor.feed(html_text)
    extractor.close()
    text = " ".join(" ".join(extractor.chunks).split())
    entries = text.split(ENTRY_PREFIX)[1:]
    return [entry for entry in entries if entry.startswith(TRANSFER_PREFIX)]


def decode_html(part: email.message.Message) -> str:
    """Decodes the attachment, whose charset may only be known to the HTML."""
    payload = part.get_payload(decode=True)
    assert isinstance(payload, bytes)
    declared = re.search(rb"charset=[\"']?([\w-]+)", payload)
    charset = part.get_content_charset() or (
        declared[1].decode() if declared else "utf-8"
    )
    return payload.decode(charset, errors="replace")


def find_entries_in_email(msg: email.message.Message) -> list[str]:
    """Returns transfer descriptions from the first attachment with any."""
    for part in msg.walk():
        if part.get_content_type() == "text/html" and part.get_filename():
            entries = find_transfer_entries(decode_html(part))
            if entries:
                return entries
    return []


def fetch_recent_emails(
    imap_config: dict[str, str],
) -> T.Iterator[email.message.Message]:
    """Yields recent e-mails, leaving their read/unread status untouched."""
    since = datetime.date.today() - datetime.timedelta(days=MAX_EMAIL_AGE_DAYS)
    with imaplib.IMAP4_SSL(
        imap_config["server"],
        # imaplib does not verify certificates unless given a context.
        ssl_context=ssl.create_default_context(),
        timeout=NETWORK_TIMEOUT_SECONDS,
    ) as imap:
        imap.login(imap_config["login"], imap_config["password"])
        imap.select("INBOX", readonly=True)
        _, found = imap.search(
            None, imap_config["filter"], "SINCE", since.strftime("%d-%b-%Y")
        )
        for number in found[0].split():
            _, response = imap.fetch(number, "(BODY.PEEK[])")
            content = response[0]
            if not isinstance(content, tuple):
                raise OSError(f"could not fetch e-mail {number!r}")
            yield email.message_from_bytes(content[1])


def ping(url: str) -> None:
    """Pings the URL, raising an exception unless it responds with success."""
    with urllib.request.urlopen(url, timeout=NETWORK_TIMEOUT_SECONDS):
        pass


def handle_entry(entry: str, rules: list[Rule]) -> None:
    """Pings the URL of the rule matching a transfer, if there is any."""
    transfer = parse_transfer(entry)
    matching = [rule for rule in rules if rule.matches(transfer)]
    if len(matching) > 1:
        names = ", ".join(rule.name for rule in matching)
        raise ValueError(f"transfer matches more than one rule: {names}")
    for rule in matching:
        ping(rule.ping_url)
        LOGGER.info("pinged %s", rule.name)


def handle_email(
    msg: email.message.Message, rules: list[Rule], state: sqlite3.Connection
) -> bool:
    """Handles transfers not handled so far. Returns False if any failed;
    those are going to be retried during the next run."""
    success = True
    for position, entry in enumerate(find_entries_in_email(msg)):
        key = (msg["Message-ID"] or msg["Date"], position)
        if state.execute(
            "SELECT 1 FROM handled WHERE message_id = ? AND position = ?", key
        ).fetchone():
            continue
        try:
            handle_entry(entry, rules)
            with state:
                state.execute("INSERT INTO handled VALUES (?, ?)", key)
        except (ValueError, OSError):
            LOGGER.exception("could not handle transfer %r", key)
            success = False
    return success


def run(config: dict[str, T.Any]) -> bool:
    """Checks the mailbox once. Returns False if anything failed."""
    rules = [
        Rule(**{**rule, "amount": Decimal(str(rule["amount"]))})
        for rule in config["rules"]
    ]
    success = True
    with contextlib.closing(sqlite3.connect(config["state_path"])) as state:
        state.execute(
            "CREATE TABLE IF NOT EXISTS handled (message_id TEXT NOT NULL,"
            " position INTEGER NOT NULL, PRIMARY KEY (message_id, position))"
        )
        for msg in fetch_recent_emails(config["imap"]):
            success = handle_email(msg, rules, state) and success
    return success


def main() -> None:
    """Loads the configuration and checks the mailbox once."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    logging.basicConfig(level="INFO")
    with open(args.config, "rb") as config_file:
        config = tomllib.load(config_file)
    sys.exit(0 if run(config) else 1)


if __name__ == "__main__":
    main()
