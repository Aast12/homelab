"""The import pipeline with stand-in sources and Sure, and with the registered sources.

    cd windmill && python -m unittest discover -s tests
"""

import datetime as dt
import json
import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch

from f.finance import importer, nubank, sure_import
from f.finance.importer import Parsed, Purchase, Refused, Statement, Transaction, Valuation
from fake_sure import FakeApi
from test_briq import ROWS, export
from test_nubank import DEBIT

ACCOUNT = "00000000-0000-4000-8000-0000000000aa"
D = dt.date


def parsed(**kw):
    values = dict(
        label="Acme", start=D(2026, 11, 1), end=D(2026, 11, 30), balance=Decimal("1234.50"), source="acme",
        setting="acme", account_types=("depository",),
        transactions=[Transaction(D(2026, 11, 2), "Pay", Decimal("2.00"), external_id="id-1"),
                      Transaction(D(2026, 11, 3), "Coffee", Decimal("-4.50"), external_id="id-2")])
    return Parsed(**{**values, **kw})


def source(wanted, claims=True, check=None):
    """A source that claims everything (or nothing) and parses to `wanted`."""
    return types.SimpleNamespace(
        claims=lambda file, filename: claims, parse=lambda file: wanted, check=check or (lambda p, s: None))


def run(file=b"data", sources=None, api=None, setting=None, dry_run=False, filename="f.txt"):
    api = api or FakeApi("depository")
    variables = {"acme": json.dumps({"sure_account_id": ACCOUNT}) if setting is None else setting, "sure_api_key": "key"}
    with patch.object(importer, "variable", side_effect=variables.__getitem__) as read, \
            patch.object(importer, "Sure", return_value=api) as client:
        out = importer.run(file, filename, dry_run, sources if sources is not None else (source(parsed()),))
    return out, api, read, client


class Detection(unittest.TestCase):
    def test_no_source_claiming_the_file_refuses_it(self):
        with self.assertRaisesRegex(Refused, "no importer for this file"):
            run(sources=(source(parsed(), claims=False), source(parsed(), claims=False)))
        with self.assertRaisesRegex(Refused, "no importer for this file"):
            run(sources=())

    def test_two_sources_claiming_the_file_refuse_it(self):
        with self.assertRaisesRegex(Refused, "more than one importer"):
            run(sources=(source(parsed()), source(parsed())))

    def test_exactly_one_claiming_source_parses_and_the_others_are_not_asked_to_parse(self):
        other = types.SimpleNamespace(claims=lambda f, n: False, parse=lambda f: 1 / 0, check=lambda p, s: 1 / 0)
        out, *_ = run(sources=(other, source(parsed(label="Chosen"))))
        self.assertTrue(out.startswith("Chosen, "))

    def test_the_claim_sees_the_bytes_and_the_filename(self):
        seen = []
        claiming = types.SimpleNamespace(claims=lambda f, n: seen.append((f, n)) or True, parse=lambda f: parsed(),
                                         check=lambda p, s: None)
        run(b"abc", sources=(claiming,), filename="x.csv", dry_run=True)
        self.assertEqual(seen, [(b"abc", "x.csv")])

    def test_a_refusal_by_a_source_while_claiming_or_parsing_is_not_hidden(self):
        raising = types.SimpleNamespace(claims=lambda f, n: True, parse=lambda f: (_ for _ in ()).throw(Refused("bad file")))
        with self.assertRaisesRegex(Refused, "bad file"):
            run(sources=(raising,))


