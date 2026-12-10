"""The only code that talks to Sure and to Windmill's variables.

Writes the importer's Transaction, Purchase, Statement and Valuation. Windmill library module, used by f/finance/importer.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid
from collections import Counter
from decimal import Decimal

SURE_URL = "http://sure-web.finance.svc.cluster.local"
CURRENCY = "MXN"
# What Sure's statement API calls the fields of a statement.
STATEMENT_FIELDS = {"start": "period_start_on", "end": "period_end_on",
                    "opening": "opening_balance", "closing": "closing_balance"}


class Refused(Exception):
    """The file or the settings cannot be imported; the message says why."""


def variable(name: str) -> str:
    """The value of the Windmill variable f/finance/<name>."""
    request = urllib.request.Request(
        f"{os.environ['BASE_INTERNAL_URL']}/api/w/{os.environ['WM_WORKSPACE']}/variables/get_value/f/finance/{name}",
        headers={"Authorization": "Bearer " + os.environ["WM_TOKEN"]})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def same(field: str, a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a == b
    return Decimal(a) == Decimal(b) if field in ("opening", "closing") else a == b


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

    def account_type(self, account: str) -> str | None:
        return self.call("GET", f"/api/v1/accounts/{account}")[1].get("account_type")

    def post_transactions(self, account: str, source: str, transactions: list[Transaction]) -> tuple[int, int]:
        """Post each transaction; Sure answers 201 for a new external id and 200 for one it already has."""
        created = existing = 0
        for t in transactions:
            status, _ = self.call("POST", "/api/v1/transactions", {"transaction": {
                "account_id": account, "currency": CURRENCY, "source": source, "date": t.date.isoformat(),
                "amount": str(abs(t.amount)), "nature": "income" if t.amount >= 0 else "expense",
                "name": t.name, "notes": t.notes or None, "external_id": t.external_id}})
            if status == 201:
                created += 1
            else:
                existing += 1
        return created, existing

    def purchase_counts(self, account: str) -> Counter:
        """How many trades the account has for each (ticker, date, quantity)."""
        found, page = Counter(), 1
        while True:
            _, res = self.call("GET", f"/api/v1/trades?account_id={account}&per_page=100&page={page}")
            found.update(((t.get("security") or {}).get("ticker"), t["date"], Decimal(str(t["qty"])))
                         for t in res["trades"])
            if page >= res["pagination"]["total_pages"]:
                return found
            page += 1

    def post_purchases(self, account: str, purchases: list[Purchase]) -> tuple[int, int]:
        """Buy each purchase Sure does not have yet; trades have no external id, so the n-th identical purchase needs n trades."""
        have, seen, created = self.purchase_counts(account), Counter(), 0
        for p in purchases:
            key = (p.ticker, p.date.isoformat(), p.quantity)
            seen[key] += 1
            if seen[key] > have[key]:
                self.call("POST", "/api/v1/trades", {"trade": {
                    "account_id": account, "date": key[1], "type": "buy", "qty": str(p.quantity),
                    "price": str(p.price), "manual_ticker": p.ticker, "currency": CURRENCY}})
                created += 1
        return created, len(purchases) - created

    def file_statement(self, account: str, statement: Statement) -> dict:
        """File the PDF with Sure, then correct what Sure read from it wrong or left blank with the checked values."""
        boundary = uuid.uuid4().hex
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="account_id"\r\n\r\n{account}\r\n'.encode(),
            (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{statement.name}"\r\n'
             "Content-Type: application/pdf\r\n\r\n").encode() + statement.file + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        _, res = self.call("POST", "/api/v1/account_statements", raw=b"".join(parts),
                           ctype=f"multipart/form-data; boundary={boundary}")
        data = res.get("data") or {}
        if not data.get("id"):
            raise RuntimeError("Sure did not return a filed statement ID")
        if (data.get("account") or {}).get("id") != account:
            raise Refused("The filed PDF belongs to a different or unassigned Sure account")
        read = {f: data.get(api) for f, api in STATEMENT_FIELDS.items()}
        ours = {"start": statement.start.isoformat(), "end": statement.end.isoformat(), "closing": str(statement.closing)}
        if statement.opening is not None:
            ours["opening"] = str(statement.opening)
        fixes = {f: v for f, v in ours.items() if not same(f, read[f], v)}
        if fixes:
            self.call("PATCH", f"/api/v1/account_statements/{data['id']}", {
                "expected_account_id": account,
                "statement": {**{STATEMENT_FIELDS[f]: v for f, v in fixes.items()}, "currency": CURRENCY}})
        return {"already_there": bool((res.get("meta") or {}).get("duplicate")), "read_from": data.get("read_from") or [],
                "read": {f: v for f, v in read.items() if v is not None},
                "corrected": {f: (read[f], v) for f, v in fixes.items()}}

    def upsert_valuation(self, account: str, valuation: Valuation) -> None:
        self.call("POST", "/api/v1/valuations", {"upsert": True, "valuation": {
            "account_id": account, "date": valuation.date.isoformat(), "amount": str(valuation.amount),
            "notes": valuation.notes}})
