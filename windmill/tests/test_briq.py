"""Tests on Briq.mx exports (made-up campaigns and amounts).

    cd windmill && python -m unittest discover -s tests
"""

import unittest
from decimal import Decimal

from f.finance import briq
from f.finance.importer import Refused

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


def export(rows=ROWS, header=HEADER, eol="\n", encoding="utf-8") -> bytes:
    """A file as Briq writes it: newest row first."""
    return (eol.join([header, *reversed(rows)]) + eol).encode(encoding)


class Claims(unittest.TestCase):
    def test_a_file_whose_first_line_is_the_briq_header_is_claimed_whatever_its_name_encoding_or_line_endings(self):
        csv = export()
        for data in (csv, csv.replace(b"\n", b"\r\n"), b"\xef\xbb\xbf" + csv, csv.replace(b"\n", b"\r\n", 1),
                     HEADER.encode(), export(encoding="cp1252")):
            for filename in ("", "briq.csv", "statement.pdf"):
                with self.subTest(data=data[:40], filename=filename):
                    self.assertTrue(briq.claims(data, filename))

    def test_any_other_file_is_not_claimed(self):
        header = HEADER.encode()
        for data in (b"", b"hello", b"%PDF-1.4", b" " + header, b"\n" + export(), b"\r\n" + export(),
                     b"fecha,descripcion,cantidad,saldo\n", header + b",Otra\n", header + b" \n",
                     b"\xef\xbb\xbf\xef\xbb\xbf" + export(), b"Fecha,Descripcion,Cantidad\n", b"id," + header + b"\n",
                     b"Fecha;Descripcion;Cantidad;Saldo\n", b"1\n" + export(), b"\xff" + export()):
            with self.subTest(data=data[:40]):
                self.assertFalse(briq.claims(data, "briq.csv"))


class Parse(unittest.TestCase):
    def test_the_file_is_one_oldest_first_import_for_an_investment_account(self):
        parsed = briq.parse(export())
        self.assertEqual((parsed.label, str(parsed.start), str(parsed.end), parsed.balance),
                         ("Briq.mx", "2026-11-02", "2026-11-20", Decimal("123.50")))
        self.assertEqual((parsed.source, parsed.setting, parsed.account_types), ("briq", "briq", ("investment",)))
        self.assertEqual((parsed.statement, parsed.valuation), (None, None))

    def test_cash_rows_are_transactions_with_their_signed_amounts_oldest_first(self):
        parsed = briq.parse(export())
        self.assertEqual([(str(t.date), t.name, t.amount) for t in parsed.transactions], [
            ("2026-11-02", "Rendimiento generado durante el fondeo de una campaña", Decimal("2.00")),
            ("2026-11-05", "Depósito desde cuenta de banco", Decimal("5000.00")),
            ("2026-11-20", "Pago de interés de Casa Ejemplo - Campaña 7", Decimal("30.00")),
            ("2026-11-20", "Retención de ISR de intereses de Casa Ejemplo - Campaña 7", Decimal("-6.00")),
            ("2026-11-20", "Comisión de Briq.mx de Casa Ejemplo - Campaña 7", Decimal("-0.50"))])

    def test_each_investment_is_a_purchase_of_briqmx_at_price_one(self):
        self.assertEqual([(str(p.date), p.ticker, p.quantity, p.price) for p in briq.parse(export()).purchases], [
            ("2026-11-02", "BRIQMX", Decimal("2.00"), Decimal(1)), ("2026-11-05", "BRIQMX", Decimal("4900.00"), Decimal(1))])

    def test_utf8_with_bom_utf8_and_windows_1252_read_the_same(self):
        def read(data):
            return [(t.date, t.name, t.amount, t.external_id) for t in briq.parse(data).transactions]
        expected = read(export())
        for encoding in ("utf-8", "utf-8-sig", "cp1252"):
            for eol in ("\n", "\r\n"):
                with self.subTest(encoding=encoding, eol=eol):
                    self.assertEqual(read(export(eol=eol, encoding=encoding)), expected)

    def test_amounts_may_have_one_or_two_decimals_or_none(self):
        parsed = briq.parse(export([
            "01 dic 2026,Depósito desde cuenta de banco,100,100",
            "02 dic 2026,Depósito desde cuenta de banco,0.5,100.5",
            "03 dic 2026,Depósito desde cuenta de banco,1.25,101.75"]))
        self.assertEqual([str(t.amount) for t in parsed.transactions], ["100.00", "0.50", "1.25"])
        self.assertEqual(str(parsed.balance), "101.75")

    def test_a_zero_amount_on_a_known_row_type_is_accepted_and_neither_posted_nor_bought(self):
        rows = ["01 dic 2026,Depósito desde cuenta de banco,100.00,100.00",
                "02 dic 2026,Retención de ISR de intereses de Casa Ejemplo,0.00,100.00",
                "02 dic 2026,Pago de interés de Casa Ejemplo,0.00,100.00",
                "03 dic 2026,Inversión en campaña Casa Ejemplo,0.00,100.00"]
        parsed = briq.parse(export(rows))
        self.assertEqual([t.name for t in parsed.transactions], ["Depósito desde cuenta de banco"])
        self.assertEqual(parsed.purchases, [])

    def test_every_month_abbreviation(self):
        for number, month in enumerate("ene feb mar abr may jun jul ago sep oct nov dic".split(), start=1):
            row = f"01 {month} 2026,Depósito desde cuenta de banco,1.00,1.00"
            self.assertEqual(briq.parse(export([row])).transactions[0].date.month, number)

    def test_quoted_fields_with_commas_are_one_field(self):
        row = '01 dic 2026,"Pago de interés de Casa, Campaña 3",1.00,1.00'
        self.assertEqual(briq.parse(export([row])).transactions[0].name, "Pago de interés de Casa, Campaña 3")

    def test_there_is_nothing_to_check_the_account_against(self):
        self.assertIsNone(briq.check(briq.parse(export()), {"sure_account_id": "x"}))