class Helpers(unittest.TestCase):
    def test_text_is_utf8_with_or_without_bom_or_windows_1252(self):
        for data in ("á".encode(), "á".encode("utf-8-sig"), "á".encode("cp1252")):
            self.assertEqual(importer.decode(data), "á")

    def test_bytes_that_are_neither_are_refused(self):
        for data in (b"\x81", b"a\x8d", b"\x9d"):
            with self.assertRaisesRegex(Refused, "not UTF-8 or Windows-1252"):
                importer.decode(data)

    def test_csv_rows_come_under_the_exact_header(self):
        self.assertEqual(importer.read_csv(b'a,b\r\n1,"x,y"\r\n', ["a", "b"]), [["1", "x,y"]])
        self.assertEqual(importer.read_csv(b"a,b\n", ["a", "b"]), [])

    def test_any_other_header_or_broken_quoting_is_refused(self):
        for data in (b"", b"A,b\n", b"a,b,c\n", b"\n a,b\n", b" a,b\n", b"b,a\n"):
            with self.subTest(data=data), self.assertRaisesRegex(Refused, "Expected the header a,b"):
                importer.read_csv(data, ["a", "b"])
        with self.assertRaisesRegex(Refused, "not valid CSV"):
            importer.read_csv(b'a,b\n"x"y,1\n', ["a", "b"])

    def test_spanish_dates_in_any_case(self):
        for number, month in enumerate("ene feb mar abr may jun jul ago sep oct nov dic".split(), start=1):
            for spelling in (month, month.upper(), month.title()):
                self.assertEqual(importer.spanish_date("07", spelling, "2026"), D(2026, number, 7))

    def test_a_date_that_does_not_exist_is_a_value_error(self):
        for day, month in (("31", "feb"), ("00", "ene"), ("32", "dic")):
            with self.assertRaises(ValueError):
                importer.spanish_date(day, month, "2026")

    def test_money_drops_thousands_separators_and_currency_signs(self):
        for text, value in (("$1,209.75", "1209.75"), (" 5 ", "5.00"), ("0.5", "0.50"), ("-4.5", "-4.50"), ("234.80", "234.80")):
            self.assertEqual(importer.money(text), Decimal(value))
            self.assertEqual(importer.money(text).as_tuple().exponent, -2)

    def test_ids_are_stable_distinct_and_carry_the_prefix(self):
        keys = [("a", 1), ("b", 1), ("a", 1), ("a", 1)]
        ids = importer.occurrence_ids(keys, "acme-")
        self.assertEqual(len(set(ids)), 4)
        self.assertTrue(all(i.startswith("acme-") and len(i) == 29 for i in ids))
        self.assertEqual(ids, importer.occurrence_ids(keys, "acme-"))
        self.assertNotEqual(ids, importer.occurrence_ids(keys, "other-"))

    def test_the_nth_identical_key_keeps_its_id_in_a_longer_list(self):
        short = importer.occurrence_ids([("a",), ("b",), ("a",)], "p-")
        long = importer.occurrence_ids([("a",), ("b",), ("a",), ("c",), ("a",)], "p-")
        self.assertEqual(long[:3], short)


class Dry(unittest.TestCase):
    def test_a_dry_run_reads_no_setting_and_writes_nothing(self):
        out, api, read, client = run(sources=(source(parsed(purchases=[Purchase(D(2026, 11, 2), "ACME", Decimal(5), Decimal(1))])),),
                                     dry_run=True)
        self.assertEqual(out.splitlines(), [
            "Acme, 2026-11-01 a 2026-11-30", "Saldo: $1,234.50", "Movimientos: 2", "Inversiones: 1",
            "(prueba: no se escribió nada en Sure)"])
        self.assertEqual((api.posts, api.gets), ([], []))
        read.assert_not_called()
        client.assert_not_called()

    def test_a_dry_run_still_parses_and_so_refuses_a_bad_file(self):
        raising = types.SimpleNamespace(claims=lambda f, n: True, parse=lambda f: (_ for _ in ()).throw(Refused("bad file")))
        with self.assertRaisesRegex(Refused, "bad file"):
            run(sources=(raising,), dry_run=True)


