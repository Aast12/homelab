"""Tests on Briq.mx exports (made-up campaigns and amounts) and a stand-in for Sure.

    cd windmill && python -m unittest discover -s tests
"""

import unittest
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from f.finance import briq
from f.finance.nubank import SURE_URL, StatementError

HEADER = "Fecha,Descripcion,Cantidad,Saldo"
ROWS = [  # oldest first
    "02 nov 2026,Rendimiento generado durante el fondeo de una campaña,2.00,2.00",
    "02 nov 2026,Inversión en campaña Casa Ejemplo - Campaña 7,-2.00,0.00",
    "05 nov 2026,Depósito desde cuenta de banco,5000.00,5000.00",
    "05 nov 2026,Inversión en campaña Torre Muestra - Campaña 9,-4900.00,100.00",
    "20 nov 2026,Pago de interés de Casa Ejemplo - Campaña 7,30.00,130.00",
    "20 nov 2026,Retención de ISR de intereses de Casa Ejemplo - Campaña 7,-6.00,124.00",
    "20 nov 2026,Comisión de Briq.mx de Casa Ejemplo - Campaña 7,-0.50,123.50",
]
ACCOUNT = "00000000-0000-4000-8000-0000000000aa"


def export(rows=ROWS, header=HEADER, eol="\n", encoding="utf-8") -> bytes:
    """A file as Briq writes it: newest row first."""
    return (eol.join([header, *reversed(rows)]) + eol).encode(encoding)


