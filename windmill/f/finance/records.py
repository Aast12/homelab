"""The values a source, the pipeline and the Sure client pass between them.

Windmill library module, imported by the sources, the pipeline and the Sure client; it imports none of them.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from decimal import Decimal


class Refused(Exception):
    """The file or the settings cannot be imported; the message says why."""


@dataclasses.dataclass
class Transaction:
    date: dt.date
    name: str
    amount: Decimal          # positive = money in
    notes: str = ""
    external_id: str = ""


@dataclasses.dataclass
class Purchase:
    date: dt.date
    ticker: str
    quantity: Decimal
    price: Decimal


@dataclasses.dataclass
class Statement:
    """The file a bank issued, which Sure keeps and reads for itself; start, end and the balances are the checked ones."""
    file: bytes
    name: str
    start: dt.date
    end: dt.date
    opening: Decimal | None   # None: Sure works it out
    closing: Decimal


# Each checked field of a Statement: what Sure's API calls it, and its label in the summary.
STATEMENT_FIELDS = {
    "start": ("period_start_on", "inicio"), "end": ("period_end_on", "fin"),
    "opening": ("opening_balance", "saldo inicial"), "closing": ("closing_balance", "saldo final")}


@dataclasses.dataclass
class Filed:
    """A Statement as Sure holds it after filing; read and corrected are keyed by STATEMENT_FIELDS."""
    account: str | None                      # the Sure account the filed statement belongs to
    already_there: bool
    read_from: list[str]
    read: dict[str, str]                     # what Sure read from the PDF
    corrected: dict[str, tuple[str | None, str]]   # (what Sure read, the checked value) where they differ


@dataclasses.dataclass
class Valuation:
    date: dt.date
    amount: Decimal
    notes: str


@dataclasses.dataclass
class Parsed:
    label: str
    start: dt.date
    end: dt.date
    balance: Decimal
    source: str                       # what Sure records as the origin of the transactions
    setting: str                      # the f/finance variable that holds the target Sure account
    transactions: list[Transaction]
    account_types: tuple[str, ...] = ()   # the Sure account types the file can go into; empty: any
    expects: dict[str, str] = dataclasses.field(default_factory=dict)   # setting key -> the value the file requires there
    purchases: list[Purchase] = dataclasses.field(default_factory=list)
    statement: Statement | None = None
    valuation: Valuation | None = None
