"""The pipeline every Sure import runs, the Windmill settings it reads, and the readers the sources share.

A source is a module with claims(file) -> bool and parse(file) -> Parsed. run() hands the file to the one
source that claims it, then writes what the source parsed to Sure.

Windmill library module, used by f/finance/sure_import and the sources.
"""

from __future__ import annotations

import csv
import datetime as dt
import functools
import hashlib
import io
import json
import os
import urllib.request
import uuid
from collections import Counter
from decimal import Decimal, InvalidOperation
from types import ModuleType

from f.finance.records import STATEMENT_FIELDS, Filed, Parsed, Refused
from f.finance.sure import SURE_URL, Sure

MAX_BYTES = 25 * 1024 * 1024
MONTHS = {m: i + 1 for i, m in enumerate("ENE FEB MAR ABR MAY JUN JUL AGO SEP OCT NOV DIC".split())}
CENT = Decimal("0.01")


def variable(name: str) -> str:
    """The value of the Windmill variable f/finance/<name>."""
    request = urllib.request.Request(
        f"{os.environ['BASE_INTERNAL_URL']}/api/w/{os.environ['WM_WORKSPACE']}/variables/get_value/f/finance/{name}",
        headers={"Authorization": "Bearer " + os.environ["WM_TOKEN"]})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def target(setting: str) -> tuple[dict, str]:
    """The settings variable and the Sure account it names."""
    try:
        value = json.loads(variable(setting))
        return value, str(uuid.UUID(value["sure_account_id"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused(f"The setting {setting} must be a JSON object with sure_account_id, a UUID") from None


def decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise Refused("The file is not UTF-8 or Windows-1252 text")


def csv_records(data: bytes):
    return csv.reader(io.StringIO(decode(data), newline=""), strict=True)


def has_header(data: bytes, header: list[str]) -> bool:
    """Whether the first CSV record of the file is exactly the header; a file that is not CSV text is not."""
    try:
        return next(csv_records(data), None) == header
    except (Refused, csv.Error):
        return False


def read_csv(data: bytes, header: list[str]) -> list[list[str]]:
    """The records under the exact header."""
    try:
        records = list(csv_records(data))
    except csv.Error as e:
        raise Refused(f"The file is not valid CSV: {e}") from None
    if records[:1] != [header]:
        raise Refused(f"Expected the header {','.join(header)}")
    return records[1:]


@functools.lru_cache(maxsize=1)
def pdf_text(data: bytes) -> str:
    """The text of every page; the one PDF claimed and then parsed is read once."""
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        return "\n".join(p.extract_text(extraction_mode="layout") for p in reader.pages)
    except (pypdf.errors.PyPdfError, ValueError) as e:
        raise Refused(f"not a readable PDF: {e}") from None


def spanish_date(day: str, month: str, year: str) -> dt.date:
    """A date from digits and an abbreviated Spanish month in any case; ValueError when the date does not exist."""
    if month.upper() not in MONTHS:
        raise ValueError(f"unknown month {month}")
    return dt.date(int(year), MONTHS[month.upper()], int(day))


def money(text: str) -> Decimal:
    try:
        amount = Decimal(text.replace(",", "").replace("$", "").strip()).quantize(CENT)
    except InvalidOperation:
        amount = Decimal("NaN")
    if not amount.is_finite():
        raise Refused(f"not an amount: {text}")
    return amount


def occurrence_ids(keys: list[tuple], prefix: str) -> list[str]:
    """A stable id per key, oldest first: the n-th identical key gets n, so a longer file keeps the ids of the rows it repeats."""
    seen, ids = Counter(), []
    for key in keys:
        seen[key] += 1
        ids.append(prefix + hashlib.sha256("|".join(map(str, (*key, seen[key]))).encode()).hexdigest()[:24])
    return ids


def render(parsed: Parsed, *, filed: Filed | None = None, moved: tuple[int, int] | None = None,
           bought: tuple[int, int] | None = None) -> str:
    """The summary in Spanish; a dry run is a call without `moved`."""
    lines = [f"{parsed.label}, {parsed.start} a {parsed.end}", f"Saldo: ${parsed.balance:,}"]
    if moved is None:
        lines.append(f"Movimientos: {len(parsed.transactions)}")
        if parsed.purchases:
            lines.append(f"Inversiones: {len(parsed.purchases)}")
        lines.append("(prueba: no se escribió nada en Sure)")
        return "\n".join(lines) + "\n"
    lines.append(f"Movimientos: {moved[0]} nuevos, {moved[1]} ya estaban")
    if bought:
        lines.append(f"Inversiones: {bought[0]} nuevas, {bought[1]} ya estaban")
    if filed:
        label = {f: text for f, (_, text) in STATEMENT_FIELDS.items()}
        read = ", ".join(f"{label[f]} {v}" for f, v in filed.read.items())
        lines += [f"Estado de cuenta en Sure: {'ya estaba' if filed.already_there else 'sí'}",
                  f"Sure leyó ({', '.join(filed.read_from) or 'nada'}): {read or 'nada'}",
                  "Corregido con lo nuestro: " + (", ".join(
                      f"{label[f]} {old or 'vacío'} → {new}" for f, (old, new) in filed.corrected.items()) or "nada")]
    return "\n".join(lines) + "\n"


def normal(text: str) -> str:
    return " ".join(text.split()).casefold()


def run(file: bytes, dry_run: bool, sources: tuple[ModuleType, ...]) -> str:
    """Import the file with the one source that claims it and return the summary."""
    if len(file) > MAX_BYTES:
        raise Refused(f"Expected a file of at most {MAX_BYTES // 2**20} MiB")
    claimed = [s for s in sources if s.claims(file)]
    if len(claimed) != 1:
        raise Refused("no importer for this file" if not claimed else "more than one importer claims this file")
    parsed = claimed[0].parse(file)
    if dry_run:
        return render(parsed)
    setting, account = target(parsed.setting)
    for key, wanted in parsed.expects.items():
        got = setting.get(key)
        if not wanted or not isinstance(got, str) or normal(got) != normal(wanted):
            raise Refused(f"The file does not match {key} in the setting {parsed.setting}")
    client = Sure(SURE_URL, variable("sure_api_key"))
    if parsed.account_types:
        actual = client.account_type(account)
        if actual not in parsed.account_types:
            raise Refused(f"The Sure account is of type {actual}; it must be {' or '.join(parsed.account_types)}")
    filed = client.file_statement(account, parsed.statement) if parsed.statement else None
    if filed and filed.account != account:
        raise Refused("The filed PDF belongs to a different or unassigned Sure account")
    moved = client.post_transactions(account, parsed.source, parsed.transactions)
    bought = client.post_purchases(account, parsed.purchases) if parsed.purchases else None
    if parsed.valuation:
        client.upsert_valuation(account, parsed.valuation)
    return render(parsed, filed=filed, moved=moved, bought=bought)
