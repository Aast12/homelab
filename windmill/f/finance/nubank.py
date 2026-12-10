# requirements:
# pypdf==6.21.4

"""Import Nubank México statements (PDF) into Sure.

Two statement kinds are recognised:
  - the debit account ("Cuenta Nu"): every movement except moves between the
    account and its cajitas, plus the month's interest; balance = cuenta +
    cajitas + crédito con garantía.
  - the credit card ("Tarjeta de Crédito Nu"): every regular charge and payment,
    MSI as one charge per instalment; balance = regular balance + pending MSI.

Each statement is checked against its own summary before anything is written,
and every transaction carries a stable external id, so importing the same PDF
again changes nothing.

Windmill entry point: f/finance/nubank.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import io
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from decimal import Decimal

MONTHS = {m: i + 1 for i, m in enumerate(
    "ENE FEB MAR ABR MAY JUN JUL AGO SEP OCT NOV DIC".split())}
DATE = r"(\d{2}) ([A-Z]{3}) (\d{4})"
AMOUNT = r"([+-])\$([\d,]+\.\d{2})"
SOURCE = "nubank"
SURE_URL = "http://sure-web.finance.svc.cluster.local"


class StatementError(Exception):
    """The PDF is not a statement we know, or it does not add up."""


@dataclasses.dataclass
class Txn:
    date: dt.date
    name: str
    amount: Decimal          # positive = money out (expense), negative = money in
    notes: str = ""
    external_id: str = ""
    charged: dt.date | None = None   # credit card: the date it was charged to the card


@dataclasses.dataclass
class Statement:
    kind: str                # "debit" or "credit"
    account_ref: str         # account number or card last 4
    period_start: dt.date
    period_end: dt.date
    balance: Decimal         # debit: money held; credit: amount owed
    transactions: list[Txn]
    # debit only: the credit statement's "Adeudo del periodo anterior" leaves out
    # pending MSI, so it is not the opening of the balance above
    opening: Decimal | None = None
    primary_holder: str = ""


def money(s: str) -> Decimal:
    return Decimal(s.replace(",", "").replace("$", "").strip())


def date_of(d: str, mon: str, y: str) -> dt.date:
    return dt.date(int(y), MONTHS[mon.upper()], int(d))


def pdf_text(data: bytes) -> str:
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        return "\n".join(p.extract_text(extraction_mode="layout") for p in reader.pages)
    except (pypdf.errors.PyPdfError, ValueError) as e:
        raise StatementError(f"not a readable PDF: {e}") from None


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


def parse(text: str) -> Statement:
    text = unwrap_years(text)
    if "Tarjeta de Crédito Nu" in text:
        st = parse_credit(text)
    elif "Cuenta Nu:" in text and "Detalle de movimientos en tu cuenta" in text:
        st = parse_debit(text)
    else:
        raise StatementError("not a Nubank debit or credit card statement")
    assign_ids(st)
    return st


def assign_ids(st: Statement) -> None:
    # Same date, name and amount can repeat in one statement (two identical
    # coffees); the occurrence number keeps their ids apart and stable.
    seen: dict[tuple, int] = {}
    for t in st.transactions:
        key = (t.date, t.name, t.amount)
        seen[key] = seen.get(key, 0) + 1
        raw = f"{st.kind}|{st.account_ref}|{t.date}|{t.name}|{t.amount}|{seen[key]}"
        t.external_id = f"nu-{st.kind}-{hashlib.sha256(raw.encode()).hexdigest()[:24]}"


def summary_amount(text: str, label: str) -> Decimal:
    m = re.search(re.escape(label) + r"\s+([+-]?)\$([\d,]+\.\d{2})", text)
    if not m:
        raise StatementError(f"summary line not found: {label}")
    return money(m.group(2)) * (-1 if m.group(1) == "-" else 1)


# ------------------------------------------------------------------ debit

CAJITA_MOVE = re.compile(r"^(Depósito en Cajita|Retiro de Cajita):")


def parse_debit(text: str) -> Statement:
    acct = re.search(r"Cuenta Nu:\s*(\d+)", text).group(1)
    pm = re.search(r"Periodo: del (\d{2})(?: ([a-z]{3}))? al (\d{2}) ([a-z]{3}) (\d{4})", text)
    if not pm:
        raise StatementError("debit statement: period not found")
    d1, m1, d2, m2, y = pm.groups()
    end = date_of(d2, m2, y)
    start = date_of(d1, m1 or m2, y)
    if start > end:                       # "del 15 dic al 14 ene 2027"
        start = start.replace(year=start.year - 1)

    body = text.split("Detalle de movimientos en tu cuenta", 1)[1]
    body = body.split("Con estos movimientos", 1)[0]

    line = re.compile(rf"^\s*{DATE}\s{{2,}}(.+?)\s{{2,}}{AMOUNT}\s*$")
    txns: list[Txn] = []
    current: Txn | None = None
    for raw in body.splitlines():
        m = line.match(raw)
        if m:
            d, mon, y, name, sign, amt = m.groups()
            name = " ".join(name.split())
            if CAJITA_MOVE.match(name):
                current = None
                continue
            value = money(amt)
            current = Txn(date_of(d, mon, y), name, value if sign == "-" else -value)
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

    got_in = -sum((t.amount for t in txns if t.amount < 0), Decimal(0))
    got_out = sum((t.amount for t in txns if t.amount > 0), Decimal(0))
    if got_in != deposits or got_out != -spending:
        raise StatementError(
            f"debit statement does not add up: movements in {got_in} vs Depósitos {deposits}, "
            f"out {got_out} vs Gastos {-spending}")
    if opening + deposits + spending - fees + interest != closing:
        raise StatementError("debit statement summary does not reconcile to its closing balance")

    if interest:
        txns.append(Txn(end, "Rendimientos Cuenta Nu", -interest,
                        "Dinero generado este mes, después de impuestos"))
    if fees:
        txns.append(Txn(end, "Comisiones cobradas por Nu", fees))

    return Statement("debit", acct, start, end, closing, txns, opening=opening)


# ------------------------------------------------------------------ credit

def parse_credit(text: str) -> Statement:
    card = re.search(r"Número de tarjeta:\s*X{4}-X{4}-X{4}-(\d{4})", text).group(1)
    cut = re.search(rf"Fecha de corte:\s+{DATE}", text)
    start = re.search(rf"Periodo:\s+{DATE} al", text) or re.search(rf"{DATE} al \d{{2}} [A-Z]{{3}}", text)
    if not cut or not start:
        raise StatementError("credit statement: period or cut-off date not found")
    end = date_of(*cut.groups())
    begin = date_of(*start.groups())

    line = re.compile(rf"^\s*{DATE}\s+{DATE}\s+(.+?)\s{{2,}}{AMOUNT}\s*$")
    txns: list[Txn] = []
    current: Txn | None = None
    holder = ""
    # When a balance is not paid in full, Nubank moves it on the due date with a
    # "Saldo revolvente" charge (left out of Total de cargos) and sometimes a
    # matching "Crédito de saldo revolvente" credit (counted in Total de abonos).
    # Both are the debt already owed, not spending or payments: skipped.
    revolving_credits = Decimal(0)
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
            op_date, charge_date = date_of(od, om, oy), date_of(cd, cm, cy)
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
            current = Txn(when, name, value if sign == "+" else -value, holder, charged=charge_date)
            txns.append(current)
            continue
        if re.match(rf"^\s*{DATE}\s+{DATE}\s+", raw):
            current = None        # informational line without a signed amount
            continue
        if current and s.startswith(("Tarjeta virtual", "Tarjeta física", "Abono", "Tarjeta digital")):
            current.notes = f"{current.notes} | {s}".strip(" |")

    charges = summary_amount(text, "Total de cargos")
    credits = summary_amount(text, "Total de abonos")
    # "Total de cargos" leaves out charges dated after the cut-off (the IVA on a
    # payment plan, charged the next day) although the table lists them; they
    # are still real charges and are imported.
    got_charges = sum((t.amount for t in txns if t.amount > 0 and t.charged <= end), Decimal(0))
    got_credits = sum((t.amount for t in txns if t.amount < 0), Decimal(0))
    if got_charges != charges or got_credits + revolving_credits != credits:
        raise StatementError(
            f"credit statement does not add up: charges {got_charges} vs Total de cargos {charges}, "
            f"credits {got_credits} vs Total de abonos {credits}")

    regular = summary_amount(text, "Saldo cargos regulares")
    msi = summary_amount(text, "Saldo cargos a meses")
    holders = {" ".join(name.split()).casefold() for name in
               re.findall(r"(?m)^\s*Tarjeta titular:[ \t]*([^\r\n]*)$", text)}
    primary_holder = holders.pop() if len(holders) == 1 else ""
    return Statement("credit", card, begin, end, regular + msi, txns, primary_holder=primary_holder)


# ------------------------------------------------------------------ Sure

class Sure:
    def __init__(self, url: str, key: str):
        self.url, self.key = url.rstrip("/"), key

    def call(self, method: str, path: str, body: dict | None = None,
             raw: bytes | None = None, ctype: str = "application/json") -> tuple[int, dict]:
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={
            "X-Api-Key": self.key, "Accept": "application/json", "Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Sure {method} {path}: HTTP {e.code}") from None

    def upload_statement(self, account: str, filename: str, pdf: bytes) -> tuple[int, dict]:
        boundary = uuid.uuid4().hex
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="account_id"\r\n\r\n{account}\r\n'.encode(),
            (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
             "Content-Type: application/pdf\r\n\r\n").encode() + pdf + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        return self.call("POST", "/api/v1/account_statements", raw=b"".join(parts),
                         ctype=f"multipart/form-data; boundary={boundary}")


# Statement fields Sure reads from the PDF, and how to compare them with ours.
STATEMENT_FIELDS = ("period_start_on", "period_end_on", "opening_balance", "closing_balance")


def statement_fields(st: Statement) -> dict[str, str]:
    ours = {"period_start_on": st.period_start.isoformat(), "period_end_on": st.period_end.isoformat(),
            "closing_balance": str(st.balance)}
    if st.opening is not None:
        ours["opening_balance"] = str(st.opening)
    return ours


def same(field: str, a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a == b
    return Decimal(a) == Decimal(b) if field.endswith("balance") else a == b


def file_statement(st: Statement, pdf: bytes, account: str, account_name: str, sure: Sure) -> dict:
    """Send the PDF to Sure's statement API and keep what Sure read from it."""
    name = f"{account_name} {st.period_start} a {st.period_end}.pdf"
    _, res = sure.upload_statement(account, name, pdf)
    data = res.get("data") or {}
    if not data.get("id"):
        raise RuntimeError("Sure did not return a filed statement ID")
    if (data.get("account") or {}).get("id") != account:
        raise StatementError("The filed PDF belongs to a different or unassigned Sure account")
    return {"filed": "ya estaba" if (res.get("meta") or {}).get("duplicate") else "sí",
            "id": data["id"], "read_from": data.get("read_from"),
            "sure_read": {f: data.get(f) for f in STATEMENT_FIELDS}}


