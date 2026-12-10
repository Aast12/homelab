"""The Sure client against a stand-in for Sure's API.

    cd windmill && python -m unittest discover -s tests
"""

import datetime as dt
import io
import json
import os
import unittest
import urllib.error
from decimal import Decimal
from unittest.mock import patch

from f.finance import sure
from f.finance.importer import Purchase, Statement, Transaction, Valuation
from fake_sure import FakeApi

ACCOUNT = "00000000-0000-4000-8000-0000000000aa"
D = dt.date


def purchase(day, quantity, ticker="BRIQMX"):
    return Purchase(D(2026, 11, day), ticker, Decimal(quantity), Decimal(1))


def stored(date, qty, ticker="BRIQMX"):
    return {"date": date, "qty": qty, "security": {"ticker": ticker}}


class Transactions(unittest.TestCase):
    def test_each_transaction_is_posted_with_its_nature_from_the_sign(self):
        api = FakeApi()
        new = api.post_transactions(ACCOUNT, "acme", [
            Transaction(D(2026, 11, 2), "Pay", Decimal("2.00"), "a note", "id-1"),
            Transaction(D(2026, 11, 3), "Coffee", Decimal("-4.50"), external_id="id-2")])
        self.assertEqual(new, (2, 0))
        self.assertEqual([b["transaction"] for b in api.bodies("/api/v1/transactions")], [
            {"account_id": ACCOUNT, "currency": "MXN", "source": "acme", "date": "2026-11-02", "amount": "2.00",
             "nature": "income", "name": "Pay", "notes": "a note", "external_id": "id-1"},
            {"account_id": ACCOUNT, "currency": "MXN", "source": "acme", "date": "2026-11-03", "amount": "4.50",
             "nature": "expense", "name": "Coffee", "notes": None, "external_id": "id-2"}])

    def test_an_external_id_sure_already_has_counts_as_already_there(self):
        api = FakeApi()
        rows = [Transaction(D(2026, 11, 2), "Pay", Decimal(1), external_id="id-1")]
        self.assertEqual(api.post_transactions(ACCOUNT, "acme", rows), (1, 0))
        self.assertEqual(api.post_transactions(ACCOUNT, "acme", rows), (0, 1))

    def test_a_failed_write_is_not_swallowed(self):
        with patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError("u", 500, "", {}, io.BytesIO())):
            with self.assertRaisesRegex(RuntimeError, "Sure POST /api/v1/transactions: HTTP 500"):
                sure.Sure("http://sure.invalid", "key").post_transactions(
                    ACCOUNT, "acme", [Transaction(D(2026, 11, 2), "Pay", Decimal(1), external_id="x")])

    def test_the_account_type_is_what_sure_says(self):
        self.assertEqual(FakeApi("depository").account_type(ACCOUNT), "depository")
        self.assertEqual(FakeApi(None).account_type(ACCOUNT), None)


class Purchases(unittest.TestCase):
    def test_each_purchase_is_a_buy_at_its_price(self):
        api = FakeApi()
        self.assertEqual(api.post_purchases(ACCOUNT, [purchase(2, "2.00"), purchase(5, "4900.00")]), (2, 0))
        self.assertEqual(api.posts, [("POST", "/api/v1/trades", {"trade": {
            "account_id": ACCOUNT, "date": date, "type": "buy", "qty": qty, "price": "1",
            "manual_ticker": "BRIQMX", "currency": "MXN"}}) for date, qty in (("2026-11-02", "2.00"), ("2026-11-05", "4900.00"))])

    def test_trades_the_account_already_has_are_not_bought_again_across_pages(self):
        api = FakeApi()
        api.page_size = 1
        api.trades = [stored("2026-11-02", "2.0"), stored("2026-11-05", "4900", "OTRO"), stored("2026-11-05", "4900.00")]
        self.assertEqual(api.post_purchases(ACCOUNT, [purchase(2, "2.00"), purchase(5, "4900.00")]), (0, 2))
        self.assertEqual(api.posts, [])
        self.assertEqual(api.gets[-1].rsplit("=", 1)[1], "3")

    def test_trades_of_another_security_date_or_amount_do_not_count(self):
        api = FakeApi()
        api.trades = [stored("2026-11-05", "4900.00", "OTRO"), stored("2026-11-06", "4900.00"),
                      stored("2026-11-02", "2.01"), {"date": "2026-11-06", "qty": "4900.00"}]
        self.assertEqual(api.post_purchases(ACCOUNT, [purchase(2, "2.00"), purchase(6, "4900.00", "OTRO")]), (2, 0))

    def test_identical_purchases_on_one_day_are_matched_by_how_many_the_account_has(self):
        api = FakeApi()
        self.assertEqual(api.post_purchases(ACCOUNT, [purchase(1, "100.00")] * 2), (2, 0))
        self.assertEqual(api.post_purchases(ACCOUNT, [purchase(1, "100.00")] * 3), (1, 2))
        self.assertEqual(api.post_purchases(ACCOUNT, [purchase(1, "100.00")] * 3), (0, 3))
        self.assertEqual(len(api.trades), 3)

    def test_a_failure_part_way_is_finished_by_sending_the_same_purchases_again(self):
        api = FakeApi()
        api.fail_trade_at = 1
        both = [purchase(2, "2.00"), purchase(5, "4900.00")]
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            api.post_purchases(ACCOUNT, both)
        api.fail_trade_at = None
        self.assertEqual(api.post_purchases(ACCOUNT, both), (1, 1))
        self.assertEqual([t["qty"] for t in api.trades], ["2.00", "4900.00"])


