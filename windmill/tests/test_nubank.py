"""Tests on statement text laid out like Nubank's PDFs (made-up people and amounts).

    cd windmill && python -m unittest discover -s tests
"""

import sys
import types
import unittest
from unittest.mock import patch
from decimal import Decimal

from f.finance import nubank as ni

DEBIT = """
                                                                             Ana Ejemplo
                                                                       Cuenta Nu: 00011112222
                                                                Periodo: del 01 al 30 sep 2026
  Saldo inicial                                                                      $1,000.00
  Depósitos                                                                          +$500.00
  Gastos                                                                             -$300.50
  Comisiones cobradas por Nu                                                            $0.00
  Dinero generado este mes                                                             $10.25
  Saldo al generar este estado de cuenta                                             $1,209.75
        Detalle de movimientos en tu cuenta
  FECHA                DEL 01 AL 30 SEP 2026 (30 DÍAS)                   MONTO EN PESOS MEXICANOS
 20 SEP 2026          Cajero N1 Retiro de efectivo                                   -$234.80
                      Comisión N1                                                       $34.80
 19 SEP 2026          Retiro de Cajita: Ahorro                                       +$900.00
 15 SEP 2026          Depósito en Cajita: Ahorro                                     -$900.00
 10 SEP 2026          Juan Ejemplo Renta                                              -$65.70
                      Transferencia SPEI, Hora: 10:00:00, Enviado a BANCO.
Nubank, S.A., Institución de Banca Múltiple Manuel Ávila Camacho #201
                                                                                        2 de 3
                                                                             Ana Ejemplo
                                                                       Cuenta Nu: 00011112222
  FECHA                DEL 01 AL 30 SEP 2026 (30 DÍAS)                   MONTO EN PESOS MEXICANOS
 02 SEP 2026          EMPRESA SA traspaso                                            +$500.00
         Con estos movimientos, tu saldo promedio del periodo fue de $1,100.00
        Detalle de movimientos de tus cajitas
 19 SEP 2026          Retiro de Cajita: Ahorro                                       -$900.00
"""

CREDIT = """
   Producto: Tarjeta de Crédito Nu, Oro
   C ALGUNA 1          Periodo:          06 SEP 2026 al 05 OCT
                       Fecha de corte:                    05 OCT 2026
   Número de tarjeta: XXXX-XXXX-XXXX-1234
                       Saldo cargos regulares                   $100.00
                       Saldo cargos a meses                     $250.00
                CARGOS, ABONOS Y COMPRAS REGULARES (NO A MESES)
                     Tarjeta titular: Ana Ejemplo
 12 MAY 2026    06 SEP 2026     Tienda A Meses - 5/6 | RFC: S.I.          +$50.00
                                 Tarjeta virtual **** 9999
 10 SEP 2026    10 SEP 2026     Cafe Ejemplo | RFC: ABC123              +$75.00
 10 SEP 2026    10 SEP 2026     Cafe Ejemplo | RFC: ABC123              +$75.00
 11 SEP 2026    11 SEP 2026     Aumentaste tu límite de crédito con garantía $1,000.00
 18 AGO 2025    06 OCT 2026     IVA sobre intereses | RFC: S.I.            +$5.00
 05 OCT 2026    06 OCT 2026     ¡Gracias por tu pago! | RFC: S.I.         -$400.00
                                 Abono (con cuenta Nu)
                                                     Total de cargos      +$200.00
                                                     Total de abonos      -$400.00
"""


class Debit(unittest.TestCase):
    def setUp(self):
        self.st = ni.parse(DEBIT)

    def test_reads_period_balance_and_account(self):
        self.assertEqual((self.st.kind, self.st.account_ref), ("debit", "00011112222"))
        self.assertEqual(str(self.st.period_start), "2026-09-01")
        self.assertEqual(str(self.st.period_end), "2026-09-30")
        self.assertEqual(self.st.balance, Decimal("1209.75"))

    def test_skips_cajita_moves_and_adds_interest(self):
        names = [t.name for t in self.st.transactions]
        self.assertEqual(names, ["Cajero N1 Retiro de efectivo", "Juan Ejemplo Renta",
                                 "EMPRESA SA traspaso", "Rendimientos Cuenta Nu"])
        self.assertEqual([t.amount for t in self.st.transactions],
                         [Decimal("234.80"), Decimal("65.70"), Decimal("-500.00"), Decimal("-10.25")])

    def test_details_become_notes_and_stop_at_page_footer(self):
        cajero, renta, empresa, _ = self.st.transactions
        self.assertEqual(cajero.notes, "Comisión N1 $34.80")
        self.assertEqual(renta.notes, "Transferencia SPEI, Hora: 10:00:00, Enviado a BANCO.")
        self.assertEqual(empresa.notes, "")

    def test_refuses_a_statement_that_does_not_add_up(self):
        with self.assertRaises(ni.StatementError):
            ni.parse(DEBIT.replace("-$65.70", "-$65.71"))


