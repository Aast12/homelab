"""Import a Briq.mx transaction export (CSV) into Sure.

Deposits, interest and yield are income transactions; withheld tax and fees
are expense transactions. An investment in a campaign is a purchase of one
manual security, BRIQMX, at price 1, so Sure's account shows the cash in Briq
and one holding for the money in campaigns, not one per project. Any other row
type fails the import until it is added here.

The running balance is checked before anything is written. Every transaction
carries a stable external id (date, description, amount and how many identical
rows came before it). Trades have none, so the account's BRIQMX trades are
counted by date and amount first. Importing the same file again, or a later
export with more rows, creates only the new ones.

Windmill entry point: f/finance/briq.
"""

from __future__ import annotations

import csv
import dataclasses
import datetime as dt
import hashlib
import io
import json
import re
import uuid
from collections import Counter
from decimal import Decimal

from f.finance.nubank import SURE_URL, StatementError, Sure, bank_variable, post_transactions

MAX_BYTES = 1024 * 1024
SOURCE = "briq"
TICKER = "BRIQMX"
HEADER = ["Fecha", "Descripcion", "Cantidad", "Saldo"]
MONTHS = {m: i + 1 for i, m in enumerate("ene feb mar abr may jun jul ago sep oct nov dic".split())}
DATE = re.compile(rf"([0-9]{{2}}) ({'|'.join(MONTHS)}) ([0-9]{{4}})")
MONEY = re.compile(r"-?[0-9]{1,12}(?:\.[0-9]{1,2})?")
CAMPAIGN = r"\S(?:.*\S)?"

# description, sign of the amount, what the row is
KINDS = [
    (r"Depósito desde cuenta de banco", 1, "income"),
    (rf"Pago de interés de {CAMPAIGN}", 1, "income"),
    (r"Rendimiento generado durante el fondeo de una campaña", 1, "income"),
    (rf"Retención de ISR de intereses de {CAMPAIGN}", -1, "expense"),
    (rf"Comisión de Briq\.mx de {CAMPAIGN}", -1, "expense"),
    (rf"Inversión en campaña {CAMPAIGN}", -1, "investment"),
]


@dataclasses.dataclass
class Row:
    date: dt.date
    description: str
    amount: Decimal          # signed: positive = money in
    balance: Decimal
    kind: str
    external_id: str = ""

    @property
    def posted(self) -> bool:
        return self.kind != "investment" and self.amount != 0

    @property
    def traded(self) -> bool:
        return self.kind == "investment" and self.amount != 0

    def __str__(self) -> str:
        return f"{self.date} | {self.description} | {self.amount}"


def decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise StatementError("The file is not UTF-8 or Windows-1252 text")


def parse_row(n: int, fields: list[str]) -> Row:
    if len(fields) != 4:
        raise StatementError(f"Row {n} has {len(fields)} fields, expected 4")
    text, description, amount, balance = fields
    day = DATE.fullmatch(text)
    if not day or not MONEY.fullmatch(amount) or not MONEY.fullmatch(balance) or not description.isprintable():
        raise StatementError(f"Row {n} is not a valid Briq.mx row: {fields}")
    try:
        date = dt.date(int(day[3]), MONTHS[day[2]], int(day[1]))
    except ValueError:
        raise StatementError(f"Row {n} has an impossible date: {text}") from None
    amount, balance = (Decimal(v).quantize(Decimal("0.01")) for v in (amount, balance))
    kind = next((k for pattern, sign, k in KINDS if re.fullmatch(pattern, description) and amount * sign >= 0), None)
    if not kind:
        raise StatementError(f"Unknown Briq.mx row type or wrong sign: {date} | {description} | {amount}")
    return Row(date, description, amount, balance, kind)


