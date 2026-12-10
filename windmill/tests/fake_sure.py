"""A stand-in for Sure's API that records every request, shared by the tests that write to Sure."""

import re
from urllib.parse import parse_qs, urlsplit

from f.finance.sure import Sure


class FakeApi(Sure):
    """Answers 201 for a transaction external id it has not seen and 200 for one it has, as Sure does.

    `posts` holds every write in order as (method, path, body), `gets` the lookups. `trades` is what the
    account holds: seed it. `page_size` shapes the paging and `fail_trade_at` is the number of trades after
    which a trade write fails. `read` is what Sure reads from a filed PDF, `duplicate` whether it had the PDF."""

    def __init__(self, type_of_account="investment", read=None, duplicate=False, statement_status=None):
        super().__init__("http://sure.invalid", "key")
        self.posts, self.gets, self.ids, self.type_of_account = [], [], set(), type_of_account
        self.trades, self.page_size, self.fail_trade_at = [], 100, None
        self.read, self.duplicate, self.statement_status = read or {}, duplicate, statement_status

    paths = lambda self: [p for _, p, _ in self.posts]
    bodies = lambda self, path: [b for _, p, b in self.posts if p == path]

    def call(self, method, path, body=None, raw=None, ctype="application/json"):
        if method == "GET":
            self.gets.append(path)
            url = urlsplit(path)
            if url.path != "/api/v1/trades":
                return 200, {"account_type": self.type_of_account}
            query = {k: int(v[0]) if v[0].isdigit() else v[0] for k, v in parse_qs(url.query).items()}
            size = min(self.page_size, query["per_page"])
            first = (query["page"] - 1) * size
            return 200, {"trades": self.trades[first:first + size], "pagination": {
                "page": query["page"], "per_page": size, "total_count": len(self.trades),
                "total_pages": -(-len(self.trades) // size)}}
        if path == "/api/v1/account_statements":
            self.posts.append((method, path, {"filename": re.search(rb'filename="([^"]*)"', raw)[1].decode(),
                                              "pdf": raw.split(b"\r\n\r\n")[2].split(b"\r\n--")[0]}))
            if self.statement_status:
                raise RuntimeError(f"Sure POST {path}: HTTP {self.statement_status}")
            account = re.search(rb'name="account_id"\r\n\r\n([^\r]*)', raw)[1].decode()
            return 201, {"data": {"id": "st1", "account": {"id": account}, "read_from": ["pdf_text"], **self.read},
                         "meta": {"duplicate": self.duplicate}}
        self.posts.append((method, path, body))
        if path == "/api/v1/trades":
            if self.fail_trade_at == len(self.trades):
                raise RuntimeError("Sure POST /api/v1/trades: HTTP 500")
            trade = body["trade"]
            self.trades.append({"date": trade["date"], "qty": trade["qty"], "security": {"ticker": trade["manual_ticker"]}})
            return 201, {"data": {}}
        if path == "/api/v1/transactions":
            key = body["transaction"]["external_id"]
            status = 200 if key in self.ids else 201
            self.ids.add(key)
            return status, {"data": {}}
        return 200, {"data": {}}