class Credit(unittest.TestCase):
    def setUp(self):
        self.st = ni.parse(CREDIT)

    def test_reads_card_period_and_balance(self):
        self.assertEqual((self.st.kind, self.st.account_ref), ("credit", "1234"))
        self.assertEqual((str(self.st.period_start), str(self.st.period_end)), ("2026-09-06", "2026-10-05"))
        self.assertEqual(self.st.balance, Decimal("350.00"))

    def test_rows_dates_and_signs(self):
        rows = [(str(t.date), t.name, t.amount) for t in self.st.transactions]
        self.assertEqual(rows, [
            ("2026-09-06", "Tienda A Meses - 5/6", Decimal("50.00")),     # instalment: charge date
            ("2026-09-10", "Cafe Ejemplo", Decimal("75.00")),
            ("2026-09-10", "Cafe Ejemplo", Decimal("75.00")),
            ("2026-10-06", "IVA sobre intereses", Decimal("5.00")),       # charged after the cut-off
            ("2026-10-05", "¡Gracias por tu pago!", Decimal("-400.00")),
        ])
        self.assertEqual(self.st.transactions[0].notes, "Tarjeta virtual **** 9999")
        self.assertEqual(self.st.transactions[-1].notes, "Abono (con cuenta Nu)")

    def test_identical_rows_get_distinct_stable_ids(self):
        ids = [t.external_id for t in self.st.transactions]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(ids, [t.external_id for t in ni.parse(CREDIT).transactions])

    def test_refuses_a_statement_that_does_not_add_up(self):
        with self.assertRaises(ni.StatementError):
            ni.parse(CREDIT.replace("+$200.00", "+$205.00"))


class WrappedYearsAndRevolvingBalance(unittest.TestCase):
    def test_a_year_on_the_next_line_belongs_to_the_date_above(self):
        wrapped = DEBIT.replace(" 10 SEP 2026          Juan Ejemplo Renta",
                                " 10 SEP               Juan Ejemplo Renta").replace(
            "-$65.70\n", "-$65.70\n 2026\n", 1)
        self.assertIn(" 10 SEP               Juan", wrapped)
        st = ni.parse(wrapped)
        self.assertEqual([t.name for t in st.transactions].count("Juan Ejemplo Renta"), 1)
        self.assertEqual(st.transactions[0].notes, "Comisión N1 $34.80")

    def test_revolving_balance_lines_are_skipped(self):
        text = CREDIT.replace(
            " 05 OCT 2026    06 OCT 2026     ¡Gracias",
            " 16 SEP 2026    16 SEP 2026     Saldo revolvente | RFC: S.I.          +$900.00\n"
            " 16 SEP 2026    16 SEP 2026     Crédito de saldo revolvente | RFC: S.I.  -$900.00\n"
            " 05 OCT 2026    06 OCT 2026     ¡Gracias").replace("Total de abonos      -$400.00",
                                                            "Total de abonos      -$1,300.00")
        st = ni.parse(text)
        self.assertNotIn("Saldo revolvente", [t.name for t in st.transactions])
        self.assertNotIn("Crédito de saldo revolvente", [t.name for t in st.transactions])
        self.assertEqual(len(st.transactions), 5)


class FakeSure:
    """Records every call; answers the statement upload with `read` (None: no statement API)."""

    def __init__(self, read=None, duplicate=False, statement_status=None):
        self.calls, self.read, self.duplicate, self.statement_status = [], read, duplicate, statement_status

    def upload_statement(self, account, filename, pdf):
        self.calls.append(("POST statement", filename))
        if self.read is None or self.statement_status:
            raise RuntimeError(f"statement API HTTP {self.statement_status or 404}")
        return 201, {"data": {"id": "st1", "account": {"id": account}, "read_from": ["pdf_text"], **self.read},
                     "meta": {"duplicate": self.duplicate}}

    def call(self, method, path, body=None, **_):
        self.calls.append((method, path, body))
        return 201, {"data": {}}