def complete_statement(st: Statement, filed: dict, account: str, sure: Sure) -> dict:
    """Correct, from our checked values, what Sure read wrong or left blank."""
    ours = statement_fields(st)
    fixes = {f: v for f, v in ours.items() if not same(f, filed["sure_read"].get(f), v)}
    if fixes:
        sure.call("PATCH", f"/api/v1/account_statements/{filed['id']}",
                  {"expected_account_id": account, "statement": {**fixes, "currency": "MXN"}})
    return {**filed, "corrected": {f: [filed["sure_read"].get(f), v] for f, v in fixes.items()}}


def post_transactions(sure: Sure, account: str, source: str, items) -> tuple[int, int]:
    """Post each transaction; Sure answers 201 for a new external id and 200 for one it already has."""
    created = existing = 0
    for item in items:
        status, _ = sure.call("POST", "/api/v1/transactions", {"transaction": {
            "account_id": account, "currency": "MXN", "source": source, **item}})
        if status == 201:
            created += 1
        else:
            existing += 1
    return created, existing


def import_statement(st: Statement, pdf: bytes, sure: Sure, target: dict) -> dict:
    if st.kind == "credit" and (not st.primary_holder or
                                st.primary_holder != " ".join(target["primary_holder"].split()).casefold()):
        raise StatementError("The cardholder does not match the configured Nubank account")
    if st.account_ref != target["statement_ref"]:
        raise StatementError("The statement does not match the configured Nubank account")
    account = str(uuid.UUID(target["sure_account_id"]))
    name = "Nu Débito" if st.kind == "debit" else "Nu Crédito"
    # The statement goes to Sure first, so what Sure reads on its own is on record
    # before anything of ours is written.
    filed = file_statement(st, pdf, account, name, sure)
    filed = complete_statement(st, filed, account, sure)
    created, existing = post_transactions(sure, account, SOURCE, ({
        "date": t.date.isoformat(),
        "amount": str(abs(t.amount)),
        "nature": "expense" if t.amount > 0 else "income",
        "name": t.name,
        "notes": t.notes or None,
        "external_id": t.external_id,
    } for t in st.transactions))
    sure.call("POST", "/api/v1/valuations", {"upsert": True, "valuation": {
        "account_id": account, "date": st.period_end.isoformat(), "amount": str(st.balance),
        "notes": f"Saldo según estado de cuenta Nu {st.period_start} a {st.period_end}"}})
    return {
        "account": name,
        "period": f"{st.period_start} to {st.period_end}",
        "transactions_created": created,
        "transactions_already_there": existing,
        "balance": str(st.balance),
        "statement": filed,
    }


