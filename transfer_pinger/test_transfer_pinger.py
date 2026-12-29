"""Tests for transfer_pinger. Pings go to a real local HTTP server and the
state is a real SQLite file; only the IMAP connection is replaced."""

import email
import http.server
import pathlib
import tempfile
import threading
import tomllib
import typing as T
import unittest
import unittest.mock
from decimal import Decimal

import transfer_pinger

DOCS = pathlib.Path(__file__).parent.parent / "docs"
SAMPLE_EMAIL = (DOCS / "przykladowy_zalacznik_mbanku.eml").read_bytes()
SAMPLE_TRANSFER = transfer_pinger.Transfer(
    direction="in",
    account="81089394",
    amount=Decimal("200"),
    person="JACEK WIELEMBOREK UL",
    title="SKŁADKA CZŁO...",
)


def make_entry(
    *,
    direction: str = "wych",
    amount: str = "800,00",
    title: str = " CZYNSZ;",
    balance: str = "796,03",
) -> str:
    return (
        f"Przelew {direction}. z rach. 81089394 na rach. 3511...075800"
        f" kwota {amount} PLN dla SPOLDZIELNIA;{title} Dost. {balance} PLN"
    )


class ParserTestCase(unittest.TestCase):
    def test_sample_email(self) -> None:
        msg = email.message_from_bytes(SAMPLE_EMAIL)
        entries = transfer_pinger.find_entries_in_email(msg)
        self.assertEqual(
            [transfer_pinger.parse_transfer(entry) for entry in entries],
            [SAMPLE_TRANSFER],
        )

    def test_multiple_entries_split_by_inline_tags(self) -> None:
        first, second = make_entry(), make_entry(amount="1,00")
        html_text = (
            f"<tr><td>01:50</td><td>mBank: {first}</td></tr>"
            "<tr><td>02:00</td><td>mBank: Karta 5,00 PLN</td></tr>"
            f"<tr><td>02:50</td><td>mBank: <b>{second}</b></td></tr>"
        )
        entries = transfer_pinger.find_transfer_entries(html_text)
        self.assertEqual(
            [transfer_pinger.parse_transfer(e).amount for e in entries],
            [Decimal("800"), Decimal("1")],
        )

    def test_amount_and_balance_variants(self) -> None:
        for amount, balance, expected in [
            ("1200,00", "5796,03", "1200"),
            ("1 200,50", "5 796,03", "1200.5"),
            ("800,00", "-50,00", "800"),
        ]:
            with self.subTest(amount=amount, balance=balance):
                entry = make_entry(amount=amount, balance=balance)
                transfer = transfer_pinger.parse_transfer(entry)
                self.assertEqual(transfer.amount, Decimal(expected))

    def test_missing_title(self) -> None:
        transfer = transfer_pinger.parse_transfer(make_entry(title=""))
        self.assertEqual(transfer.title, "")

    def test_unknown_format_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            transfer_pinger.parse_transfer("Przelew natychmiastowy 5,00 PLN")


class RuleTestCase(unittest.TestCase):
    def test_every_criterion_has_to_match(self) -> None:
        rule = {
            "name": "dues",
            "direction": "in",
            "account": "81089394",
            "amount": Decimal("200.00"),
            "ping_url": "",
            "person": "^JACEK",
            "title": "^SKŁADKA",
        }
        self.assertTrue(transfer_pinger.Rule(**rule).matches(SAMPLE_TRANSFER))
        for field, value in {
            "direction": "out",
            "account": "1",
            "amount": Decimal("200.01"),
            "person": "^WIELEMBOREK",
            "title": "^CZYNSZ",
        }.items():
            with self.subTest(field=field):
                other = transfer_pinger.Rule(**{**rule, field: value})
                self.assertFalse(other.matches(SAMPLE_TRANSFER))

    def test_invalid_direction_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            transfer_pinger.Rule("x", "przych", "1", Decimal(1), "")


class RunTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.pings: list[str] = []
        self.status = 200
        test_case = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                test_case.pings.append(self.path)
                self.send_response(test_case.status)
                self.end_headers()

            def log_message(self, *args: T.Any) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        state_dir = tempfile.TemporaryDirectory()
        self.addCleanup(state_dir.cleanup)
        self.rule = {
            "name": "dues",
            "direction": "in",
            "account": "81089394",
            "amount": "200.00",
            "ping_url": f"http://127.0.0.1:{server.server_port}/dues",
        }
        self.config: dict[str, T.Any] = {
            "state_path": f"{state_dir.name}/state.sqlite",
            "imap": {},
            "rules": [self.rule],
        }

    def run_once(self) -> bool:
        with unittest.mock.patch.object(
            transfer_pinger,
            "fetch_recent_emails",
            return_value=[email.message_from_bytes(SAMPLE_EMAIL)],
        ):
            return transfer_pinger.run(self.config)

    def test_pings_only_once(self) -> None:
        self.assertTrue(self.run_once())
        self.assertTrue(self.run_once())
        self.assertEqual(self.pings, ["/dues"])

    def test_different_amount_does_not_ping(self) -> None:
        self.rule["amount"] = "199.99"
        self.assertTrue(self.run_once())
        self.assertEqual(self.pings, [])

    def test_failed_ping_is_retried(self) -> None:
        self.status = 500
        with self.assertLogs("transfer_pinger", "ERROR"):
            self.assertFalse(self.run_once())
        self.status = 200
        self.assertTrue(self.run_once())
        self.assertEqual(self.pings, ["/dues", "/dues"])

    def test_ambiguous_rules_ping_nothing(self) -> None:
        self.config["rules"].append({**self.rule, "name": "duplicate"})
        with self.assertLogs("transfer_pinger", "ERROR"):
            self.assertFalse(self.run_once())
        self.assertEqual(self.pings, [])


class ConfigExampleTestCase(unittest.TestCase):
    def test_documented_example_is_valid(self) -> None:
        assert transfer_pinger.__doc__
        example = transfer_pinger.__doc__.split("configuration:\n")[1]
        config = tomllib.loads(example)
        for rule in config["rules"]:
            transfer_pinger.Rule(**rule)


if __name__ == "__main__":
    unittest.main()