class FileStatement(unittest.TestCase):
    target = {"statement_ref": "00011112222", "sure_account_id": "00000000-0000-4000-8000-000000000001"}

    def run_import(self, sure):
        return ni.import_statement(ni.parse(DEBIT), b"%PDF", sure, self.target)

    def test_sure_reads_first_and_we_correct_what_it_got_wrong_or_left_blank(self):
        sure = FakeSure(read={"period_start_on": None, "period_end_on": None,
                              "opening_balance": "1000.0", "closing_balance": "1209.7"})
        result = self.run_import(sure)
        self.assertEqual(sure.calls[0], ("POST statement", "Nu Débito 2026-09-01 a 2026-09-30.pdf"))
        self.assertEqual([c[0] for c in sure.calls[2:]], ["POST"] * (len(sure.calls) - 2))   # transactions, balance
        method, path, body = sure.calls[1]
        self.assertEqual((method, path), ("PATCH", "/api/v1/account_statements/st1"))
        self.assertEqual(body, {"expected_account_id": self.target["sure_account_id"], "statement": {"period_start_on": "2026-09-01", "period_end_on": "2026-09-30",
                                              "closing_balance": "1209.75", "currency": "MXN"}})
        self.assertEqual(result["statement"]["corrected"]["closing_balance"], ["1209.7", "1209.75"])
        self.assertNotIn("opening_balance", result["statement"]["corrected"])   # 1000.0 == 1000.00
        text = ni.render(ni.parse(DEBIT), result)
        self.assertIn("Sure leyó (pdf_text): saldo inicial 1000.0, saldo final 1209.7", text)
        self.assertIn("inicio vacío → 2026-09-01", text)

    def test_nothing_to_correct_writes_nothing_more(self):
        sure = FakeSure(read={"period_start_on": "2026-09-01", "period_end_on": "2026-09-30",
                              "opening_balance": "1000.00", "closing_balance": "1209.75"}, duplicate=True)
        result = self.run_import(sure)
        self.assertNotIn("PATCH", [c[0] for c in sure.calls])
        self.assertEqual(result["statement"]["filed"], "ya estaba")
        self.assertIn("Corregido con lo nuestro: nada", ni.render(ni.parse(DEBIT), result))

    def test_filing_errors_stop_the_import_before_writing_transactions(self):
        for status in (404, 503):
            with self.subTest(status=status):
                sure = FakeSure(statement_status=status)
                with self.assertRaisesRegex(RuntimeError, str(status)):
                    self.run_import(sure)
                self.assertEqual(len(sure.calls), 1)

    def test_missing_statement_id_stops_the_import(self):
        sure = FakeSure(read={"id": None})
        with self.assertRaisesRegex(RuntimeError, "filed statement ID"):
            self.run_import(sure)
        self.assertEqual(len(sure.calls), 1)

    def test_different_statement_owner_is_rejected_before_upload(self):
        for fixture in (DEBIT, CREDIT):
            st = ni.parse(fixture)
            sure = FakeSure(read={})
            with self.subTest(kind=st.kind), self.assertRaisesRegex(ni.StatementError, "configured Nubank"):
                ni.import_statement(st, b"%PDF", sure, {**self.target, "statement_ref": "9999", "primary_holder": "Ana Ejemplo"})
            self.assertEqual(sure.calls, [])

    def test_credit_suffix_shared_by_another_holder_is_rejected(self):
        sure = FakeSure(read={})
        with self.assertRaisesRegex(ni.StatementError, "cardholder"):
            ni.import_statement(ni.parse(CREDIT), b"%PDF", sure, {
                **self.target, "statement_ref": "1234", "primary_holder": "Another Person"})
        self.assertEqual(sure.calls, [])

    def test_filed_pdf_must_belong_to_the_selected_account(self):
        for account in (None, {"id": "another"}):
            sure = FakeSure(read={"account": account}, duplicate=True)
            with self.subTest(account=account), self.assertRaisesRegex(ni.StatementError, "filed PDF"):
                self.run_import(sure)
            self.assertEqual(len(sure.calls), 1)

    def test_credit_card_opening_is_left_to_sure(self):
        st = ni.parse(CREDIT)
        self.assertIsNone(st.opening)
        self.assertNotIn("opening_balance", ni.statement_fields(st))


class WindmillScript(unittest.TestCase):
    def test_native_file_preview_validates_totals_without_credentials(self):
        pdf = b"%PDF-fixture"
        with patch.object(ni, "pdf_text", return_value=DEBIT) as extract, \
                patch.object(ni.urllib.request, "urlopen") as http:
            self.assertIn("Movimientos: 4", ni.main(pdf, dry_run=True))
            extract.assert_called_once_with(pdf)
            http.assert_not_called()

    def test_invalid_file_fails_the_run_before_contacting_sure(self):
        with patch.object(ni.urllib.request, "urlopen") as http:
            with self.assertRaises(ni.StatementError):
                ni.main(b"not a PDF")
            http.assert_not_called()

    def test_a_damaged_pdf_is_a_statement_error(self):
        errors = types.SimpleNamespace(PyPdfError=type("PyPdfError", (Exception,), {}))
        def reader(_):
            raise errors.PyPdfError("Stream has ended unexpectedly")
        with patch.dict(sys.modules, {"pypdf": types.SimpleNamespace(errors=errors, PdfReader=reader)}):
            with self.assertRaisesRegex(ni.StatementError, "not a readable PDF"):
                ni.pdf_text(b"%PDF-1.4 x")


if __name__ == "__main__":
    unittest.main()