class FakeSure:
    """Answers 201 for a transaction external id it has not seen and 200 for one it has, as Sure does.

    `posts` holds every write in order, `calls` its transactions and `trade_calls` its trades; `gets` the
    lookups. `trades` is what Sure holds: seed it, and `page_size` and `fail_trade_at` (the number of
    trades after which a trade write fails) shape the answers."""

    def __init__(self, account_type="investment"):
        self.posts, self.gets, self.ids, self.account_type = [], [], set(), account_type
        self.trades, self.page_size, self.fail_trade_at = [], 100, None

    calls = property(lambda self: [c for c in self.posts if c[1] == "/api/v1/transactions"])
    trade_calls = property(lambda self: [c for c in self.posts if c[1] == "/api/v1/trades"])

    def call(self, method, path, body=None, **_):
        if method == "GET":
            self.gets.append(path)
            url = urlsplit(path)
            if url.path != "/api/v1/trades":
                return 200, {"account_type": self.account_type}
            query = {k: int(v[0]) if v[0].isdigit() else v[0] for k, v in parse_qs(url.query).items()}
            size = min(self.page_size, query["per_page"])
            first = (query["page"] - 1) * size
            return 200, {"trades": self.trades[first:first + size], "pagination": {
                "page": query["page"], "per_page": size, "total_count": len(self.trades),
                "total_pages": -(-len(self.trades) // size)}}
        self.posts.append((method, path, body))
        if path == "/api/v1/trades":
            if self.fail_trade_at == len(self.trades):
                raise RuntimeError("Sure POST /api/v1/trades: HTTP 500")
            trade = body["trade"]
            self.trades.append({"date": trade["date"], "qty": trade["qty"], "security": {"ticker": trade["manual_ticker"]}})
            return 201, {"data": {}}
        key = body["transaction"]["external_id"]
        status = 200 if key in self.ids else 201
        self.ids.add(key)
        return status, {"data": {}}


def run(data: bytes, sure=None, account=f'{{"sure_account_id": "{ACCOUNT}"}}', dry_run=False):
    sure = sure or FakeSure()
    variables = {"briq": account, "sure_api_key": "key"}
    with patch.object(briq, "bank_variable", side_effect=variables.__getitem__) as read, \
            patch.object(briq, "Sure", return_value=sure) as client:
        return briq.main(data, dry_run), sure, read, client


class Parse(unittest.TestCase):
    def test_rows_come_oldest_first_with_kind_and_signed_amount(self):
        rows = briq.parse(export())
        self.assertEqual([r.kind for r in rows], [
            "income", "investment", "income", "investment", "income", "expense", "expense"])
        self.assertEqual([r.amount for r in rows], [Decimal(r.split(",")[2]) for r in ROWS])
        self.assertEqual(str(rows[0].date), "2026-11-02")
        self.assertEqual(rows[-1].balance, Decimal("123.50"))

    def test_utf8_with_bom_utf8_and_windows_1252_read_the_same(self):
        expected = [(r.date, r.description, r.amount, r.external_id) for r in briq.parse(export())]
        for encoding in ("utf-8", "utf-8-sig", "cp1252"):
            for eol in ("\n", "\r\n"):
                with self.subTest(encoding=encoding, eol=eol):
                    rows = briq.parse(export(eol=eol, encoding=encoding))
                    self.assertEqual([(r.date, r.description, r.amount, r.external_id) for r in rows], expected)

    def test_amounts_may_have_one_or_two_decimals_or_none(self):
        rows = briq.parse(export([
            "01 dic 2026,Depósito desde cuenta de banco,100,100",
            "02 dic 2026,Depósito desde cuenta de banco,0.5,100.5",
            "03 dic 2026,Depósito desde cuenta de banco,1.25,101.75"]))
        self.assertEqual([str(r.balance) for r in rows], ["100.00", "100.50", "101.75"])

    def test_a_zero_amount_on_a_known_row_type_is_accepted_and_not_posted(self):
        rows = ["01 dic 2026,Depósito desde cuenta de banco,100.00,100.00",
                "02 dic 2026,Retención de ISR de intereses de Casa Ejemplo,0.00,100.00",
                "02 dic 2026,Pago de interés de Casa Ejemplo,0.00,100.00",
                "03 dic 2026,Inversión en campaña Casa Ejemplo,0.00,100.00"]
        self.assertEqual([r.amount for r in briq.parse(export(rows))], [Decimal(x) for x in ("100.00", 0, 0, 0)])
        out, sure, *_ = run(export(rows))
        self.assertEqual([b["transaction"]["name"] for _, _, b in sure.calls], ["Depósito desde cuenta de banco"])
        self.assertEqual(sure.trade_calls, [])
        self.assertEqual(out.splitlines()[2:], ["Movimientos: 1 nuevos, 0 ya estaban", "Inversiones: 0 nuevas, 0 ya estaban"])

    def test_every_month_abbreviation(self):
        for number, month in enumerate("ene feb mar abr may jun jul ago sep oct nov dic".split(), start=1):
            row = f"01 {month} 2026,Depósito desde cuenta de banco,1.00,1.00"
            self.assertEqual(briq.parse(export([row]))[0].date.month, number)

    def test_quoted_fields_with_commas_are_one_field(self):
        row = '01 dic 2026,"Pago de interés de Casa, Campaña 3",1.00,1.00'
        self.assertEqual(briq.parse(export([row]))[0].description, "Pago de interés de Casa, Campaña 3")


class Refusals(unittest.TestCase):
    def refused(self, data: bytes, message: str = ""):
        with self.assertRaisesRegex(StatementError, message):
            briq.parse(data)
        sure = FakeSure()
        with self.assertRaises(StatementError):
            run(data, sure)
        self.assertEqual(sure.posts, [])

    def test_a_balance_that_does_not_add_up_names_the_row(self):
        wrong = list(ROWS)
        wrong[4] = wrong[4].replace(",130.00", ",130.01")
        self.refused(export(wrong), "does not add up at 2026-11-20 \\| Pago de interés de Casa Ejemplo - Campaña 7 \\| 30.00")

    def test_a_missing_row_or_a_changed_amount_breaks_the_chain(self):
        self.refused(export(ROWS[:3] + ROWS[4:]), "does not add up")
        changed = list(ROWS)
        changed[2] = changed[2].replace("5000.00,5000.00", "5001.00,5000.00")
        self.refused(export(changed), "does not add up")

    def test_a_file_written_oldest_first_is_refused(self):
        self.refused(HEADER.encode() + b"\n" + "\n".join(ROWS).encode(), "does not add up")

    def test_unknown_row_types_name_the_row(self):
        for description, amount in (
                ("Retiro a cuenta de banco", "-10.00"),
                ("Devolución de capital de Casa Ejemplo - Campaña 7", "100.00"),
                ("Pago de interés", "1.00"),
                ("Pago de interés de ", "1.00"),
                ("pago de interés de Casa", "1.00"),
                ("Depósito desde cuenta de banco ", "1.00"),
                ("Depósito desde cuenta de banco 2", "1.00"),
                ("Inversión en campaña", "-1.00"),
                ("Retiro a cuenta de banco", "0.00"),
                ("Retención de ISR", "0.00")):
            with self.subTest(description=description):
                balance = Decimal(amount) + 100
                rows = ["01 dic 2026,Depósito desde cuenta de banco,100.00,100.00",
                        f"02 dic 2026,{description},{amount},{balance:.2f}"]
                self.refused(export(rows), f"Unknown Briq.mx row type or wrong sign: 2026-12-02 \\| {description}")

    def test_each_row_type_needs_its_own_sign(self):
        wrong = (("Depósito desde cuenta de banco", "-1.00"),
                 ("Pago de interés de Casa Ejemplo", "-1.00"),
                 ("Rendimiento generado durante el fondeo de una campaña", "-1.00"),
                 ("Retención de ISR de intereses de Casa Ejemplo", "1.00"),
                 ("Comisión de Briq.mx de Casa Ejemplo", "1.00"),
                 ("Inversión en campaña Casa Ejemplo", "1.00"))
        for description, amount in wrong:
            with self.subTest(description=description, amount=amount):
                balance = Decimal(amount) + 100
                rows = ["01 dic 2026,Depósito desde cuenta de banco,100.00,100.00",
                        f"02 dic 2026,{description},{amount},{balance:.2f}"]
                self.refused(export(rows), "Unknown Briq.mx row type or wrong sign")

    def test_the_header_must_be_exact(self):
        for header in ("fecha,descripcion,cantidad,saldo", "Fecha,Descripción,Cantidad,Saldo",
                       "Fecha,Descripcion,Cantidad", "Fecha,Descripcion,Cantidad,Saldo,Otra",
                       "Descripcion,Fecha,Cantidad,Saldo", "Fecha, Descripcion,Cantidad,Saldo",
                       "Fecha;Descripcion;Cantidad;Saldo", ""):
            with self.subTest(header=header):
                self.refused(export(header=header), "Expected the header")

    def test_the_first_row_is_the_header_only(self):
        self.refused(("\n" + export().decode()).encode(), "Expected the header")
        self.refused(b"\xef\xbb\xbf\xef\xbb\xbf" + export(), "Expected the header")

    def test_empty_header_only_and_oversized_files(self):
        self.refused(b"", "at most 1 MiB")
        self.refused(b"\xef\xbb\xbf", "Expected the header")
        self.refused(export([]), "no rows")
        self.refused(b"x" * (briq.MAX_BYTES + 1), "at most 1 MiB")
        padded = export(ROWS[:1]) + b" " * (briq.MAX_BYTES - len(export(ROWS[:1])) + 1)
        self.refused(padded, "at most 1 MiB")

    def test_bytes_that_are_not_text_are_refused(self):
        self.refused(export() + b"\x81", "not UTF-8 or Windows-1252")
        self.refused(b"\xff\xfe" + export().decode().encode("utf-16-le"), "not UTF-8 or Windows-1252|Expected the header|not valid CSV")

    def test_rows_must_have_exactly_four_fields(self):
        for row in ("01 dic 2026,Depósito desde cuenta de banco,1.00",
                    "01 dic 2026,Depósito desde cuenta de banco,1.00,1.00,",
                    "01 dic 2026,Depósito desde cuenta de banco,1.00,1.00,1.00", "", "01 dic 2026"):
            with self.subTest(row=row):
                self.refused(export([row]), "expected 4")

    def test_dates_must_be_spelled_dd_mmm_yyyy_in_lowercase_spanish(self):
        for text in ("7 dic 2026", "07 DIC 2026", "07 Dic 2026", "07 dec 2026", "07 sept 2026", "07-dic-2026",
                     "2026-12-07", "07 dic 26", "07  dic 2026", " 07 dic 2026", "07 dic 2026 ", "٠٧ dic 2026",
                     "07 dic ٢٠٢٦", "07 dic 20260", ""):
            with self.subTest(text=text):
                self.refused(export([f"{text},Depósito desde cuenta de banco,1.00,1.00"]), "not a valid Briq.mx row")

    def test_impossible_dates_are_refused(self):
        for text in ("31 feb 2026", "29 feb 2026", "00 ene 2026", "32 ene 2026", "01 ene 0000"):
            with self.subTest(text=text):
                self.refused(export([f"{text},Depósito desde cuenta de banco,1.00,1.00"]), "impossible date")

    def test_amounts_must_be_plain_decimals_with_at_most_two_decimals(self):
        for text in ("1.001", "1e2", "1E2", "NaN", "Infinity", "-Infinity", "+1.00", "1,000.00", "1.", ".5", "",
                     " 1.00", "1.00 ", "$1.00", "--1.00", "٥.00", "1_0.00", "0x10", "1" * 13, "(1.00)", "1.0.0"):
            for column in (2, 3):
                with self.subTest(text=text, column=column):
                    fields = ["01 dic 2026", "Depósito desde cuenta de banco", "1.00", "1.00"]
                    fields[column] = text
                    self.refused(export([",".join(f'"{f}"' for f in fields)]), "not a valid Briq.mx row")

    def test_descriptions_with_control_characters_or_line_breaks_are_refused(self):
        for tail in ("Casa\x00Ejemplo", "Casa‮Ejemplo", 'Casa\nEjemplo', 'Casa\rEjemplo', "Casa\tEjemplo"):
            with self.subTest(tail=repr(tail)):
                row = f'01 dic 2026,"Pago de interés de {tail}",1.00,1.00'
                self.refused(export([row]), "not a valid Briq.mx row|Unknown Briq.mx row type|not valid CSV")

    def test_broken_csv_quoting_is_refused(self):
        self.refused(export(['01 dic 2026,"Depósito desde cuenta de banco"x,1.00,1.00']), "not valid CSV")


class Ids(unittest.TestCase):
    def ids(self, rows):
        return {(r.date, r.description, r.amount, r.balance): r.external_id for r in briq.parse(export(rows))}

    def test_ids_are_stable_and_distinct(self):
        first = briq.parse(export())
        ids = [r.external_id for r in first]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertTrue(all(i.startswith("briq-") and len(i) == 29 for i in ids))
        self.assertEqual(ids, [r.external_id for r in briq.parse(export())])
        self.assertEqual(ids, [r.external_id for r in briq.parse(export(encoding="cp1252", eol="\r\n"))])

    def test_the_same_amount_spelled_differently_is_the_same_row(self):
        short = [r.replace("5000.00,5000.00", "5000,5000.0") for r in ROWS]
        self.assertEqual(sorted(self.ids(short).values()), sorted(self.ids(ROWS).values()))

    def test_a_row_inserted_anywhere_in_a_later_download_keeps_every_earlier_id(self):
        inserted = ROWS[:5] + ["20 nov 2026,Depósito desde cuenta de banco,10.00,140.00",
                               "20 nov 2026,Retención de ISR de intereses de Casa Ejemplo - Campaña 7,-6.00,134.00",
                               "20 nov 2026,Comisión de Briq.mx de Casa Ejemplo - Campaña 7,-0.50,133.50"]
        before = [r.external_id for r in briq.parse(export())]
        after = [r.external_id for r in briq.parse(export(inserted))]
        self.assertEqual(len(after), len(before) + 1)
        self.assertLessEqual(set(before), set(after))

    def test_a_later_export_keeps_the_ids_of_the_rows_it_already_had(self):
        later = ROWS + ["03 dic 2026,Depósito desde cuenta de banco,10.00,133.50"]
        before, after = self.ids(ROWS), self.ids(later)
        self.assertEqual({k: after[k] for k in before}, before)
        self.assertEqual(len(after), len(before) + 1)

    def test_identical_rows_get_distinct_ids_that_survive_a_later_export(self):
        twin = ["01 dic 2026,Depósito desde cuenta de banco,100.00,100.00",
                "01 dic 2026,Inversión en campaña Casa Ejemplo,-100.00,0.00",
                "01 dic 2026,Depósito desde cuenta de banco,100.00,100.00"]
        before = [r.external_id for r in briq.parse(export(twin))]
        self.assertEqual(len(set(before)), 3)
        later = twin + ["02 dic 2026,Inversión en campaña Casa Ejemplo,-100.00,0.00",
                        "02 dic 2026,Depósito desde cuenta de banco,100.00,100.00"]
        self.assertEqual([r.external_id for r in briq.parse(export(later))][:3], before)


class Import(unittest.TestCase):
    def test_posts_every_row_but_investments_as_transactions_like_nubank_does(self):
        out, sure, read, client = run(export())
        rows = {r.description: r for r in briq.parse(export())}
        calls = [body["transaction"] for _, _, body in sure.calls]
        self.assertEqual([("POST", "/api/v1/transactions")] * 5, [c[:2] for c in sure.calls])
        self.assertEqual(calls[0], {
            "account_id": ACCOUNT, "date": "2026-11-02", "amount": "2.00", "nature": "income",
            "name": "Rendimiento generado durante el fondeo de una campaña", "currency": "MXN",
            "external_id": rows["Rendimiento generado durante el fondeo de una campaña"].external_id,
            "source": "briq"})
        self.assertEqual(calls[-1]["nature"], "expense")
        self.assertEqual(calls[-1]["amount"], "0.50")
        self.assertEqual([c["nature"] for c in calls], ["income", "income", "income", "expense", "expense"])
        self.assertFalse([c for c in calls if c["name"].startswith("Inversión")])
        client.assert_called_once_with(SURE_URL, "key")
        self.assertEqual([c.args[0] for c in read.call_args_list], ["briq", "sure_api_key"])

    def test_each_investment_is_a_buy_of_briqmx_at_price_one_after_the_transactions(self):
        _, sure, *_ = run(export())
        self.assertEqual([("POST", "/api/v1/trades", {"trade": {
            "account_id": ACCOUNT, "date": date, "type": "buy", "qty": qty, "price": "1",
            "manual_ticker": "BRIQMX", "currency": "MXN"}}) for date, qty in (("2026-11-02", "2.00"), ("2026-11-05", "4900.00"))],
            sure.trade_calls)
        self.assertEqual([p for _, p, _ in sure.posts], ["/api/v1/transactions"] * 5 + ["/api/v1/trades"] * 2)

    def test_the_account_is_the_uuid_of_the_variable(self):
        upper = ACCOUNT.upper()
        _, sure, *_ = run(export(), account=f'{{"sure_account_id": "{upper}"}}')
        self.assertEqual({b["transaction"]["account_id"] for _, _, b in sure.calls}, {ACCOUNT})
        self.assertEqual({b["trade"]["account_id"] for _, _, b in sure.trade_calls}, {ACCOUNT})
        self.assertIn(f"account_id={ACCOUNT}&", sure.gets[-1])

    def test_sending_a_file_again_or_a_later_one_creates_only_the_new_rows(self):
        sure = FakeSure()
        self.assertEqual(run(export(), sure)[0].splitlines()[2:], [
            "Movimientos: 5 nuevos, 0 ya estaban", "Inversiones: 2 nuevas, 0 ya estaban"])
        self.assertEqual(run(export(), sure)[0].splitlines()[2:], [
            "Movimientos: 0 nuevos, 5 ya estaban", "Inversiones: 0 nuevas, 2 ya estaban"])
        later = ROWS + ["03 dic 2026,Depósito desde cuenta de banco,10.00,133.50",
                        "03 dic 2026,Inversión en campaña Casa Ejemplo - Campaña 8,-10.00,123.50"]
        self.assertEqual(run(export(later), sure)[0].splitlines()[2:], [
            "Movimientos: 1 nuevos, 5 ya estaban", "Inversiones: 1 nuevas, 2 ya estaban"])
        self.assertEqual(len(sure.trades), 3)

    def test_trades_the_account_already_has_are_not_posted_again_across_pages(self):
        def trade(date, qty, ticker="BRIQMX"):
            return {"date": date, "qty": qty, "security": {"ticker": ticker}}
        sure = FakeSure()
        sure.page_size = 1
        sure.trades = [trade("2026-11-02", "2.0"), trade("2026-11-05", "4900", "OTRO"), trade("2026-11-05", "4900.00")]
        out, sure, *_ = run(export(), sure)
        self.assertEqual(sure.trade_calls, [])
        self.assertEqual([g for g in sure.gets if "/trades" in g][-1].rsplit("=", 1)[1], "3")
        self.assertIn("Inversiones: 0 nuevas, 2 ya estaban", out)

    def test_trades_of_another_security_or_date_or_amount_do_not_count(self):
        sure = FakeSure()
        sure.trades = [{"date": "2026-11-05", "qty": "4900.00", "security": {"ticker": "OTRO"}},
                       {"date": "2026-11-06", "qty": "4900.00", "security": {"ticker": "BRIQMX"}},
                       {"date": "2026-11-02", "qty": "2.01", "security": {"ticker": "BRIQMX"}},
                       {"date": "2026-11-06", "qty": "4900.00"}]
        _, sure, *_ = run(export(), sure)
        self.assertEqual([b["trade"]["qty"] for _, _, b in sure.trade_calls], ["2.00", "4900.00"])

    def test_identical_investments_on_one_day_are_matched_by_how_many_the_account_has(self):
        def day(count):
            return ["01 dic 2026,Depósito desde cuenta de banco,300.00,300.00"] + [
                f"01 dic 2026,Inversión en campaña Casa Ejemplo,-100.00,{200 - 100 * n}.00" for n in range(count)]
        sure = FakeSure()
        self.assertIn("Inversiones: 2 nuevas, 0 ya estaban", run(export(day(2)), sure)[0])
        self.assertIn("Inversiones: 1 nuevas, 2 ya estaban", run(export(day(3)), sure)[0])
        self.assertIn("Inversiones: 0 nuevas, 3 ya estaban", run(export(day(3)), sure)[0])
        self.assertEqual([(t["date"], t["qty"]) for t in sure.trades], [("2026-12-01", "100.00")] * 3)

    def test_a_failure_part_way_through_the_trades_is_finished_by_sending_the_file_again(self):
        sure = FakeSure()
        sure.fail_trade_at = 1
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            run(export(), sure)
        self.assertEqual([t["qty"] for t in sure.trades], ["2.00"])
        sure.fail_trade_at = None
        out, *_ = run(export(), sure)
        self.assertEqual(out.splitlines()[2:], ["Movimientos: 0 nuevos, 5 ya estaban", "Inversiones: 1 nuevas, 1 ya estaban"])
        self.assertEqual([t["qty"] for t in sure.trades], ["2.00", "4900.00"])

    def test_the_summary_says_range_and_cash(self):
        self.assertEqual(run(export())[0].splitlines()[:2], ["Briq.mx, 2026-11-02 a 2026-11-20", "Saldo en efectivo: $123.50"])

    def test_only_an_investment_account_is_written_to(self):
        _, sure, *_ = run(export(), FakeSure("investment"))
        self.assertEqual((len(sure.calls), len(sure.trade_calls)), (5, 2))
        self.assertEqual(sure.gets[0], f"/api/v1/accounts/{ACCOUNT}")

    def test_any_other_account_type_is_refused_before_anything_is_written(self):
        for account_type in ("depository", "other_asset", "property", "credit_card", "loan", "", None):
            with self.subTest(account_type=account_type):
                sure = FakeSure(account_type)
                with self.assertRaisesRegex(StatementError, f"type {account_type}; it must be Investment,"):
                    run(export(), sure)
                self.assertEqual(sure.posts, [])
                self.assertEqual(sure.gets, [f"/api/v1/accounts/{ACCOUNT}"])

    def test_dry_run_reads_no_variable_and_writes_nothing(self):
        out, sure, read, client = run(export(), dry_run=True)
        self.assertEqual(out.splitlines()[1:], ["Saldo en efectivo: $123.50", "Movimientos: 5", "Inversiones: 2",
                                                "(prueba: no se escribió nada en Sure)"])
        self.assertEqual((sure.posts, sure.gets), ([], []))
        read.assert_not_called()
        client.assert_not_called()

    def test_a_bad_variable_stops_before_anything_is_written(self):
        for value in ("", "not json", "[]", "{}", '{"sure_account_id": ""}', '{"sure_account_id": "nope"}',
                      '{"sure_account_id": 5}', f'{{"sure_account_id": "{ACCOUNT}x"}}'):
            with self.subTest(value=value):
                sure = FakeSure()
                with self.assertRaises((ValueError, KeyError, AttributeError, TypeError)):
                    run(export(), sure, account=value)
                self.assertEqual(sure.posts, [])


if __name__ == "__main__":
    unittest.main()
