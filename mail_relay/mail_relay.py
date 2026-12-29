#!/usr/bin/env python3
"""Passes an e-mail from stdin through transform() and sends the result on.

Meant to be used as a chasquid pipe alias, together with a second alias that
chasquid forwards to the final recipient, retrying if needed:

    in-SECRET: | /usr/local/bin/mail_relay --to=out-SECRET@example.com
    out-SECRET: someone@example.net
"""

import argparse
import email
import email.policy
import smtplib
import sys
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

SMTP_TIMEOUT_SECONDS = 20


def transform(msg: EmailMessage) -> EmailMessage | None:
    """Edit this one. Returns the e-mail to send, or None to drop it."""
    subject = msg["Subject"] or ""
    if "spam" in subject.lower():
        return None
    del msg["Subject"]
    msg["Subject"] = f"[relay] {subject}"
    return msg


def replace_sender(msg: EmailMessage, address: str) -> None:
    """Sends from our own domain, replies still go to the original sender.
    Pretending to be the original sender would fail DMARC checks."""
    original = str(msg["From"] or "")
    name = parseaddr(original)[0] or parseaddr(original)[1]
    if original and "Reply-To" not in msg:
        msg["Reply-To"] = original
    for header in ("From", "Sender", "DKIM-Signature", "Return-Path"):
        del msg[header]
    msg["From"] = formataddr((f"{name} via relay", address))


def main() -> None:
    """Relays a single e-mail."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--to", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=25)
    args = parser.parse_args()

    msg = email.message_from_binary_file(
        sys.stdin.buffer, policy=email.policy.SMTP
    )
    assert isinstance(msg, EmailMessage)
    result = transform(msg)
    if result is None:
        return
    replace_sender(result, "relay@" + args.to.rpartition("@")[2])

    with smtplib.SMTP(
        args.host, args.port, timeout=SMTP_TIMEOUT_SECONDS
    ) as smtp:
        # The empty envelope sender prevents bounces and mail loops.
        smtp.sendmail("", [args.to], result.as_bytes())


if __name__ == "__main__":
    main()
