"""Tests on statement text laid out like Nubank's PDFs (made-up people and amounts).

    cd windmill && python -m unittest discover -s tests
"""

import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch

from f.finance import nubank as ni
from f.finance.importer import Refused

PDF = b"%PDF-1.4 statement"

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
        self.st = ni.from_text(DEBIT, PDF)

    def test_reads_period_balance_and_account(self):
        self.assertEqual((self.st.kind, self.st.ref, self.st.label), ("debit", "00011112222", "Cuenta Nu (débito)"))
        self.assertEqual((str(self.st.start), str(self.st.end)), ("2026-09-01", "2026-09-30"))
        self.assertEqual(self.st.balance, Decimal("1209.75"))

    def test_goes_to_the_debit_variable_and_a_depository_account(self):
        self.assertEqual((self.st.source, self.st.setting, self.st.account_types), ("nubank", "nubank_debit", ("depository",)))
        self.assertEqual(self.st.purchases, [])

    def test_skips_cajita_moves_and_adds_interest(self):
        self.assertEqual([t.name for t in self.st.transactions], [
            "Cajero N1 Retiro de efectivo", "Juan Ejemplo Renta", "EMPRESA SA traspaso", "Rendimientos Cuenta Nu"])
        self.assertEqual([t.amount for t in self.st.transactions],
                         [Decimal("-234.80"), Decimal("-65.70"), Decimal("500.00"), Decimal("10.25")])

    def test_details_become_notes_and_stop_at_page_footer(self):
        cajero, renta, empresa, _ = self.st.transactions
        self.assertEqual(cajero.notes, "Comisión N1 $34.80")
        self.assertEqual(renta.notes, "Transferencia SPEI, Hora: 10:00:00, Enviado a BANCO.")
        self.assertEqual(empresa.notes, "")

    def test_the_statement_is_filed_with_its_checked_balances_and_the_closing_is_a_valuation(self):
        st = self.st.statement
        self.assertEqual((st.file, st.name, str(st.start), str(st.end), st.opening, st.closing), (
            PDF, "Nu Débito 2026-09-01 a 2026-09-30.pdf", "2026-09-01", "2026-09-30", Decimal("1000.00"), Decimal("1209.75")))
        v = self.st.valuation
        self.assertEqual((str(v.date), v.amount, v.notes), (
            "2026-09-30", Decimal("1209.75"), "Saldo según estado de cuenta Nu 2026-09-01 a 2026-09-30"))

    def test_refuses_a_statement_that_does_not_add_up(self):
        with self.assertRaisesRegex(Refused, "does not add up"):
            ni.from_text(DEBIT.replace("-$65.70", "-$65.71"), PDF)


class Credit(unittest.TestCase):
    def setUp(self):
        self.st = ni.from_text(CREDIT, PDF)

    def test_reads_card_period_and_balance(self):
        self.assertEqual((self.st.kind, self.st.ref, self.st.label), ("credit", "1234", "Tarjeta de crédito ••1234"))
        self.assertEqual((str(self.st.start), str(self.st.end)), ("2026-09-06", "2026-10-05"))
        self.assertEqual(self.st.balance, Decimal("350.00"))

    def test_goes_to_the_credit_variable_and_a_credit_card_account(self):
        self.assertEqual((self.st.source, self.st.setting, self.st.account_types), ("nubank", "nubank_credit", ("credit_card",)))

    def test_rows_dates_and_signs(self):
        rows = [(str(t.date), t.name, t.amount) for t in self.st.transactions]
        self.assertEqual(rows, [
            ("2026-09-06", "Tienda A Meses - 5/6", Decimal("-50.00")),     # instalment: charge date
            ("2026-09-10", "Cafe Ejemplo", Decimal("-75.00")),
            ("2026-09-10", "Cafe Ejemplo", Decimal("-75.00")),
            ("2026-10-06", "IVA sobre intereses", Decimal("-5.00")),       # charged after the cut-off
            ("2026-10-05", "¡Gracias por tu pago!", Decimal("400.00")),
        ])
        self.assertEqual(self.st.transactions[0].notes, "Tarjeta virtual **** 9999")
        self.assertEqual(self.st.transactions[-1].notes, "Abono (con cuenta Nu)")

    def test_identical_rows_get_distinct_stable_ids(self):
        ids = [t.external_id for t in self.st.transactions]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(ids, [t.external_id for t in ni.from_text(CREDIT, PDF).transactions])

    def test_the_opening_balance_is_left_to_sure(self):
        self.assertIsNone(self.st.statement.opening)
        self.assertEqual((self.st.statement.name, self.st.valuation.amount), ("Nu Crédito 2026-09-06 a 2026-10-05.pdf", Decimal("350.00")))

    def test_refuses_a_statement_that_does_not_add_up(self):
        with self.assertRaisesRegex(Refused, "does not add up"):
            ni.from_text(CREDIT.replace("+$200.00", "+$205.00"), PDF)