LABELS = {"period_start_on": "inicio", "period_end_on": "fin",
          "opening_balance": "saldo inicial", "closing_balance": "saldo final"}


def render(st: Statement, result: dict | None) -> str:
    kind = "Cuenta Nu (débito)" if st.kind == "debit" else f"Tarjeta de crédito ••{st.account_ref}"
    lines = [f"{kind}, {st.period_start} a {st.period_end}",
             f"Movimientos: {len(st.transactions)}", f"Saldo: ${st.balance:,}"]
    if result:
        s = result["statement"]
        lines += [f"Nuevos en Sure: {result['transactions_created']}",
                  f"Ya estaban: {result['transactions_already_there']}",
                  f"Estado de cuenta en Sure: {s['filed']}"]
        read = {f: v for f, v in s["sure_read"].items() if v is not None}
        lines.append(f"Sure leyó ({', '.join(s.get('read_from') or []) or 'nada'}): "
                     + (", ".join(f"{LABELS[f]} {v}" for f, v in read.items()) or "nada"))
        lines.append("Corregido con lo nuestro: " + (", ".join(
            f"{LABELS[f]} {old or 'vacío'} → {new}" for f, (old, new) in s["corrected"].items()) or "nada"))
    else:
        lines.append("(prueba: no se escribió nada en Sure)")
    return "\n".join(lines) + "\n"


def bank_variable(name: str) -> str:
    request = urllib.request.Request(
        f"{os.environ['BASE_INTERNAL_URL']}/api/w/{os.environ['WM_WORKSPACE']}/variables/get_value/f/finance/{name}",
        headers={"Authorization": "Bearer " + os.environ["WM_TOKEN"]})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def main(pdf: bytes, dry_run: bool = False) -> str:
    """Check a statement and optionally import it into Sure."""
    if len(pdf) > 25 * 1024 * 1024 or not pdf.startswith(b"%PDF-"):
        raise StatementError("Expected a statement PDF of at most 25 MiB")
    statement = parse(pdf_text(pdf))
    if dry_run:
        return render(statement, None)

    target = json.loads(bank_variable(f"nubank_{statement.kind}"))
    sure = Sure(SURE_URL, bank_variable("sure_api_key"))
    result = import_statement(statement, pdf, sure, target)
    return render(statement, result)
