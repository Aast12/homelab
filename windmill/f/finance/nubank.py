# requirements:
# pypdf==6.21.4

"""Read Nubank México statements (PDF) for the Sure import.

Two statement kinds are recognised:
  - the debit account ("Cuenta Nu"): every movement except moves between the
    account and its cajitas, plus the month's interest; balance = cuenta +
    cajitas + crédito con garantía.
  - the credit card ("Tarjeta de Crédito Nu"): every regular charge and payment,
    MSI as one charge per instalment; balance = regular balance + pending MSI.

Each statement is checked against its own summary before anything is written.

Windmill library module, registered in f/finance/sure_import.
"""

from __future__ import annotations

import dataclasses
import functools
import io
import re
from decimal import Decimal

from f.finance.importer import Parsed, Refused, Statement, Transaction, Valuation, money, occurrence_ids, spanish_date

MAX_BYTES = 25 * 1024 * 1024
DATE = r"(\d{2}) ([A-Z]{3}) (\d{4})"
AMOUNT = r"([+-])\$([\d,]+\.\d{2})"


@dataclasses.dataclass(kw_only=True)
class Nubank(Parsed):
    kind: str                # "debit" or "credit"
    ref: str                 # account number or card last 4
    holder: str = ""         # credit: the primary cardholder, lowercase; empty when the PDF names none or several