class Ids(unittest.TestCase):
    def test_ids_are_the_ones_earlier_imports_wrote(self):
        self.assertEqual([t.external_id for t in ni.from_text(DEBIT, PDF).transactions], [
            "nu-debit-52bff038eb6cd8a74278360f", "nu-debit-d57b3006c2389380b82e2fc6",
            "nu-debit-f4049cad3c742affd1f18783", "nu-debit-e4ff092126af554608b2f4d4"])
        self.assertEqual([t.external_id for t in ni.from_text(CREDIT, PDF).transactions], [
            "nu-credit-8b0bda55da73a5cdcf324be2", "nu-credit-b00ace36bd74061e42624ec9",
            "nu-credit-d924a79896d4e3230af4e926", "nu-credit-c24bc3f23f37764bdfd3348b",
            "nu-credit-943ac562673e382e0d2aab9c"])


class WrappedYearsAndRevolvingBalance(unittest.TestCase):
    def test_a_year_on_the_next_line_belongs_to_the_date_above(self):
        wrapped = DEBIT.replace(" 10 SEP 2026          Juan Ejemplo Renta",
                                " 10 SEP               Juan Ejemplo Renta").replace(
            "-$65.70\n", "-$65.70\n 2026\n", 1)
        self.assertIn(" 10 SEP               Juan", wrapped)
        st = ni.from_text(wrapped, PDF)
        self.assertEqual([t.name for t in st.transactions].count("Juan Ejemplo Renta"), 1)
        self.assertEqual(st.transactions[0].notes, "Comisión N1 $34.80")

    def test_revolving_balance_lines_are_skipped(self):
        text = CREDIT.replace(
            " 05 OCT 2026    06 OCT 2026     ¡Gracias",
            " 16 SEP 2026    16 SEP 2026     Saldo revolvente | RFC: S.I.          +$900.00\n"
            " 16 SEP 2026    16 SEP 2026     Crédito de saldo revolvente | RFC: S.I.  -$900.00\n"
            " 05 OCT 2026    06 OCT 2026     ¡Gracias").replace("Total de abonos      -$400.00",
                                                            "Total de abonos      -$1,300.00")
        st = ni.from_text(text, PDF)
        self.assertNotIn("Saldo revolvente", [t.name for t in st.transactions])
        self.assertNotIn("Crédito de saldo revolvente", [t.name for t in st.transactions])
        self.assertEqual(len(st.transactions), 5)