class Write(unittest.TestCase):
    full = dict(
        purchases=[Purchase(D(2026, 11, 2), "ACME", Decimal("5.00"), Decimal(1))],
        statement=Statement(b"%PDF-x", "s.pdf", D(2026, 11, 1), D(2026, 11, 30), Decimal("1000.00"), Decimal("1234.50")),
        valuation=Valuation(D(2026, 11, 30), Decimal("1234.50"), "Saldo"))

    def test_the_statement_goes_first_then_transactions_purchases_and_the_valuation(self):
        _, api, *_ = run(sources=(source(parsed(**self.full)),), api=FakeApi("depository", read={}))
        self.assertEqual(api.paths(), [
            "/api/v1/account_statements", "/api/v1/account_statements/st1", "/api/v1/transactions", "/api/v1/transactions",
            "/api/v1/trades", "/api/v1/valuations"])

    def test_everything_goes_to_the_account_of_the_setting_and_the_sources_name(self):
        _, api, *_ = run(sources=(source(parsed(**self.full)),), api=FakeApi("depository", read={}),
                         setting=json.dumps({"sure_account_id": ACCOUNT.upper()}))
        self.assertEqual({b["transaction"]["account_id"] for b in api.bodies("/api/v1/transactions")}, {ACCOUNT})
        self.assertEqual({b["transaction"]["source"] for b in api.bodies("/api/v1/transactions")}, {"acme"})
        self.assertEqual(api.bodies("/api/v1/trades")[0]["trade"]["account_id"], ACCOUNT)
        self.assertEqual(api.bodies("/api/v1/valuations")[0]["valuation"]["account_id"], ACCOUNT)
        self.assertEqual(api.gets[0], f"/api/v1/accounts/{ACCOUNT}")

    def test_the_summary_counts_what_is_new_and_what_was_there_for_each_kind(self):
        api = FakeApi("depository", read={})
        out, *_ = run(sources=(source(parsed(**self.full)),), api=api)
        self.assertEqual(out.splitlines()[:4], [
            "Acme, 2026-11-01 a 2026-11-30", "Saldo: $1,234.50", "Movimientos: 2 nuevos, 0 ya estaban", "Inversiones: 1 nuevas, 0 ya estaban"])
        again, *_ = run(sources=(source(parsed(**self.full)),), api=api)
        self.assertEqual(again.splitlines()[2:4], ["Movimientos: 0 nuevos, 2 ya estaban", "Inversiones: 0 nuevas, 1 ya estaban"])

    def test_the_summary_says_what_sure_read_and_what_was_corrected(self):
        api = FakeApi("depository", read={"period_start_on": None, "opening_balance": "1000.0", "closing_balance": "1234.5"})
        out, *_ = run(sources=(source(parsed(**self.full)),), api=api)
        self.assertEqual(out.splitlines()[4:], [
            "Estado de cuenta en Sure: sí", "Sure leyó (pdf_text): saldo inicial 1000.0, saldo final 1234.5",
            "Corregido con lo nuestro: inicio vacío → 2026-11-01, fin vacío → 2026-11-30"])
        out, *_ = run(sources=(source(parsed(**self.full)),), api=FakeApi("depository", duplicate=True, read={
            "period_start_on": "2026-11-01", "period_end_on": "2026-11-30", "opening_balance": "1000", "closing_balance": "1234.50"}))
        self.assertEqual(out.splitlines()[4], "Estado de cuenta en Sure: ya estaba")
        self.assertEqual(out.splitlines()[-1], "Corregido con lo nuestro: nada")

    def test_a_source_with_no_purchases_statement_or_valuation_writes_only_transactions(self):
        out, api, *_ = run()
        self.assertEqual(api.paths(), ["/api/v1/transactions"] * 2)
        self.assertEqual(out.splitlines()[2:], ["Movimientos: 2 nuevos, 0 ya estaban"])
        self.assertEqual(api.gets, [f"/api/v1/accounts/{ACCOUNT}"])


class Guards(unittest.TestCase):
    def test_a_target_of_another_account_type_is_refused_before_anything_is_written(self):
        for kind in ("investment", "other_asset", "credit_card", "", None):
            with self.subTest(kind=kind):
                api = FakeApi(kind)
                with self.assertRaisesRegex(Refused, f"type {kind}; it must be depository"):
                    run(api=api)
                self.assertEqual((api.posts, api.gets), ([], [f"/api/v1/accounts/{ACCOUNT}"]))

    def test_any_of_the_allowed_types_will_do(self):
        out, *_ = run(sources=(source(parsed(account_types=("depository", "credit_card"))),), api=FakeApi("credit_card"))
        self.assertIn("Movimientos: 2 nuevos", out)

    def test_a_bad_setting_stops_before_anything_is_written(self):
        for value in ("", "not json", "[]", "{}", "5", "null", '{"sure_account_id": ""}', '{"sure_account_id": "nope"}',
                      '{"sure_account_id": 5}', '{"sure_account_id": null}', f'{{"sure_account_id": "{ACCOUNT}x"}}'):
            with self.subTest(value=value):
                api = FakeApi("depository")
                with self.assertRaisesRegex(Refused, "setting acme must be a JSON object with sure_account_id"):
                    run(api=api, setting=value)
                self.assertEqual((api.posts, api.gets), ([], []))

    def test_the_sources_own_check_of_the_setting_runs_before_the_account_is_looked_up(self):
        def check(p, setting):
            raise Refused(f"does not match {setting['sure_account_id']}")
        api = FakeApi("depository")
        with self.assertRaisesRegex(Refused, f"does not match {ACCOUNT}"):
            run(sources=(source(parsed(), check=check),), api=api)
        self.assertEqual((api.posts, api.gets), ([], []))

    def test_a_failure_part_way_leaves_the_rest_to_a_second_send(self):
        full = dict(purchases=[Purchase(D(2026, 11, 2), "ACME", Decimal("5.00"), Decimal(1)),
                               Purchase(D(2026, 11, 3), "ACME", Decimal("6.00"), Decimal(1))])
        api = FakeApi("depository")
        api.fail_trade_at = 1
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            run(sources=(source(parsed(**full)),), api=api)
        api.fail_trade_at = None
        out, *_ = run(sources=(source(parsed(**full)),), api=api)
        self.assertEqual(out.splitlines()[2:4], ["Movimientos: 0 nuevos, 2 ya estaban", "Inversiones: 1 nuevas, 1 ya estaban"])