def statement(opening="1000.00", closing="1209.75"):
    return Statement(b"%PDF-x", "Nu Débito 2026-09-01 a 2026-09-30.pdf", D(2026, 9, 1), D(2026, 9, 30),
                     None if opening is None else Decimal(opening), Decimal(closing))


class Statements(unittest.TestCase):
    def test_the_pdf_is_filed_under_its_name_and_what_sure_got_wrong_or_left_blank_is_corrected(self):
        api = FakeApi(read={"period_start_on": None, "period_end_on": None, "opening_balance": "1000.0", "closing_balance": "1209.7"})
        filed = api.file_statement(ACCOUNT, statement())
        self.assertEqual(api.posts[0], ("POST", "/api/v1/account_statements", {
            "filename": "Nu Débito 2026-09-01 a 2026-09-30.pdf", "pdf": b"%PDF-x"}))
        self.assertEqual(api.posts[1], ("PATCH", "/api/v1/account_statements/st1", {
            "expected_account_id": ACCOUNT, "statement": {
                "period_start_on": "2026-09-01", "period_end_on": "2026-09-30", "closing_balance": "1209.75", "currency": "MXN"}}))
        self.assertEqual(filed["corrected"], {"start": (None, "2026-09-01"), "end": (None, "2026-09-30"),
                                              "closing": ("1209.7", "1209.75")})
        self.assertEqual(filed["read"], {"opening": "1000.0", "closing": "1209.7"})
        self.assertEqual((filed["read_from"], filed["already_there"]), (["pdf_text"], False))

    def test_nothing_to_correct_writes_nothing_more(self):
        api = FakeApi(read={"period_start_on": "2026-09-01", "period_end_on": "2026-09-30",
                            "opening_balance": "1000", "closing_balance": "1209.75"}, duplicate=True)
        filed = api.file_statement(ACCOUNT, statement())
        self.assertEqual(len(api.posts), 1)
        self.assertEqual((filed["corrected"], filed["already_there"]), ({}, True))

    def test_an_opening_balance_that_is_left_to_sure_is_not_sent(self):
        api = FakeApi(read={})
        filed = api.file_statement(ACCOUNT, statement(opening=None))
        self.assertNotIn("opening_balance", api.posts[1][2]["statement"])
        self.assertNotIn("opening", filed["corrected"])

    def test_filing_errors_stop_before_anything_else(self):
        for status in (404, 503):
            with self.subTest(status=status):
                api = FakeApi(statement_status=status)
                with self.assertRaisesRegex(RuntimeError, str(status)):
                    api.file_statement(ACCOUNT, statement())
                self.assertEqual(len(api.posts), 1)

    def test_a_statement_without_an_id_is_an_error(self):
        api = FakeApi(read={"id": None})
        with self.assertRaisesRegex(RuntimeError, "filed statement ID"):
            api.file_statement(ACCOUNT, statement())
        self.assertEqual(len(api.posts), 1)

    def test_a_statement_filed_under_another_account_is_refused(self):
        for account in (None, {"id": "another"}):
            api = FakeApi(read={"account": account}, duplicate=True)
            with self.subTest(account=account), self.assertRaisesRegex(sure.Refused, "different or unassigned Sure account"):
                api.file_statement(ACCOUNT, statement())
            self.assertEqual(len(api.posts), 1)


class Valuations(unittest.TestCase):
    def test_the_valuation_is_an_upsert(self):
        api = FakeApi()
        api.upsert_valuation(ACCOUNT, Valuation(D(2026, 9, 30), Decimal("1209.75"), "Saldo"))
        self.assertEqual(api.posts, [("POST", "/api/v1/valuations", {"upsert": True, "valuation": {
            "account_id": ACCOUNT, "date": "2026-09-30", "amount": "1209.75", "notes": "Saldo"}})])


class Variables(unittest.TestCase):
    def test_a_variable_is_read_from_the_finance_folder_of_the_workspace(self):
        seen = []

        def urlopen(request, timeout):
            seen.append((request.full_url, request.get_header("Authorization"), timeout))
            return io.BytesIO(json.dumps("the value").encode())
        env = {"BASE_INTERNAL_URL": "http://wm", "WM_WORKSPACE": "homelab", "WM_TOKEN": "t"}
        with patch.dict(os.environ, env), patch("urllib.request.urlopen", urlopen):
            self.assertEqual(sure.variable("briq"), "the value")
        self.assertEqual(seen, [("http://wm/api/w/homelab/variables/get_value/f/finance/briq", "Bearer t", 10)])


if __name__ == "__main__":
    unittest.main()
