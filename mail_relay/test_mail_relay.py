"""Tests for mail_relay. Only the SMTP client is replaced."""

import email
import email.policy
import io
import pathlib
import tempfile
import unittest
import unittest.mock

import mail_relay

EMAIL = """From: Jan <jan@example.com>
Subject: {subject}
Content-Type: text/plain; charset=utf-8

Treść
"""


class MailRelayTestCase(unittest.TestCase):
    def setUp(self) -> None:
        failed_dir = tempfile.TemporaryDirectory()
        self.addCleanup(failed_dir.cleanup)
        self.failed_dir = pathlib.Path(failed_dir.name)
        patcher = unittest.mock.patch("smtplib.SMTP")
        self.smtp_class = patcher.start()
        self.addCleanup(patcher.stop)
        self.sendmail = self.smtp_class().__enter__().sendmail

    def run_main(self, subject: str) -> bytes:
        content = EMAIL.format(subject=subject).encode()
        argv = ["mail_relay", "--to=out@example.net"]
        argv.append(f"--failed-dir={self.failed_dir}")
        stdin = unittest.mock.Mock(buffer=io.BytesIO(content))
        with (
            unittest.mock.patch("sys.argv", argv),
            unittest.mock.patch("sys.stdin", stdin),
            unittest.mock.patch("traceback.print_exc"),
        ):
            mail_relay.main()
        return content

    def failed(self) -> list[bytes]:
        return [path.read_bytes() for path in self.failed_dir.iterdir()]

    def test_transformed_email_is_sent(self) -> None:
        self.run_main("hello")
        sender, recipients, content = self.sendmail.call_args.args
        self.assertEqual((sender, recipients), ("", ["out@example.net"]))
        msg = email.message_from_bytes(content, policy=email.policy.default)
        self.assertEqual(msg["Subject"], "[relay] hello")
        self.assertEqual(msg["From"], "Jan via relay <relay@example.net>")
        self.assertEqual(msg["Reply-To"], "Jan <jan@example.com>")
        self.assertEqual(msg.get_content().strip(), "Treść")
        self.assertEqual(self.failed(), [])

    def test_dropped_email_is_not_sent(self) -> None:
        self.run_main("SPAM")
        self.sendmail.assert_not_called()
        self.assertEqual(self.failed(), [])

    def test_email_is_kept_if_transform_raises(self) -> None:
        with unittest.mock.patch("mail_relay.transform", side_effect=KeyError):
            content = self.run_main("hello")
        self.assertEqual(self.failed(), [content])

    def test_email_is_kept_if_sending_fails(self) -> None:
        self.sendmail.side_effect = OSError
        content = self.run_main("hello")
        self.assertEqual(self.failed(), [content])


if __name__ == "__main__":
    unittest.main()