@functools.lru_cache(maxsize=1)
def pdf_text(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise Refused("Expected a statement PDF of at most 25 MiB")
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        return "\n".join(p.extract_text(extraction_mode="layout") for p in reader.pages)
    except (pypdf.errors.PyPdfError, ValueError) as e:
        raise Refused(f"not a readable PDF: {e}") from None


def kind_of(text: str) -> str | None:
    if "Tarjeta de Crédito Nu" in text:
        return "credit"
    if "Cuenta Nu:" in text and "Detalle de movimientos en tu cuenta" in text:
        return "debit"
    return None


def claims(file: bytes, filename: str) -> bool:
    return file.startswith(b"%PDF-") and kind_of(pdf_text(file)) is not None


def check(parsed: Nubank, setting: dict) -> None:
    if parsed.kind == "credit" and (
            not parsed.holder or parsed.holder != " ".join(str(setting.get("primary_holder", "")).split()).casefold()):
        raise Refused("The cardholder does not match the configured Nubank account")
    if parsed.ref != setting.get("statement_ref"):
        raise Refused("The statement does not match the configured Nubank account")


WRAPPED_YEARS = re.compile(r"^(?P<line>.*)\n[ \t]*(?P<years>\d{4}(?:[ \t]+\d{4})?)[ \t]*$", re.M)
DATE_NO_YEAR = re.compile(r"\b(\d{2} [A-Z]{3})\b(?! \d{4})")


def unwrap_years(text: str) -> str:
    """Put years that the PDF wrapped onto the next line back after their dates.

    Some statements print "07 AGO" on one line and "2026" alone below it.
    """
    def fix(m: re.Match) -> str:
        years = m.group("years").split()
        line = m.group("line")
        if len(DATE_NO_YEAR.findall(line)) < len(years):
            return m.group(0)
        for y in years:
            line = DATE_NO_YEAR.sub(lambda d: f"{d.group(1)} {y}", line, count=1)
        return line
    return WRAPPED_YEARS.sub(fix, text)


def parse(file: bytes) -> Nubank:
    return from_text(pdf_text(file), file)


def from_text(text: str, pdf: bytes) -> Nubank:
    text = unwrap_years(text)
    kind = kind_of(text)
    if not kind:
        raise Refused("not a Nubank debit or credit card statement")
    st = (parse_credit if kind == "credit" else parse_debit)(text, pdf)
    # Same date, name and amount can repeat in one statement (two identical
    # coffees); the occurrence number keeps their ids apart and stable.
    ids = occurrence_ids([(st.kind, st.ref, t.date, t.name, -t.amount) for t in st.transactions], f"nu-{st.kind}-")
    for t, external_id in zip(st.transactions, ids):
        t.external_id = external_id
    return st


def summary_amount(text: str, label: str) -> Decimal:
    m = re.search(re.escape(label) + r"\s+([+-]?)\$([\d,]+\.\d{2})", text)
    if not m:
        raise Refused(f"summary line not found: {label}")
    return money(m.group(2)) * (-1 if m.group(1) == "-" else 1)


TYPES = {"debit": ("Nu Débito", "depository"), "credit": ("Nu Crédito", "credit_card")}


def build(kind: str, label: str, ref: str, pdf: bytes, start, end, opening: Decimal | None, closing: Decimal,
          transactions: list[Transaction], holder: str = "") -> Nubank:
    name, account_type = TYPES[kind]
    return Nubank(
        label=label, start=start, end=end, balance=closing, source="nubank", setting=f"nubank_{kind}",
        account_types=(account_type,), transactions=transactions,
        statement=Statement(pdf, f"{name} {start} a {end}.pdf", start, end, opening, closing),
        valuation=Valuation(end, closing, f"Saldo según estado de cuenta Nu {start} a {end}"),
        kind=kind, ref=ref, holder=holder)


# ------------------------------------------------------------------ debit

CAJITA_MOVE = re.compile(r"^(Depósito en Cajita|Retiro de Cajita):")


def parse_debit(text: str, pdf: bytes) -> Nubank:
    acct = re.search(r"Cuenta Nu:\s*(\d+)", text).group(1)
    pm = re.search(r"Periodo: del (\d{2})(?: ([a-z]{3}))? al (\d{2}) ([a-z]{3}) (\d{4})", text)
    if not pm:
        raise Refused("debit statement: period not found")
    d1, m1, d2, m2, y = pm.groups()
    end = spanish_date(d2, m2, y)
    start = spanish_date(d1, m1 or m2, y)
    if start > end:                       # "del 15 dic al 14 ene 2027"
        start = start.replace(year=start.year - 1)

    body = text.split("Detalle de movimientos en tu cuenta", 1)[1]
    body = body.split("Con estos movimientos", 1)[0]

    line = re.compile(rf"^\s*{DATE}\s{{2,}}(.+?)\s{{2,}}{AMOUNT}\s*$")
    txns: list[Transaction] = []
    current: Transaction | None = None
    for raw in body.splitlines():
        m = line.match(raw)
        if m:
            d, mon, y, name, sign, amt = m.groups()
            name = " ".join(name.split())
            if CAJITA_MOVE.match(name):
                current = None
                continue
            value = money(amt)
            current = Transaction(spanish_date(d, mon, y), name, -value if sign == "-" else value)
            txns.append(current)
            continue
        detail = " ".join(raw.split())
        if not detail:
            continue
        if detail.startswith(("Nubank, S.A.", "FECHA")):
            current = None        # page footer or table header: details never cross a page
            continue
        if current:               # SPEI details, "Comisión … $34.80" (already in the amount)
            current.notes = f"{current.notes} {detail}".strip()

    deposits = summary_amount(text, "Depósitos")
    spending = summary_amount(text, "Gastos")
    fees = summary_amount(text, "Comisiones cobradas por Nu")
    interest = summary_amount(text, "Dinero generado este mes")
    opening = summary_amount(text, "Saldo inicial")
    closing = summary_amount(text, "Saldo al generar este estado de cuenta")

    got_in = sum((t.amount for t in txns if t.amount > 0), Decimal(0))
    got_out = -sum((t.amount for t in txns if t.amount < 0), Decimal(0))
    if got_in != deposits or got_out != -spending:
        raise Refused(
            f"debit statement does not add up: movements in {got_in} vs Depósitos {deposits}, "
            f"out {got_out} vs Gastos {-spending}")
    if opening + deposits + spending - fees + interest != closing:
        raise Refused("debit statement summary does not reconcile to its closing balance")

    if interest:
        txns.append(Transaction(end, "Rendimientos Cuenta Nu", interest, "Dinero generado este mes, después de impuestos"))
    if fees:
        txns.append(Transaction(end, "Comisiones cobradas por Nu", -fees))

    return build("debit", "Cuenta Nu (débito)", acct, pdf, start, end, opening, closing, txns)


# ------------------------------------------------------------------ credit

def parse_credit(text: str, pdf: bytes) -> Nubank:
    card = re.search(r"Número de tarjeta:\s*X{4}-X{4}-X{4}-(\d{4})", text).group(1)
    cut = re.search(rf"Fecha de corte:\s+{DATE}", text)
    start = re.search(rf"Periodo:\s+{DATE} al", text) or re.search(rf"{DATE} al \d{{2}} [A-Z]{{3}}", text)
    if not cut or not start:
        raise Refused("credit statement: period or cut-off date not found")
    end = spanish_date(*cut.groups())
    begin = spanish_date(*start.groups())

    line = re.compile(rf"^\s*{DATE}\s+{DATE}\s+(.+?)\s{{2,}}{AMOUNT}\s*$")
    txns: list[Transaction] = []
    current: Transaction | None = None
    holder = ""
    # When a balance is not paid in full, Nubank moves it on the due date with a
    # "Saldo revolvente" charge (left out of Total de cargos) and sometimes a
    # matching "Crédito de saldo revolvente" credit (counted in Total de abonos).
    # Both are the debt already owed, not spending or payments: skipped.
    revolving_credits = Decimal(0)
    got_charges = got_credits = Decimal(0)
    in_section = False
    for raw in text.splitlines():
        s = " ".join(raw.split())
        if "CARGOS, ABONOS Y COMPRAS REGULARES (NO A MESES)" in s:
            in_section = True
            current = None
            continue
        if not in_section:
            continue
        if s.startswith("Total de cargos"):
            break
        if s.startswith(("Tarjeta titular:", "Tarjeta adicional:")):
            holder = s if s.startswith("Tarjeta adicional:") else ""
            continue
        m = line.match(raw)
        if m:
            od, om, oy, cd, cm, cy, name, sign, amt = m.groups()
            op_date, charge_date = spanish_date(od, om, oy), spanish_date(cd, cm, cy)
            # MSI and payment plans carry the original purchase date; book them
            # on the date they were charged in this period.
            when = op_date if op_date >= begin else charge_date
            name = re.sub(r"\s*\|\s*RFC:.*$", "", " ".join(name.split()))
            value = money(amt)
            if name in ("Saldo revolvente", "Crédito de saldo revolvente"):
                if sign == "-":
                    revolving_credits -= value
                current = None
                continue
            # "Total de cargos" leaves out charges dated after the cut-off (the IVA on a
            # payment plan, charged the next day) although the table lists them; they
            # are still real charges and are imported.
            if sign == "+" and charge_date <= end:
                got_charges += value
            elif sign == "-":
                got_credits -= value
            current = Transaction(when, name, -value if sign == "+" else value, holder)
            txns.append(current)
            continue
        if re.match(rf"^\s*{DATE}\s+{DATE}\s+", raw):
            current = None        # informational line without a signed amount
            continue
        if current and s.startswith(("Tarjeta virtual", "Tarjeta física", "Abono", "Tarjeta digital")):
            current.notes = f"{current.notes} | {s}".strip(" |")

    charges = summary_amount(text, "Total de cargos")
    credits = summary_amount(text, "Total de abonos")
    if got_charges != charges or got_credits + revolving_credits != credits:
        raise Refused(
            f"credit statement does not add up: charges {got_charges} vs Total de cargos {charges}, "
            f"credits {got_credits} vs Total de abonos {credits}")

    regular = summary_amount(text, "Saldo cargos regulares")
    msi = summary_amount(text, "Saldo cargos a meses")
    holders = {" ".join(name.split()).casefold() for name in
               re.findall(r"(?m)^\s*Tarjeta titular:[ \t]*([^\r\n]*)$", text)}
    return build("credit", f"Tarjeta de crédito ••{card}", card, pdf, begin, end, None, regular + msi, txns,
                 holders.pop() if len(holders) == 1 else "")