def parse(data: bytes) -> list[Row]:
    """The file's rows, oldest first."""
    if not data or len(data) > MAX_BYTES:
        raise StatementError("Expected a Briq.mx CSV of at most 1 MiB")
    try:
        lines = list(csv.reader(io.StringIO(decode(data), newline=""), strict=True))
    except csv.Error as e:
        raise StatementError(f"The file is not valid CSV: {e}") from None
    if lines[:1] != [HEADER]:
        raise StatementError("Expected the header Fecha,Descripcion,Cantidad,Saldo")
    if len(lines) == 1:
        raise StatementError("The file has no rows")
    rows = [parse_row(n, fields) for n, fields in enumerate(lines[1:], start=2)][::-1]
    for before, row in zip(rows, rows[1:]):
        if before.balance + row.amount != row.balance:
            raise StatementError(f"The balance does not add up at {row}: {before.balance} + {row.amount} is not {row.balance}")
    seen: dict[tuple, int] = {}
    for row in rows:
        key = (row.date, row.description, row.amount)
        seen[key] = seen.get(key, 0) + 1
        row.external_id = "briq-" + hashlib.sha256("|".join(map(str, (*key, seen[key]))).encode()).hexdigest()[:24]
    return rows


def import_rows(rows: list[Row], sure: Sure, account: str) -> tuple[int, int]:
    return post_transactions(sure, account, SOURCE, ({
        "date": r.date.isoformat(),
        "amount": str(abs(r.amount)),
        "nature": r.kind,
        "name": r.description,
        "external_id": r.external_id,
    } for r in rows if r.posted))


def existing_trades(sure: Sure, account: str) -> Counter:
    """How many BRIQMX trades the account has for each (date, quantity)."""
    found, page = Counter(), 1
    while True:
        _, res = sure.call("GET", f"/api/v1/trades?account_id={account}&per_page=100&page={page}")
        found.update((t["date"], Decimal(str(t["qty"])))
                     for t in res["trades"] if (t.get("security") or {}).get("ticker") == TICKER)
        if page >= res["pagination"]["total_pages"]:
            return found
        page += 1


def import_trades(rows: list[Row], sure: Sure, account: str) -> tuple[int, int]:
    """Buy BRIQMX for each investment, skipping the ones Sure already has (the n-th identical row needs n trades)."""
    have, seen, created = existing_trades(sure, account), Counter(), 0
    for r in rows:
        if not r.traded:
            continue
        key = (r.date.isoformat(), -r.amount)
        seen[key] += 1
        if seen[key] > have[key]:
            sure.call("POST", "/api/v1/trades", {"trade": {
                "account_id": account, "date": key[0], "type": "buy", "qty": str(key[1]), "price": "1",
                "manual_ticker": TICKER, "currency": "MXN"}})
            created += 1
    return created, sum(seen.values()) - created


def render(rows: list[Row], counts: tuple[tuple[int, int], tuple[int, int]] | None) -> str:
    lines = [f"Briq.mx, {rows[0].date} a {rows[-1].date}", f"Saldo en efectivo: ${rows[-1].balance:,}"]
    if counts:
        for label, new_word, (new, old) in zip(("Movimientos", "Inversiones"), ("nuevos", "nuevas"), counts):
            lines.append(f"{label}: {new} {new_word}, {old} ya estaban")
    else:
        lines += [f"Movimientos: {sum(r.posted for r in rows)}", f"Inversiones: {sum(r.traded for r in rows)}",
                  "(prueba: no se escribió nada en Sure)"]
    return "\n".join(lines) + "\n"


def main(csv: bytes, dry_run: bool = False) -> str:
    """Check a Briq.mx export and optionally import it into Sure."""
    rows = parse(csv)
    if dry_run:
        return render(rows, None)
    account = str(uuid.UUID(json.loads(bank_variable("briq"))["sure_account_id"]))
    sure = Sure(SURE_URL, bank_variable("sure_api_key"))
    _, found = sure.call("GET", f"/api/v1/accounts/{account}")
    if found.get("account_type") != "investment":
        raise StatementError(f"The Sure account is of type {found.get('account_type')}; it must be Investment, "
                             "or Sure refuses the investments")
    return render(rows, (import_rows(rows, sure, account), import_trades(rows, sure, account)))