class Refusals(unittest.TestCase):
    def refused(self, data: bytes, message: str = ""):
        with self.assertRaisesRegex(Refused, message):
            briq.parse(data)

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
        return {(t.date, t.name, t.amount): t.external_id for t in briq.parse(export(rows)).transactions}

    def test_ids_are_stable_and_distinct(self):
        ids = [t.external_id for t in briq.parse(export()).transactions]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertTrue(all(i.startswith("briq-") and len(i) == 29 for i in ids))
        self.assertEqual(ids, [t.external_id for t in briq.parse(export()).transactions])
        self.assertEqual(ids, [t.external_id for t in briq.parse(export(encoding="cp1252", eol="\r\n")).transactions])

    def test_the_same_amount_spelled_differently_is_the_same_row(self):
        short = [r.replace("5000.00,5000.00", "5000,5000.0") for r in ROWS]
        self.assertEqual(sorted(self.ids(short).values()), sorted(self.ids(ROWS).values()))

    def test_a_row_inserted_anywhere_in_a_later_download_keeps_every_earlier_id(self):
        inserted = ROWS[:5] + ["20 nov 2026,Depósito desde cuenta de banco,10.00,140.00",
                               "20 nov 2026,Retención de ISR de intereses de Casa Ejemplo - Campaña 7,-6.00,134.00",
                               "20 nov 2026,Comisión de Briq.mx de Casa Ejemplo - Campaña 7,-0.50,133.50"]
        before = [t.external_id for t in briq.parse(export()).transactions]
        after = [t.external_id for t in briq.parse(export(inserted)).transactions]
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
        before = [t.external_id for t in briq.parse(export(twin)).transactions]
        self.assertEqual(len(set(before)), 2)
        later = twin + ["02 dic 2026,Inversión en campaña Casa Ejemplo,-100.00,0.00",
                        "02 dic 2026,Depósito desde cuenta de banco,100.00,100.00"]
        self.assertEqual([t.external_id for t in briq.parse(export(later)).transactions][:2], before)




if __name__ == "__main__":
    unittest.main()
