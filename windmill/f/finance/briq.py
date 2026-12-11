"""Read a Briq.mx transaction export (CSV) for the Sure import.

Deposits, interest and yield are income transactions; withheld tax and fees are expense transactions. An
investment in a campaign is a purchase of one manual security, BRIQMX, at price 1, so Sure's account shows
the cash in Briq.mx and one holding for the money in campaigns, not one per project. Any other row type
fails the import until it is added here. The running balance is checked before anything is written.

Windmill library module, registered in f/finance/sure_import.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
from decimal import Decimal

from f.finance.importer import MONTHS, has_header, money, occurrence_ids, read_csv, spanish_date
from f.finance.records import Parsed, Purchase, Refused, Transaction

TICKER = "BRIQMX"
HEADER = ["Fecha", "Descripcion", "Cantidad", "Saldo"]
DATE = re.compile(rf"([0-9]{{2}}) ({'|'.join(m.lower() for m in MONTHS)}) ([0-9]{{4}})")
MONEY = re.compile(r"-?[0-9]{1,12}(?:\.[0-9]{1,2})?")
CAMPAIGN = r"\S(?:.*\S)?"

# description, sign of the amount, whether the row is an investment in a campaign
KINDS = [
    (r"Depósito desde cuenta de banco", 1, False),
    (rf"Pago de interés de {CAMPAIGN}", 1, False),
    (r"Rendimiento generado durante el fondeo de una campaña", 1, False),
    (rf"Retención de ISR de intereses de {CAMPAIGN}", -1, False),
    (rf"Comisión de Briq\.mx de {CAMPAIGN}", -1, False),
    (rf"Inversión en campaña {CAMPAIGN}", -1, True),
]


@dataclasses.dataclass
class Row:
    date: dt.date
    description: str
    amount: Decimal          # positive = money in
    balance: Decimal
    investment: bool

    def __str__(self) -> str:
        return f"{self.date} | {self.description} | {self.amount}"


def claims(file: bytes) -> bool:
    return has_header(file, HEADER)


def parse_row(n: int, fields: list[str]) -> Row:
    if len(fields) != 4:
        raise Refused(f"Row {n} has {len(fields)} fields, expected 4")
    text, description, amount, balance = fields
    day = DATE.fullmatch(text)
    if not day or not MONEY.fullmatch(amount) or not MONEY.fullmatch(balance) or not description.isprintable():
        raise Refused(f"Row {n} is not a valid Briq.mx row: {fields}")
    try:
        date = spanish_date(*day.groups())
    except ValueError:
        raise Refused(f"Row {n} has an impossible date: {text}") from None
    amount, balance = money(amount), money(balance)
    known = [investment for pattern, sign, investment in KINDS if re.fullmatch(pattern, description) and amount * sign >= 0]
    row = Row(date, description, amount, balance, any(known))
    if not known:
        raise Refused(f"Unknown Briq.mx row type or wrong sign: {row}")
    return row


def parse(file: bytes) -> Parsed:
    lines = read_csv(file, HEADER)
    if not lines:
        raise Refused("The file has no rows")
    rows = [parse_row(n, fields) for n, fields in enumerate(lines, start=2)][::-1]
    for before, row in zip(rows, rows[1:]):
        if before.balance + row.amount != row.balance:
            raise Refused(f"The balance does not add up at {row}: {before.balance} + {row.amount} is not {row.balance}")
    ids = occurrence_ids([(r.date, r.description, r.amount) for r in rows], "briq-")
    return Parsed(
        "Briq.mx", rows[0].date, rows[-1].date, rows[-1].balance, source="briq", setting="briq",
        account_types=("investment",),
        transactions=[Transaction(r.date, r.description, r.amount, external_id=i)
                      for r, i in zip(rows, ids) if not r.investment and r.amount != 0],
        purchases=[Purchase(r.date, TICKER, -r.amount, Decimal(1)) for r in rows if r.investment and r.amount != 0])
