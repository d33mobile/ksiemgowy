#!/usr/bin/env python3
"""Relays mBank notifications, keeping only transfers of listed accounts.

Reads an e-mail from stdin and checks that mBank signed it (S/MIME). Then it
builds a new e-mail with only the transfers whose source or target account is
listed, so nothing else can leak. Nothing is sent if there are none. Needs
Python 3.11+ and the openssl command.

Meant to be used as a chasquid pipe alias, together with a second alias that
chasquid forwards to the final recipient, retrying if needed:

    in-SECRET: | mail_relay --to=out-SECRET@example.com --accounts=F --failed-dir=D
    out-SECRET: someone@example.net

F lists full, 26-digit account numbers, one per line. chasquid does not retry
a failed pipe, so e-mails that were rejected or not fully understood are
stored in D.
"""  # noqa: E501

import argparse
import dataclasses
import email
import email.message
import email.policy
import email.utils
import html
import html.parser
import pathlib
import re
import smtplib
import subprocess
import sys
import tempfile
import traceback
from email.message import EmailMessage

SMTP_TIMEOUT_SECONDS = 20
OPENSSL_TIMEOUT_SECONDS = 5
SIGNER = "kontakt@mbank.pl"
DEFAULT_CA_FILE = "/etc/ssl/certs/ca-certificates.crt"

ACCOUNT_DIGITS = 26
ENTRY_PREFIX = "mBank: "
TRANSFER_PREFIX = "Przelew "
AMOUNT = r"-?\d[\d ]*,\d{2}"
TRANSFER_RE = re.compile(
    r"Przelew (?:przych|wych)\."
    r" z rach\. (?P<sender>[0-9.]+)"
    r" na rach\. (?P<recipient>[0-9.]+)"
    rf" kwota {AMOUNT} PLN (?:od|dla) [^;]+;"
    rf"(?: .*?;)? Dost\. {AMOUNT} PLN"
)
TIME_RE = re.compile(r"(\d{2}:\d{2}) $")
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


@dataclasses.dataclass(frozen=True)
class Row:
    """A transfer, described the way mBank did it."""

    time: str
    description: str


class TextExtractor(html.parser.HTMLParser):
    """Collects the text of an HTML document, ignoring its structure."""

    def __init__(self) -> None:
        super().__init__()
        self.chunks: list[str] = []

    def handle_data(self, data: str) -> None:
        self.chunks.append(data)


def verify_signature(content: bytes, ca_file: str) -> bytes:
    """Returns the part of the e-mail that was signed by mBank. Raises
    ValueError if there is none. Headers of the e-mail are not signed."""
    with tempfile.TemporaryDirectory() as directory:
        signer = f"{directory}/signer.pem"
        signed = f"{directory}/signed.eml"
        verified = subprocess.run(
            ["openssl", "cms", "-verify", "-CAfile", ca_file, "-no-CApath"]
            + ["-signer", signer, "-out", signed],
            input=content,
            capture_output=True,
            timeout=OPENSSL_TIMEOUT_SECONDS,
        )
        if verified.returncode != 0:
            reason = verified.stderr.decode(errors="replace")
            raise ValueError(f"no valid signature: {reason}")
        addresses = subprocess.run(
            ["openssl", "x509", "-in", signer, "-noout", "-email"],
            capture_output=True,
            check=True,
            timeout=OPENSSL_TIMEOUT_SECONDS,
        ).stdout.decode()
        if SIGNER not in addresses.split():
            raise ValueError(f"signed by somebody else: {addresses!r}")
        return pathlib.Path(signed).read_bytes()


def load_accounts(path: pathlib.Path) -> list[str]:
    """Loads account numbers, allowing spaces and # comments."""
    accounts = []
    for line in path.read_text(encoding="utf-8").splitlines():
        account = "".join(line.split("#")[0].split())
        if not account:
            continue
        if not re.fullmatch(rf"[0-9]{{{ACCOUNT_DIGITS}}}", account):
            raise ValueError(f"not a full account number: {account!r}")
        accounts.append(account)
    return accounts


def is_listed(shown: str, accounts: list[str]) -> bool:
    """Checks an account number shortened by mBank, which is either the last
    digits, or the first and the last ones: 81089394 or 3511...075800."""
    prefix, dots, suffix = shown.rpartition("...")
    if "." in prefix or "." in suffix or (dots and not prefix):
        raise ValueError(f"unknown account number format: {shown!r}")
    return any(
        account.startswith(prefix) and account.endswith(suffix)
        for account in accounts
    )