class Check(unittest.TestCase):
    debit = {"statement_ref": "00011112222", "sure_account_id": "x"}
    credit = {"statement_ref": "1234", "sure_account_id": "x", "primary_holder": "Ana Ejemplo"}

    def test_the_configured_account_is_accepted(self):
        self.assertIsNone(ni.check(ni.from_text(DEBIT, PDF), self.debit))
        self.assertIsNone(ni.check(ni.from_text(CREDIT, PDF), self.credit))

    def test_the_holder_is_compared_without_case_or_extra_spaces(self):
        self.assertIsNone(ni.check(ni.from_text(CREDIT, PDF), {**self.credit, "primary_holder": "  ANA   ejemplo "}))

    def test_a_statement_of_another_account_is_refused(self):
        for fixture, setting in ((DEBIT, self.debit), (CREDIT, self.credit)):
            for ref in ("9999", "", None, 1234, "00011112222 ", "1234 "):
                with self.subTest(fixture=fixture[:20], ref=ref), self.assertRaisesRegex(Refused, "configured Nubank"):
                    ni.check(ni.from_text(fixture, PDF), {**setting, "statement_ref": ref})
        with self.assertRaisesRegex(Refused, "configured Nubank"):
            ni.check(ni.from_text(DEBIT, PDF), {"sure_account_id": "x"})

    def test_a_credit_card_shared_with_another_holder_is_refused(self):
        for holder in ("Another Person", "", None, 5, "Ana"):
            with self.subTest(holder=holder), self.assertRaisesRegex(Refused, "cardholder"):
                ni.check(ni.from_text(CREDIT, PDF), {**self.credit, "primary_holder": holder})
        with self.assertRaisesRegex(Refused, "cardholder"):
            ni.check(ni.from_text(CREDIT, PDF), {"statement_ref": "1234", "sure_account_id": "x"})

    def test_a_credit_statement_that_names_no_single_holder_is_refused(self):
        two = CREDIT.replace("Tarjeta titular: Ana Ejemplo", "Tarjeta titular: Ana Ejemplo\n                     Tarjeta titular: Otra Persona")
        st = ni.from_text(two, PDF)
        self.assertEqual(st.holder, "")
        with self.assertRaisesRegex(Refused, "cardholder"):
            ni.check(st, {**self.credit, "primary_holder": ""})


class Claims(unittest.TestCase):
    def test_a_pdf_whose_text_is_a_nubank_statement_is_claimed(self):
        for text in (DEBIT, CREDIT):
            with patch.object(ni, "pdf_text", return_value=text):
                self.assertTrue(ni.claims(PDF, "statement.pdf"))
                self.assertTrue(ni.claims(PDF, ""))

    def test_a_pdf_of_anything_else_is_not_claimed(self):
        with patch.object(ni, "pdf_text", return_value="Estado de cuenta de otro banco"):
            self.assertFalse(ni.claims(PDF, "statement.pdf"))

    def test_bytes_that_are_not_a_pdf_are_not_claimed_without_reading_them(self):
        with patch.object(ni, "pdf_text") as extract:
            for data in (b"", b"hello", b" %PDF-1.4", b"x" + PDF, b"Fecha,Descripcion,Cantidad,Saldo\n"):
                self.assertFalse(ni.claims(data, "statement.pdf"))
            extract.assert_not_called()

    def test_the_text_is_read_once_for_claiming_and_parsing(self):
        pages = [types.SimpleNamespace(extract_text=lambda extraction_mode: DEBIT)]
        errors = types.SimpleNamespace(PyPdfError=type("PyPdfError", (Exception,), {}))
        reads = []

        def reader(stream):
            reads.append(stream)
            return types.SimpleNamespace(pages=pages)
        ni.pdf_text.cache_clear()
        with patch.dict(sys.modules, {"pypdf": types.SimpleNamespace(errors=errors, PdfReader=reader)}):
            self.assertTrue(ni.claims(PDF, ""))
            self.assertEqual(ni.parse(PDF).kind, "debit")
        self.assertEqual(len(reads), 1)

    def test_a_damaged_pdf_is_refused_as_not_readable(self):
        errors = types.SimpleNamespace(PyPdfError=type("PyPdfError", (Exception,), {}))

        def reader(_):
            raise errors.PyPdfError("Stream has ended unexpectedly")
        ni.pdf_text.cache_clear()
        with patch.dict(sys.modules, {"pypdf": types.SimpleNamespace(errors=errors, PdfReader=reader)}):
            for call in (ni.claims, lambda data, name: ni.parse(data)):
                with self.assertRaisesRegex(Refused, "not a readable PDF"):
                    call(b"%PDF-1.4 x", "x.pdf")

    def test_a_pdf_over_25_mib_is_refused(self):
        with self.assertRaisesRegex(Refused, "at most 25 MiB"):
            ni.claims(b"%PDF-" + b"x" * ni.MAX_BYTES, "statement.pdf")

    def test_text_that_is_not_a_statement_is_refused_by_parse(self):
        with self.assertRaisesRegex(Refused, "not a Nubank"):
            ni.from_text("hello", PDF)


if __name__ == "__main__":
    unittest.main()
