#!/usr/bin/env python3
"""Pings a healthcheck URL whenever mBank reports a transfer matching a rule.

Needs Python 3.11+ and nothing outside of the standard library. The mail
server pipes e-mails to the "receive" command, which only stores them. The
"process" command, run periodically, sends the pings. Example configuration:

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
import dataclasses
import email
import email.message
import html.parser
import logging
import os
import pathlib
import re
import sys
import tempfile
import time
import tomllib
import typing as T
import urllib.request
from decimal import Decimal

LOGGER = logging.getLogger("transfer_pinger")

# Retries have to end at some point: they repeat all pings of an e-mail, which
# could make a payment that has stopped arriving look healthy.
MAX_RETRY_SECONDS = 7 * 24 * 3600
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


def ping(url: str) -> None:
    """Pings the URL, raising an exception unless it responds with success."""
    with urllib.request.urlopen(url, timeout=NETWORK_TIMEOUT_SECONDS):
        pass


def find_rule(transfer: Transfer, rules: list[Rule]) -> Rule | None:
    """Returns the matching rule, raising ValueError if it's ambiguous."""
    matching = [rule for rule in rules if rule.matches(transfer)]
    if len(matching) > 1:
        names = ", ".join(rule.name for rule in matching)
        raise ValueError(f"transfer matches more than one rule: {names}")
    return matching[0] if matching else None


def receive(spool: pathlib.Path, content: bytes) -> None:
    """Durably stores an e-mail. The mail server does not retry a failed
    command, so nothing that could be done later belongs here."""
    with tempfile.NamedTemporaryFile(
        dir=spool / "tmp", suffix=".eml", delete=False
    ) as output:
        output.write(content)
        output.flush()
        os.fchmod(output.fileno(), 0o640)
        os.fsync(output.fileno())
    path = pathlib.Path(output.name)
    path.rename(spool / "new" / path.name)


def process_email(content: bytes, rules: list[Rule]) -> str | None:
    """Pings for all transfers in an e-mail. Returns the name of a directory
    the e-mail should be kept in, or None if it's no longer needed. Raises
    OSError if a ping failed and the e-mail should be retried."""
    entries = find_entries_in_email(email.message_from_bytes(content))
    if not entries:
        return "ignored"
    destination = None
    ping_error = None
    for entry in entries:
        try:
            rule = find_rule(parse_transfer(entry), rules)
            if rule:
                ping(rule.ping_url)
                LOGGER.info("pinged %s", rule.name)
        except ValueError:
            LOGGER.exception("could not handle a transfer")
            destination = "failed"
        except OSError as error:
            LOGGER.error("ping failed: %s", error)
            ping_error = error
    if ping_error:
        raise ping_error
    return destination


def process(spool: pathlib.Path, rules: list[Rule]) -> bool:
    """Processes all stored e-mails. Returns False if anything failed."""
    success = True
    for path in sorted((spool / "new").iterdir()):
        try:
            destination = process_email(path.read_bytes(), rules)
        except OSError:
            success = False
            if time.time() - path.stat().st_mtime < MAX_RETRY_SECONDS:
                continue
            destination = "failed"
        if destination:
            LOGGER.warning("moving %s to %s", path.name, destination)
            path.rename(spool / destination / path.name)
            success = success and destination != "failed"
        else:
            path.unlink()
    return success


def load_rules(config_path: str) -> list[Rule]:
    """Loads rules from a TOML file."""
    with open(config_path, "rb") as config_file:
        config = tomllib.load(config_file)
    return [
        Rule(**{**rule, "amount": Decimal(str(rule["amount"]))})
        for rule in config.get("rules", [])
    ]


def main() -> None:
    """Runs the command given in the arguments."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spool", required=True, type=pathlib.Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("receive")
    commands.add_parser("process").add_argument("--config", required=True)
    args = parser.parse_args()
    logging.basicConfig(level="INFO", format="%(levelname)s: %(message)s")
    if args.command == "receive":
        receive(args.spool, sys.stdin.buffer.read())
    elif not process(args.spool, load_rules(args.config)):
        sys.exit(1)


if __name__ == "__main__":
    main()
