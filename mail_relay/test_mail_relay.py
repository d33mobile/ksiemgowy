"""Tests for mail_relay. E-mails are really signed and verified, with a CA
made for the test; only the SMTP client is replaced."""

import email
import email.policy
import io
import pathlib
import subprocess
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


def openssl(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["openssl", *args], input=data, capture_output=True, check=True
    ).stdout


class MailRelayTestCase(unittest.TestCase):
    keys: pathlib.Path

    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.keys = pathlib.Path(directory.name)
        for name in ("ca", "rogue-ca"):
            openssl(
                *("req", "-x509", "-newkey", "rsa:2048", "-nodes"),
                *("-subj", f"/CN={name}", "-days", "2"),
                *("-keyout", f"{cls.keys}/{name}.key"),
                *("-out", f"{cls.keys}/{name}.pem"),
            )
        for name, ca, address in (
            ("mbank", "ca", "kontakt@mbank.pl"),
            ("stranger", "ca", "kontakt@example.com"),
            ("fake", "rogue-ca", "kontakt@mbank.pl"),
        ):
            openssl(
                *("req", "-x509", "-newkey", "rsa:2048", "-nodes"),
                *("-subj", f"/CN={name}/emailAddress={address}"),
                *("-CA", f"{cls.keys}/{ca}.pem"),
                *("-CAkey", f"{cls.keys}/{ca}.key", "-days", "2"),
                *("-addext", "basicConstraints=critical,CA:FALSE"),
                *("-addext", "extendedKeyUsage=emailProtection"),
                *("-keyout", f"{cls.keys}/{name}.key"),
                *("-out", f"{cls.keys}/{name}.pem"),
            )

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

    def make_email(self, *rows: str, signer: str = "mbank") -> bytes:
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
        signed = openssl(
            *("cms", "-sign", "-signer", f"{self.keys}/{signer}.pem"),
            *("-inkey", f"{self.keys}/{signer}.key"),
            data=inner.as_bytes(),
        )
        return b"From: mBank <kontakt@mbank.pl>\n" + signed

    def run_main(self, content: bytes) -> None:
        argv = ["mail_relay", "--to=out@example.net"]
        argv.append(f"--accounts={self.accounts}")
        argv.append(f"--failed-dir={self.failed_dir}")
        argv.append(f"--ca-file={self.keys}/ca.pem")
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

    def test_emails_not_signed_by_mbank_are_rejected(self) -> None:
        good = self.make_email(FROM_FRIEND)
        for name, content in {
            "unsigned": b"From: kontakt@mbank.pl\n\nmBank: Przelew",
            "other signer": self.make_email(FROM_FRIEND, signer="stranger"),
            "untrusted CA": self.make_email(FROM_FRIEND, signer="fake"),
            "modified": good.replace(b"powiadomienie", b"Powiadomienie"),
        }.items():
            with self.subTest(name):
                self.assertNotEqual(content, good)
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

    def test_short_account_numbers_are_rejected(self) -> None:
        self.accounts.write_text("81089394")
        with self.assertRaises(ValueError):
            mail_relay.load_accounts(self.accounts)


if __name__ == "__main__":
    unittest.main()