class RegisteredSources(unittest.TestCase):
    def test_every_registered_source_offers_what_the_pipeline_calls(self):
        for module in sure_import.SOURCES:
            for name in ("claims", "parse", "check"):
                self.assertTrue(callable(getattr(module, name)), (module.__name__, name))

    def send(self, data, **kw):
        return run(data, sources=sure_import.SOURCES, **kw)

    def test_a_briq_export_is_imported_and_sent_again_creates_nothing(self):
        setting = json.dumps({"sure_account_id": ACCOUNT})
        api = FakeApi("investment")
        with patch.object(importer, "variable", side_effect={"briq": setting, "sure_api_key": "k"}.__getitem__), \
                patch.object(importer, "Sure", return_value=api):
            first = importer.run(export(), "briq.csv", False, sure_import.SOURCES)
            again = importer.run(export(), "briq.csv", False, sure_import.SOURCES)
        self.assertEqual(first.splitlines(), [
            "Briq.mx, 2026-11-02 a 2026-11-20", "Saldo: $123.50", "Movimientos: 5 nuevos, 0 ya estaban", "Inversiones: 2 nuevas, 0 ya estaban"])
        self.assertEqual(again.splitlines()[2:], ["Movimientos: 0 nuevos, 5 ya estaban", "Inversiones: 0 nuevas, 2 ya estaban"])
        self.assertEqual(len(api.trades), 2)

    def test_a_nubank_statement_goes_to_the_debit_account_with_its_statement_and_valuation(self):
        setting = json.dumps({"sure_account_id": ACCOUNT, "statement_ref": "00011112222"})
        api = FakeApi("depository", read={})
        with patch.object(nubank, "pdf_text", return_value=DEBIT), \
                patch.object(importer, "variable", side_effect={"nubank_debit": setting, "sure_api_key": "k"}.__getitem__), \
                patch.object(importer, "Sure", return_value=api):
            out = importer.run(b"%PDF-1.4 x", "s.pdf", False, sure_import.SOURCES)
        self.assertEqual(api.paths()[0], "/api/v1/account_statements")
        self.assertEqual(api.paths()[-1], "/api/v1/valuations")
        self.assertEqual(api.paths().count("/api/v1/transactions"), 4)
        self.assertIn("Cuenta Nu (débito), 2026-09-01 a 2026-09-30", out)

    def test_a_briq_value_that_is_wrong_does_not_stop_a_nubank_import(self):
        setting = json.dumps({"sure_account_id": ACCOUNT, "statement_ref": "00011112222"})
        api = FakeApi("depository", read={})
        variables = {"nubank_debit": setting, "sure_api_key": "k", "briq": "garbage"}
        with patch.object(nubank, "pdf_text", return_value=DEBIT), \
                patch.object(importer, "variable", side_effect=variables.__getitem__) as read, \
                patch.object(importer, "Sure", return_value=api):
            importer.run(b"%PDF-1.4 x", "s.pdf", False, sure_import.SOURCES)
        self.assertNotIn("briq", [c.args[0] for c in read.call_args_list])

    def test_files_no_source_claims_are_refused_as_having_no_importer(self):
        other_csv = b"Fecha,Descripcion,Monto\n01 dic 2026,Algo,1.00\n"
        for data in (other_csv, b"hello", b"", b"\xff\xfe", export()[:20]):
            with self.subTest(data=data[:30]), self.assertRaisesRegex(Refused, "no importer for this file"):
                self.send(data)
        with patch.object(nubank, "pdf_text", return_value="Estado de cuenta de otro banco"), \
                self.assertRaisesRegex(Refused, "no importer for this file"):
            self.send(b"%PDF-1.4 other")

    def test_a_damaged_pdf_is_refused_as_not_readable(self):
        errors = types.SimpleNamespace(PyPdfError=type("PyPdfError", (Exception,), {}))

        def reader(_):
            raise errors.PyPdfError("Stream has ended unexpectedly")
        nubank.pdf_text.cache_clear()
        with patch.dict(sys.modules, {"pypdf": types.SimpleNamespace(errors=errors, PdfReader=reader)}), \
                self.assertRaisesRegex(Refused, "not a readable PDF"):
            self.send(b"%PDF-1.4 x")

    def test_a_briq_file_that_does_not_add_up_is_refused_and_writes_nothing(self):
        wrong = [r.replace(",130.00", ",130.01") for r in ROWS]
        api = FakeApi("investment")
        with self.assertRaisesRegex(Refused, "does not add up"):
            self.send(export(wrong), api=api, setting=json.dumps({"sure_account_id": ACCOUNT}))
        self.assertEqual(api.posts, [])


if __name__ == "__main__":
    unittest.main()