def get_text(signed: bytes) -> str:
    """Returns the text of the first attachment that mentions transfers, or
    an empty string."""
    msg = email.message_from_bytes(signed)
    for part in msg.walk():
        if part.get_content_type() != "text/html" or not part.get_filename():
            continue
        payload = part.get_payload(decode=True)
        assert isinstance(payload, bytes)
        declared = re.search(rb"charset=[\"']?([\w-]+)", payload)
        charset = part.get_content_charset() or (
            declared[1].decode() if declared else "utf-8"
        )
        extractor = TextExtractor()
        extractor.feed(payload.decode(charset))
        extractor.close()
        text = " ".join(" ".join(extractor.chunks).split())
        if ENTRY_PREFIX + TRANSFER_PREFIX in text:
            return text
    return ""


def select_rows(text: str, accounts: list[str]) -> tuple[list[Row], int]:
    """Returns transfers of the listed accounts and the number of transfers
    that could not be understood."""
    rows = []
    unknown = 0
    chunks = text.split(ENTRY_PREFIX)
    for before, entry in zip(chunks, chunks[1:]):
        if not entry.startswith(TRANSFER_PREFIX):
            continue
        time = TIME_RE.search(before)
        match = TRANSFER_RE.match(entry)
        if not time or not match:
            unknown += 1
            continue
        if is_listed(match["sender"], accounts) or is_listed(
            match["recipient"], accounts
        ):
            rows.append(Row(time[1], ENTRY_PREFIX + match[0]))
    return rows, unknown


def build_email(date: str, rows: list[Row], sender: str) -> EmailMessage:
    """Builds a new e-mail that resembles the one from mBank enough to be
    understood by the same parsers."""
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = email.utils.formataddr(("mBank via relay", sender))
    msg["To"] = "undisclosed-recipients:;"
    msg["Subject"] = f"mBank - przelewy z {date}"
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(
        domain=sender.rpartition("@")[2]
    )
    msg.set_content(
        "\n".join(f"{date} {row.time} {row.description}" for row in rows)
    )
    table = "\n".join(
        f"<tr><td>{row.time}</td><td>{html.escape(row.description)}</td></tr>"
        for row in rows
    )
    filename = f"Powiadomienie e-mail z {date}.htm"
    msg.add_attachment(
        '<html><head><meta charset="utf-8"></head><body>\n'
        f'<h5 class="znaki">{date}</h5>\n<table>\n{table}\n</table>\n'
        "</body></html>\n",
        subtype="html",
        filename=filename,
        params={"name": filename},
    )
    return msg


def relay(content: bytes, args: argparse.Namespace) -> None:
    """Relays a single e-mail. Raises an exception if anything about it was
    not understood, but only after sending what was."""
    accounts = load_accounts(args.accounts)
    text = get_text(verify_signature(content, args.ca_file))
    if not text:
        return
    rows, unknown = select_rows(text, accounts)
    if rows:
        date = DATE_RE.search(text.split(ENTRY_PREFIX)[0])
        if not date:
            raise ValueError("transfers without a date")
        msg = build_email(date[0], rows, "relay@" + args.to.split("@")[1])
        with smtplib.SMTP(
            args.host, args.port, timeout=SMTP_TIMEOUT_SECONDS
        ) as smtp:
            # The empty envelope sender prevents bounces and mail loops.
            smtp.sendmail("", [args.to], msg.as_bytes())
    if unknown:
        raise ValueError(f"{unknown} transfers in an unknown format")


def main() -> None:
    """Relays an e-mail from stdin, storing it if that fails."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--to", required=True)
    parser.add_argument("--accounts", required=True, type=pathlib.Path)
    parser.add_argument("--failed-dir", required=True, type=pathlib.Path)
    parser.add_argument("--ca-file", default=DEFAULT_CA_FILE)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=25)
    args = parser.parse_args()

    content = sys.stdin.buffer.read()
    try:
        relay(content, args)
    except Exception:  # whatever happened, the e-mail must not be lost
        traceback.print_exc()
        with tempfile.NamedTemporaryFile(
            dir=args.failed_dir, suffix=".eml", delete=False
        ) as output:
            output.write(content)


if __name__ == "__main__":
    main()
