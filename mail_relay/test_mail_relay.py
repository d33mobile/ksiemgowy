"""Tests for mail_relay. Only the SMTP client is replaced."""

import email
import email.policy
import io
import pathlib
import tempfile
import unittest
import unittest.mock
from email.message import EmailMessage

import mail_relay

OWN = "56 1140 2004 0000 3902 8108 9394"
FRIEND = "35110000000000000000075800"
OTHER = "11112222333344445555666677"

FROM_FRIEND = (
    "mBank: Przelew przych. z rach. 3511...075800 na rach. 81089394"
    " kwota 200,00 PLN od JAN &amp; SYN; SKŁADKA CZŁO...; Dost. 796,03 PLN"
)
TO_STRANGER = (
    "mBank: Przelew wych. z rach. 99999999 na rach. 7777...888888"
    " kwota 1 300,00 PLN dla TAJNE; SEKRET; Dost. 5,03 PLN"
)
CARD = "mBank: Płatność kartą 5,00 PLN TAJNE; Dost. 1,00 PLN"
UNKNOWN = "mBank: Przelew natychmiastowy TAJNE 5,00 PLN"


HEADERS = (
    b"Received: from a.example (a.example [192.0.2.1])\r\n"
    b"\tby b.example;  Mon, 28 Dec 2026 07:00:00 +0100\r\n"
    b"Message-ID: <original@mbank.pl>\r\n"
    b"Date: Mon, 28 Dec 2026 07:00:00 +0100\r\n"
    b"Subject: mBank -  powiadomienie e-mail\r\n"
    b"From: mBank <kontakt@mbank.pl>\r\n"
    b"X-Custom: =?utf-8?q?=C5=BC?=\r\n"
)


class MailRelayTestCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.failed_dir = pathlib.Path(directory.name) / "failed"
        self.failed_dir.mkdir()
        self.accounts = pathlib.Path(directory.name) / "accounts"
        self.accounts.write_text(f"# mine\n{OWN}\n\n")
        patcher = unittest.mock.patch("smtplib.SMTP")
        self.smtp_class = patcher.start()
        self.addCleanup(patcher.stop)
        self.sendmail = self.smtp_class().__enter__().sendmail

    def make_email(self, *rows: str) -> bytes:
        table = "".join(
            f"<tr><td>0{i}:50</td><td>{row}</td></tr>"
            for i, row in enumerate(rows)
        )
        inner = EmailMessage(policy=email.policy.SMTP)
        inner.set_content("Witamy")
        inner.add_attachment(
            f"<h1>2026-12-28</h1><table>{table}</table>",
            subtype="html",
            filename="powiadomienie.htm",
        )
        return HEADERS + inner.as_bytes()

    def run_main(self, content: bytes, *args: str) -> None:
        argv = ["mail_relay", "--to=out@example.net"]
        argv.append(f"--accounts={self.accounts}")
        argv.append(f"--failed-dir={self.failed_dir}")
        argv.extend(args)
        stdin = unittest.mock.Mock(buffer=io.BytesIO(content))
        with (
            unittest.mock.patch("sys.argv", argv),
            unittest.mock.patch("sys.stdin", stdin),
            unittest.mock.patch("traceback.print_exc"),
        ):
            mail_relay.main()

    def failed(self) -> list[bytes]:
        return [path.read_bytes() for path in self.failed_dir.iterdir()]

    def sent_text(self) -> str:
        """Decodes everything in the only e-mail that was sent."""
        self.sendmail.assert_called_once()
        sender, recipients, content = self.sendmail.call_args.args
        self.assertEqual((sender, recipients), ("", ["out@example.net"]))
        msg = email.message_from_bytes(content, policy=email.policy.default)
        parts = [part.get_content() for part in msg.iter_parts()]
        return "\n".join([str(msg.items()), *parts])

    def test_only_listed_rows_are_sent(self) -> None:
        self.run_main(self.make_email(TO_STRANGER, FROM_FRIEND, CARD))
        text = self.sent_text()
        self.assertIn(f"<td>01:50</td><td>{FROM_FRIEND}</td>", text)
        self.assertIn("2026-12-28", text)
        for secret in ("TAJNE", "SEKRET", "99999999", "888888"):
            self.assertNotIn(secret, text)
        self.assertEqual(self.failed(), [])

    def test_either_side_can_be_listed(self) -> None:
        for account, expected in ((OWN, 1), (FRIEND, 1), (OTHER, 0)):
            with self.subTest(account=account):
                self.sendmail.reset_mock()
                self.accounts.write_text(account)
                self.run_main(self.make_email(FROM_FRIEND))
                self.assertEqual(self.sendmail.call_count, expected)
                self.assertEqual(self.failed(), [])

    def test_email_without_transfers_is_dropped(self) -> None:
        self.run_main(self.make_email(CARD))
        self.sendmail.assert_not_called()
        self.assertEqual(self.failed(), [])

    def test_original_headers_are_unchanged(self) -> None:
        for newline in (b"\r\n", b"\n"):
            with self.subTest(newline=newline):
                self.sendmail.reset_mock()
                content = self.make_email(FROM_FRIEND)
                self.run_main(content.replace(b"\r\n", newline))
                sent = self.sendmail.call_args.args[2]
                self.assertTrue(sent.startswith(HEADERS))
                headers = sent.split(b"\r\n\r\n")[0].lower()
                self.assertEqual(headers.count(b"content-type:"), 1)
                self.assertEqual(headers.count(b"mime-version:"), 1)

    def test_sample_email(self) -> None:
        docs = pathlib.Path(__file__).parent.parent / "docs"
        content = (docs / "przykladowy_zalacznik_mbanku.eml").read_bytes()
        self.run_main(content)
        text = self.sent_text()
        self.assertIn("2021-05-07 01:50 mBank: Przelew przych.", text)
        self.assertIn("mBank - powiadomienie e-mail", text)
        self.assertEqual(self.failed(), [])

    def test_emails_from_others_are_rejected(self) -> None:
        good = self.make_email(FROM_FRIEND)
        sender = b"From: mBank <kontakt@mbank.pl>\r\n"
        for name, replacement in {
            "missing": b"",
            "other": b"From: kontakt@mbank.pl <x@example.com>\r\n",
            "two": sender + b"From: x@example.com\r\n",
        }.items():
            with self.subTest(name):
                content = good.replace(sender, replacement)
                self.run_main(content)
                self.sendmail.assert_not_called()
                self.assertIn(content, self.failed())

    def test_unknown_format_is_kept_and_the_rest_is_sent(self) -> None:
        content = self.make_email(UNKNOWN, FROM_FRIEND)
        self.run_main(content)
        text = self.sent_text()
        self.assertIn("SKŁADKA", text)
        self.assertNotIn("TAJNE", text)
        self.assertEqual(self.failed(), [content])

    def test_email_is_kept_if_sending_fails(self) -> None:
        self.sendmail.side_effect = OSError
        content = self.make_email(FROM_FRIEND)
        self.run_main(content)
        self.assertEqual(self.failed(), [content])

    def test_every_email_is_archived_unchanged(self) -> None:
        archive = self.failed_dir.parent / "archive"
        archive.mkdir()
        contents = [
            self.make_email(FROM_FRIEND, TO_STRANGER),
            self.make_email(CARD).replace(b"\r\n", b"\n"),
            b"From: x@example.com\r\n\r\nnot from mBank \xff",
        ]
        for content in contents:
            self.run_main(content, f"--archive-dir={archive}")
        paths = list(archive.glob("*.eml"))
        self.assertCountEqual([p.read_bytes() for p in paths], contents)
        self.sendmail.assert_called_once()
        self.assertEqual(self.failed(), contents[2:])

    def test_email_is_kept_if_archiving_fails(self) -> None:
        content = self.make_email(FROM_FRIEND)
        self.run_main(content, "--archive-dir=/nonexistent")
        self.assertEqual(self.failed(), [content])

    def test_short_account_numbers_are_rejected(self) -> None:
        self.accounts.write_text("81089394")
        with self.assertRaises(ValueError):
            mail_relay.load_accounts(self.accounts)


if __name__ == "__main__":
    unittest.main()
