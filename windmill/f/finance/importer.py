"""The pipeline every Sure import runs, and the helpers the sources share.

A source is a module with claims(file, filename) -> bool, parse(file) -> Parsed and check(parsed, setting).
run() hands the file to the one source that claims it, then writes what the source parsed to Sure.

Windmill library module, used by f/finance/sure_import and the sources.
"""

from __future__ import annotations

import csv
import dataclasses
import datetime as dt
import hashlib
import io
import json
import uuid
from collections import Counter
from decimal import Decimal
from types import ModuleType

from f.finance.sure import SURE_URL, Refused, Sure, variable

MONTHS = {m: i + 1 for i, m in enumerate("ENE FEB MAR ABR MAY JUN JUL AGO SEP OCT NOV DIC".split())}
CENT = Decimal("0.01")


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
    account_types: tuple[str, ...]    # the Sure account types the file can go into
    transactions: list[Transaction]
    purchases: list[Purchase] = dataclasses.field(default_factory=list)
    statement: Statement | None = None
    valuation: Valuation | None = None


def decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise Refused("The file is not UTF-8 or Windows-1252 text")


def read_csv(data: bytes, header: list[str]) -> list[list[str]]:
    """The rows under the exact header."""
    try:
        lines = list(csv.reader(io.StringIO(decode(data), newline=""), strict=True))
    except csv.Error as e:
        raise Refused(f"The file is not valid CSV: {e}") from None
    if lines[:1] != [header]:
        raise Refused(f"Expected the header {','.join(header)}")
    return lines[1:]


def spanish_date(day: str, month: str, year: str) -> dt.date:
    """A date from digits and an abbreviated Spanish month in any case; ValueError when the date does not exist."""
    return dt.date(int(year), MONTHS[month.upper()], int(day))


def money(text: str) -> Decimal:
    return Decimal(text.replace(",", "").replace("$", "").strip()).quantize(CENT)


def occurrence_ids(keys: list[tuple], prefix: str) -> list[str]:
    """A stable id per key, oldest first: the n-th identical key gets n, so a later file keeps the ids of the earlier rows."""
    seen, ids = Counter(), []
    for key in keys:
        seen[key] += 1
        ids.append(prefix + hashlib.sha256("|".join(map(str, (*key, seen[key]))).encode()).hexdigest()[:24])
    return ids


LABELS = {"start": "inicio", "end": "fin", "opening": "saldo inicial", "closing": "saldo final"}


def render(parsed: Parsed, written: tuple | None) -> str:
    lines = [f"{parsed.label}, {parsed.start} a {parsed.end}", f"Saldo: ${parsed.balance:,}"]
    if written is None:
        lines.append(f"Movimientos: {len(parsed.transactions)}")
        if parsed.purchases:
            lines.append(f"Inversiones: {len(parsed.purchases)}")
        lines.append("(prueba: no se escribió nada en Sure)")
        return "\n".join(lines) + "\n"
    filed, (moved, kept), bought = written
    lines.append(f"Movimientos: {moved} nuevos, {kept} ya estaban")
    if bought:
        lines.append(f"Inversiones: {bought[0]} nuevas, {bought[1]} ya estaban")
    if filed:
        read = ", ".join(f"{LABELS[f]} {v}" for f, v in filed["read"].items())
        lines += [f"Estado de cuenta en Sure: {'ya estaba' if filed['already_there'] else 'sí'}",
                  f"Sure leyó ({', '.join(filed['read_from']) or 'nada'}): {read or 'nada'}",
                  "Corregido con lo nuestro: " + (", ".join(
                      f"{LABELS[f]} {old or 'vacío'} → {new}" for f, (old, new) in filed["corrected"].items()) or "nada")]
    return "\n".join(lines) + "\n"


def target(setting: str) -> tuple[dict, str]:
    """The settings variable and the Sure account it names."""
    try:
        value = json.loads(variable(setting))
        return value, str(uuid.UUID(value["sure_account_id"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused(f"The setting {setting} must be a JSON object with sure_account_id, a UUID") from None


def run(file: bytes, filename: str, dry_run: bool, sources: tuple[ModuleType, ...]) -> str:
    """Import the file with the one source that claims it and return the summary."""
    claimed = [s for s in sources if s.claims(file, filename)]
    if len(claimed) != 1:
        raise Refused("no importer for this file" if not claimed else "more than one importer claims this file")
    source = claimed[0]
    parsed = source.parse(file)
    if dry_run:
        return render(parsed, None)
    setting, account = target(parsed.setting)
    source.check(parsed, setting)
    client = Sure(SURE_URL, variable("sure_api_key"))
    actual = client.account_type(account)
    if actual not in parsed.account_types:
        raise Refused(f"The Sure account is of type {actual}; it must be {' or '.join(parsed.account_types)}")
    filed = client.file_statement(account, parsed.statement) if parsed.statement else None
    moved = client.post_transactions(account, parsed.source, parsed.transactions)
    bought = client.post_purchases(account, parsed.purchases) if parsed.purchases else None
    if parsed.valuation:
        client.upsert_valuation(account, parsed.valuation)
    return render(parsed, (filed, moved, bought))
