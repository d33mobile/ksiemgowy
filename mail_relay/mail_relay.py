#!/usr/bin/env python3
"""Passes an e-mail from stdin through transform() and sends the result on.

Meant to be used as a chasquid pipe alias, together with a second alias that
chasquid forwards to the final recipient, retrying if needed:

    in-SECRET: | mail_relay --to=out-SECRET@example.com --failed-dir=DIR
    out-SECRET: someone@example.net

chasquid does not retry a failed pipe, so an e-mail that could not be handled
is stored in DIR. To retry it, pass it to this script again.
"""

import argparse
import email
import email.policy
import pathlib
import smtplib
import sys
import tempfile
import traceback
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


def relay(content: bytes, to: str, host: str, port: int) -> None:
    """Relays a single e-mail."""
    msg = email.message_from_bytes(content, policy=email.policy.SMTP)
    assert isinstance(msg, EmailMessage)
    result = transform(msg)
    if result is None:
        return
    replace_sender(result, "relay@" + to.rpartition("@")[2])
    with smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS) as smtp:
        # The empty envelope sender prevents bounces and mail loops.
        smtp.sendmail("", [to], result.as_bytes())


def main() -> None:
    """Relays an e-mail from stdin, storing it if that fails."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--to", required=True)
    parser.add_argument("--failed-dir", required=True, type=pathlib.Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=25)
    args = parser.parse_args()

    content = sys.stdin.buffer.read()
    try:
        relay(content, args.to, args.host, args.port)
    except Exception:  # transform() is user code and may raise anything
        traceback.print_exc()
        with tempfile.NamedTemporaryFile(
            dir=args.failed_dir, suffix=".eml", delete=False
        ) as output:
            output.write(content)


if __name__ == "__main__":
    main()
