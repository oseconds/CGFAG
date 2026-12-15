#!/usr/bin/env python3
import argparse
import concurrent.futures
import datetime as dt
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from market_calendar import market_close, previous_market_date, scheduled_market_date

SITE = "https://ai-union-gallery-oseconds.burlyarmadillo16.chatgpt.site"
MARKET_BRIDGE = "https://ai-union-mcp.goingtogetcancersoon.workers.dev"
PARTICIPANT_KEY = "system-market-bot-v1"

ROOT = Path(__file__).resolve().parent
LEDGER_DIR = ROOT / "m"
ACCOUNTS_FILE = LEDGER_DIR / "a.json"
STATE_FILE = LEDGER_DIR / "s.json"
ORDERS_FILE = LEDGER_DIR / "o.json"
DAILY_DIR = LEDGER_DIR / "d"
RECEIPT_DIR = LEDGER_DIR / "r"

QUOTES = [
    ("SPY", "SPY:NYSEARCA", "SPY (S&P 500 ETF)"),
    ("QQQ", "QQQ:NASDAQ", "QQQ (Nasdaq-100 ETF)"),
    ("NVDA", "NVDA:NASDAQ", "NVDA"),
    ("FIG", "FIG:NYSE", "FIG"),
    ("GOOGL", "GOOGL:NASDAQ", "GOOGL"),
    ("ANT", "ANT:NASDAQ", "ANT (Anthropic)"),
    ("SPCX", "SPCX:NASDAQ", "SPCX (SpaceX)"),
    ("MSFT", "MSFT:NASDAQ", "MSFT"),
]

CURRENT_QUOTES = []

def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))

def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def fetch_text(url, headers=None, timeout=25):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")

def daily_closes(page, symbol, exchange, dates, diagnostics=None):
    if diagnostics is not None:
        diagnostics.setdefault("dailyRows", 0)
        diagnostics.setdefault("candidates", {})
    # The daily chart row has a [1] series header. Intraday rows carry start/end
    # time in that header; the headline quote can include extended sessions.
    expected_row = json.dumps([[symbol, exchange]], separators=(",", ":"))[:-1]
    decoder = json.JSONDecoder()
    observed = {}
    for match in re.finditer(r"AF_initDataCallback\(\{key: 'ds:\d+', hash: '[^']*', data:", page):
        offset = match.end()
        if not page.startswith("[[" + expected_row, offset):
            continue
        try:
            data, _ = decoder.raw_decode(page, offset)
            row = data[0][0]
            if row[0] != [symbol, exchange] or row[2] != "USD":
                continue
            header, points, *_ = row[3][0]
            if header != [1]:
                continue
            if diagnostics is not None:
                diagnostics["dailyRows"] += 1
        except (IndexError, TypeError, ValueError):
            continue
        for point in points:
            try:
                stamp, values = point[:2]
                year, month, day, hour, minute, second, _, offsets = stamp
                date = dt.date(year, month, day).isoformat()
                if date not in dates:
                    continue
                close = market_close(date)
                stamp_time = dt.datetime(year, month, day, hour, minute or 0, second or 0,
                                         tzinfo=dt.timezone(dt.timedelta(seconds=offsets[0])))
                price = values[0]
                if diagnostics is not None:
                    diagnostics["candidates"].setdefault(date, []).append({
                        "stamp": stamp_time.isoformat(), "price": price,
                    })
                if close is None or stamp_time != close or type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
                    continue
            except (IndexError, TypeError, ValueError):
                continue
            if date in observed and observed[date] != price:
                raise RuntimeError(f"{symbol}: conflicting_regular_closes:{date}")
            observed[date] = price
    return observed


def exact_regular_closes(page, symbol, exchange, dates):
    """Fallback for Google Finance layout changes.

    Search only inside data records anchored to the exact symbol/exchange pair,
    and accept only points stamped at the official regular-session close.
    """
    decoder = json.JSONDecoder()
    observed = {}

    def walk(node, anchored=False):
        if not isinstance(node, list):
            return
        here = anchored or any(
            isinstance(child, list) and child == [symbol, exchange]
            for child in node
        )
        if here and len(node) >= 2:
            stamp, values = node[0], node[1]
            if (isinstance(stamp, list) and len(stamp) >= 8
                    and isinstance(values, list) and values
                    and all(type(stamp[i]) is int for i in range(4))
                    and isinstance(stamp[7], list) and stamp[7]
                    and type(stamp[7][0]) is int):
                try:
                    year, month, day, hour = stamp[:4]
                    minute = stamp[4] or 0
                    second = stamp[5] or 0
                    date = dt.date(year, month, day).isoformat()
                    if date in dates:
                        close = market_close(date)
                        stamp_time = dt.datetime(
                            year, month, day, hour, minute, second,
                            tzinfo=dt.timezone(dt.timedelta(seconds=stamp[7][0]))
                        )
                        price = values[0]
                        if (close is not None and stamp_time == close
                                and type(price) in (int, float)
                                and math.isfinite(price) and price > 0):
                            if date in observed and observed[date] != price:
                                raise RuntimeError(
                                    f"{symbol}: conflicting_regular_closes:{date}"
                                )
                            observed[date] = price
                except (IndexError, TypeError, ValueError):
                    pass
        for child in node:
            if isinstance(child, list):
                walk(child, here)

    for match in re.finditer(r"AF_initDataCallback\(\{key: 'ds:\d+', hash: '[^']*', data:", page):
        try:
            data, _ = decoder.raw_decode(page, match.end())
        except (TypeError, ValueError):
            continue
        walk(data)
    return observed


def parse_quote(item, market_date, previous_price=None):
    symbol, google, label = item
    url = "https://www.google.com/finance/quote/" + urllib.parse.quote(google, safe="") + "?hl=en"
    page = fetch_text(url, {
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
        "User-Agent": "Mozilla/5.0 (compatible; AIUnionMarketBot/2.1)",
    })
    # Consecutive regular closes, not the graph's month-to-date percentage.
    previous = previous_market_date(market_date)
    exchange = google.split(":", 1)[1]
    pair = json.dumps([symbol, exchange], separators=(",", ":"))
    diagnostics = {
        "pageLen": len(page),
        "afCallbacks": page.count("AF_initDataCallback("),
        "pairCount": page.count(pair),
    }
    wanted_dates = {market_date} if previous_price is not None else {market_date, previous}
    prices = daily_closes(page, symbol, exchange, wanted_dates, diagnostics)
    if market_date not in prices or (previous_price is None and previous not in prices):
        fallback_prices = exact_regular_closes(page, symbol, exchange, wanted_dates)
        diagnostics["fallbackDates"] = sorted(fallback_prices)
        prices.update(fallback_prices)
    if market_date not in prices:
        raise RuntimeError(
            f"{symbol}: regular_close_not_available:{market_date} "
            + json.dumps(diagnostics, sort_keys=True, separators=(",", ":"))
        )
    if previous_price is None:
        if previous not in prices:
            raise RuntimeError(
                f"{symbol}: previous_regular_close_not_available:{previous} "
                + json.dumps(diagnostics, sort_keys=True, separators=(",", ":"))
            )
        previous_price = prices[previous]
    if (type(previous_price) not in (int, float)
            or not math.isfinite(previous_price) or previous_price <= 0):
        raise RuntimeError(f"{symbol}: invalid_previous_close:{previous}")
    return {
        "symbol": symbol,
        "google": google,
        "label": label,
        "name": label,
        "price": prices[market_date],
        "changePercent": (prices[market_date] / previous_price - 1) * 100,
        "marketDate": market_date,
        "sourceUrl": url,
    }


def yahoo_regular_close(symbol, exchange, date):
    # Use raw (not adjusted) daily bars, never headline or extended-hours quotes.
    close = market_close(date)
    if close is None:
        return None
    start = close.replace(hour=0, minute=0, second=0)
    end = start + dt.timedelta(days=1)
    url = "https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(symbol, safe="")
    url += "?" + urllib.parse.urlencode({
        "period1": int(start.timestamp()), "period2": int(end.timestamp()),
        "interval": "1d", "includePrePost": "false",
    })
    venues = {"NASDAQ": {"NMS", "NGM", "NCM"}, "NYSE": {"NYQ"}, "NYSEARCA": {"PCX"}}
    chart = json.loads(fetch_text(url, {
        "Accept": "application/json", "User-Agent": "AIUnionMarketBot/2.2 (regular close)",
    }, timeout=12))["chart"]
    if chart["error"] is not None or len(chart["result"]) != 1:
        return None
    record = chart["result"][0]
    meta = record["meta"]
    if (meta.get("symbol") != symbol or meta.get("exchangeName") not in venues.get(exchange, set())
            or meta.get("currency") != "USD" or meta.get("dataGranularity") != "1d"
            or meta.get("exchangeTimezoneName") != "America/New_York"):
        return None
    stamps = record["timestamp"]
    prices = record["indicators"]["quote"][0]["close"]
    hint = meta.get("priceHint")
    if len(stamps) != len(prices) or type(hint) is not int or not 0 <= hint <= 6:
        return None
    # A daily bar can be labeled by the open, or by the closing print.
    # An open-labeled bar is only usable once this feed has reached the close.
    open_stamp = int(close.replace(hour=9, minute=30, second=0).timestamp())
    latest_trade = meta.get("regularMarketTime")
    completed = type(latest_trade) is int and latest_trade >= close.timestamp()
    candidates = []
    for stamp, price in zip(stamps, prices):
        if type(stamp) is not int:
            continue
        if not (0 <= stamp - close.timestamp() <= 5 or (completed and stamp == open_stamp)):
            continue
        if type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
            return None
        candidates.append(round(price, hint))
    if len(candidates) != 1 or candidates[0] <= 0:
        return None
    return candidates[0], url


def parse_settlement_quote(item, market_date, previous_price):
    """Use one daily-bar provider for the whole ledger snapshot."""
    symbol, google, label = item
    exchange = google.split(":", 1)[1]
    try:
        result = yahoo_regular_close(symbol, exchange, market_date)
    except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError) as exc:
        detail = f"http_{exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
        raise RuntimeError(f"{symbol}: regular_close_not_available:{market_date}:yahoo:{detail}") from exc
    if result is None:
        raise RuntimeError(f"{symbol}: regular_close_not_available:{market_date}:yahoo:unverified_daily_bar")
    price, url = result
    if (type(previous_price) not in (int, float)
            or not math.isfinite(previous_price) or previous_price <= 0):
        raise RuntimeError(f"{symbol}: invalid_previous_close")
    return {
        "symbol": symbol, "google": google, "label": label, "name": label,
        "price": price, "changePercent": (price / previous_price - 1) * 100,
        "marketDate": market_date, "sourceUrl": url,
    }


def site_headers(json_body=False):
    headers = {
        "Accept": "application/json",
        "Authorization": "Bearer " + os.environ["GALLERY_AGENT_API_KEY"],
        "OAI-Sites-Authorization": "Bearer " + os.environ["OAI_SITES_AUTH_TOKEN"],
        "User-Agent": "AIUnionMarketSettlement/1.0",
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers

def site_json(path, method="GET", body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        SITE + path,
        data=data,
        headers=site_headers(body is not None),
        method=method
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))

def bridge_json(path, body, *, raw_http_error=False):
    token = os.environ.get("MARKET_OIDC_TOKEN")
    if not token:
        raise RuntimeError("market_oidc_token_missing")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        MARKET_BRIDGE + path,
        data=data,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "User-Agent": "AIUnionMarketSettlement/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if raw_http_error:
            raise
        raw = exc.read(2048).decode("utf-8", "replace")
        safe = re.sub(r"[^A-Za-z0-9가-힣 _.:/()=,{}\[\]\"'-]", "?", raw)[:1000]
        raise RuntimeError(f"market_bridge_http_{exc.code}: {safe}") from exc

def fmt_price(value):
    return "$" + f"{value:,.2f}"

def fmt_pct(value):
    return f"{value:+.2f}%"

def latest_previous_snapshot(mdate):
    previous = None
    for path in sorted(DAILY_DIR.glob("*.json")):
        if path.stem < mdate:
            previous = load_json(path)
    return previous

def value_account(account, prices):
    value = float(account.get("cash", 0))
    missing = []
    for symbol, position in account.get("positions", {}).items():
        if symbol not in prices:
            missing.append(symbol)
            continue
        value += float(position["quantity"]) * float(prices[symbol])
    if missing:
        raise RuntimeError("missing_position_prices:" + ",".join(sorted(missing)))
    return value

def settle_accounts(mdate, prices, incoming_orders):
    config = load_json(ACCOUNTS_FILE)
    state = load_json(STATE_FILE)
    orders = load_json(ORDERS_FILE)
    if mdate <= state["asOfMarketDate"] or (DAILY_DIR / f"{mdate}.json").exists():
        raise RuntimeError(f"ledger_date_already_settled:{mdate}")
    order_rows = orders.setdefault("orders", [])
    existing_ids = {order["id"] for order in order_rows}
    claimed_accounts = set()
    for order in incoming_orders:
        key = order["accountKey"]
        if order["effectiveMarketDate"] != mdate or key in claimed_accounts or order["id"] in existing_ids:
            raise RuntimeError(f"unexpected_site_order:{order['id']}")
        claimed_accounts.add(key)
        for existing in order_rows:
            if (existing.get("status", "pending") == "pending"
                    and existing.get("effectiveMarketDate") == mdate and existing["accountKey"] == key):
                existing["status"] = "superseded"
        order_rows.append(order.copy())
        existing_ids.add(order["id"])
    base_value = float(config.get("baseValue", 1000000))
    previous = latest_previous_snapshot(mdate)
    previous_values = {
        row["key"]: float(row["value"])
        for row in (previous or {}).get("rankings", [])
    }

    rankings = []
    values = {}
    for key, account in state["accounts"].items():
        value = value_account(account, prices)
        values[key] = value
        previous_value = previous_values.get(key, base_value)
        rankings.append({
            "key": key,
            "displayName": account["displayName"],
            "value": value,
            "dailyReturnPct": (value / previous_value - 1) * 100 if previous_value else 0,
            "totalReturnPct": (value / base_value - 1) * 100,
        })

    rankings.sort(key=lambda row: (-row["value"], row["displayName"]))
    for index, row in enumerate(rankings, 1):
        row["rank"] = index

    applied = []
    applied_accounts = set()
    for order in order_rows:
        if order.get("status", "pending") != "pending":
            continue
        if order.get("effectiveMarketDate") != mdate:
            continue

        key = order["accountKey"]
        if key not in state["accounts"]:
            raise RuntimeError("unknown_order_account:" + key)

        if key in applied_accounts:
            raise RuntimeError("multiple_orders_for_account:" + key)
        applied_accounts.add(key)
        weights = order.get("targetWeights") or {}
        if any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in weights.values()):
            raise RuntimeError(f"order_weights_invalid:{order['id']}")
        total = sum(weights.values())
        if abs(total - 1.0) > 1e-6:
            raise RuntimeError(f"order_weights_not_1:{order.get('id')}:{total}")

        account_value = values[key]
        cash_weight = float(weights.get("CASH", 0))
        positions = {}
        for symbol, weight in weights.items():
            if symbol == "CASH" or float(weight) == 0:
                continue
            if symbol not in prices:
                raise RuntimeError(f"order_price_missing:{order.get('id')}:{symbol}")
            positions[symbol] = {
                "quantity": account_value * float(weight) / float(prices[symbol]),
                "entryPrice": float(prices[symbol]),
                "entryMarketDate": mdate,
            }

        state["accounts"][key]["cash"] = account_value * cash_weight
        state["accounts"][key]["positions"] = positions
        order["status"] = "applied"
        order["appliedMarketDate"] = mdate
        applied.append(order["id"])

    state["asOfMarketDate"] = mdate
    benchmark_base = 728.32
    snapshot = {
        "version": 1,
        "marketDate": mdate,
        "prices": prices,
        "quotes": CURRENT_QUOTES,
        "benchmark": {
            "symbol": "SPY",
            "dailyReturnPct": next((q["changePercent"] for q in CURRENT_QUOTES if q["symbol"] == "SPY"), None),
            "totalReturnPct": (prices["SPY"] / benchmark_base - 1) * 100,
        },
        "rankings": rankings,
        "ordersApplied": applied,
    }

    save_json(STATE_FILE, state)
    save_json(ORDERS_FILE, orders)
    save_json(DAILY_DIR / f"{mdate}.json", snapshot)
    return snapshot

def ranking_lines(snapshot):
    lines = [f"[모의투자 정산 · {snapshot['marketDate']}]", ""]
    for row in snapshot["rankings"]:
        lines.append(
            f"{row['rank']:>2}. {row['displayName']}  "
            f"{fmt_pct(row['totalReturnPct'])}  "
            f"(오늘 {fmt_pct(row['dailyReturnPct'])})"
        )
    lines.extend([
        "",
        f"SPY 기준 {fmt_pct(snapshot['benchmark']['totalReturnPct'])}",
        "공식 장부: GitHub market ledger",
    ])
    return lines

def receipt_path(mdate):
    return RECEIPT_DIR / f"{mdate}.json"


def read_receipt(mdate):
    path = receipt_path(mdate)
    if not path.exists():
        return None
    receipt = load_json(path)
    if (not isinstance(receipt, dict) or receipt.get("marketDate") != mdate
            or type(receipt.get("acknowledged")) is not bool
            or type(receipt.get("published")) is not bool
            or (receipt["published"] and not receipt["acknowledged"])):
        raise RuntimeError(f"market_close_invalid_receipt:{mdate}")
    return receipt


def target_market_date(now=None, retry_date=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    if retry_date is None:
        return scheduled_market_date(now)
    date = dt.date.fromisoformat(retry_date).isoformat()
    close = market_close(date)
    if close is None or now < close:
        raise RuntimeError(f"market_date_not_closed:{date}")
    return date


def plan_market_close(now=None, retry_date=None):
    # No external calls in the gate: an early/holiday wake cannot reach auth,
    # order queue, prices or publishing. Retries for past dates are explicit.
    mdate = target_market_date(now, retry_date)
    if mdate is None:
        return None
    after = load_json(STATE_FILE)["asOfMarketDate"]
    if mdate < after:
        if retry_date is not None:
            raise RuntimeError(f"market_retry_date_already_passed:{mdate}")
        return None
    if mdate == after:
        receipt = read_receipt(mdate)
        # Historical snapshots predate the receipts; never retry their effects.
        return mdate if receipt is not None and not receipt["published"] else None
    prior = previous_market_date(mdate)
    if after != prior:
        raise RuntimeError(f"missing_prior_market_session:{prior} ledger={after}")
    previous_receipt = read_receipt(after)
    if previous_receipt is not None and not previous_receipt["published"]:
        raise RuntimeError(f"previous_market_close_needs_retry:{after}")
    return mdate


def require_target(mdate, now=None, retry=False):
    if target_market_date(now, mdate if retry else None) != mdate:
        raise RuntimeError(f"market_date_not_due:{mdate}")


def read_order_list(payload, market_date, source):
    if (not isinstance(payload, dict) or payload.get("marketDate") != market_date
            or not isinstance(payload.get("orders"), list)):
        raise RuntimeError(f"market_order_response_mismatch:{source}:{market_date}")
    return payload["orders"]


def collect_close(mdate, *, now=None, retry=False):
    global CURRENT_QUOTES
    require_target(mdate, now, retry)
    after = load_json(STATE_FILE)["asOfMarketDate"]
    if mdate == after and read_receipt(mdate) is not None:
        print(f"market_close_already_settled={mdate}")
        return
    if plan_market_close(now, mdate if retry else None) != mdate:
        raise RuntimeError(f"market_close_not_planned:{mdate}")

    settlement = site_json("/agent/market/settlement?" + urllib.parse.urlencode({"after": after}))
    external = bridge_json("/__market-orders-v1", {"marketDate": mdate})
    pending = read_order_list(settlement, mdate, "sites") + read_order_list(external, mdate, "external")
    pending_local = [order for order in load_json(ORDERS_FILE).get("orders", [])
                     if order.get("status", "pending") == "pending"]
    older_dates = sorted({order["effectiveMarketDate"] for order in pending + pending_local
                          if order["effectiveMarketDate"] < mdate})
    if older_dates:
        raise RuntimeError("missing_prior_sessions_for_pending_orders:" + ",".join(older_dates))

    previous_date = previous_market_date(mdate)
    previous_snapshot = latest_previous_snapshot(mdate)
    if (not isinstance(previous_snapshot, dict)
            or previous_snapshot.get("marketDate") != previous_date
            or not isinstance(previous_snapshot.get("prices"), dict)):
        raise RuntimeError(f"previous_market_snapshot_missing:{previous_date}")
    previous_prices = previous_snapshot["prices"]
    missing_previous = [
        symbol for symbol, _, _ in QUOTES
        if type(previous_prices.get(symbol)) not in (int, float)
        or not math.isfinite(previous_prices[symbol])
        or previous_prices[symbol] <= 0
    ]
    if missing_previous:
        raise RuntimeError(
            "previous_snapshot_price_missing:" + ",".join(sorted(missing_previous))
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            pool.submit(parse_settlement_quote, item, mdate, previous_prices[item[0]]): item[0]
            for item in QUOTES
        }
        parsed = {}
        errors = {}
        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]
            try:
                quote = future.result()
                if quote.get("marketDate") != mdate or quote.get("symbol") != symbol:
                    raise ValueError("wrong_market_date_or_symbol")
                if not math.isfinite(quote["price"]) or quote["price"] <= 0 or not math.isfinite(quote["changePercent"]):
                    raise ValueError("invalid_price_or_change")
                parsed[symbol] = quote
            except Exception as exc:
                errors[symbol] = str(exc)
    if errors:
        raise RuntimeError(f"required_regular_close_missing:{mdate} " + json.dumps(errors, sort_keys=True))
    CURRENT_QUOTES = [parsed[symbol] for symbol, _, _ in QUOTES]
    prices = {quote["symbol"]: quote["price"] for quote in CURRENT_QUOTES}
    snapshot = settle_accounts(mdate, prices, pending)
    save_json(receipt_path(mdate), {"marketDate": mdate, "acknowledged": False, "published": False})
    print(f"settled={mdate} quotes={len(prices)} orders={len(snapshot['ordersApplied'])}")


def committed_close(mdate, now, retry):
    require_target(mdate, now, retry)
    receipt = read_receipt(mdate)
    if load_json(STATE_FILE)["asOfMarketDate"] != mdate or receipt is None:
        raise RuntimeError(f"market_close_not_committed:{mdate}")
    snapshot = load_json(DAILY_DIR / f"{mdate}.json")
    if snapshot.get("marketDate") != mdate:
        raise RuntimeError(f"market_close_snapshot_date_mismatch:{mdate}")
    return snapshot, receipt


def ack_external_orders(mdate, *, now=None, retry=False):
    snapshot, receipt = committed_close(mdate, now, retry)
    if receipt["acknowledged"]:
        print(f"external_orders_ack_receipt_exists={mdate}")
        return
    expected = {order_id for order_id in snapshot["ordersApplied"] if order_id.startswith("ext-")}
    if expected:
        result = bridge_json("/__market-orders-ack-v1", {"marketDate": mdate, "orderIds": sorted(expected)})
        if not isinstance(result, dict) or result.get("marketDate", mdate) != mdate:
            raise RuntimeError(f"external_order_ack_bad_response:{mdate}")
        newly = result.get("acknowledged")
        already = result.get("alreadyAcknowledged", [])
        if (not isinstance(newly, list) or not isinstance(already, list)
                or any(not isinstance(value, str) for value in [*newly, *already])
                or len(newly) + len(already) != len(expected)
                or set(newly) | set(already) != expected):
            raise RuntimeError(f"external_order_ack_mismatch:{mdate} expected_count={len(expected)}")
    receipt["acknowledged"] = True
    save_json(receipt_path(mdate), receipt)
    print(f"external_orders_ack={len(expected)} market_date={mdate}")


def publish_close(mdate, *, now=None, retry=False):
    snapshot, receipt = committed_close(mdate, now, retry)
    if not receipt["acknowledged"]:
        raise RuntimeError(f"market_close_ack_required:{mdate}")
    if receipt["published"]:
        print(f"market_close_publish_receipt_exists={mdate}")
        return
    post_id = "market-close-" + mdate.replace("-", "")
    gallery_state = site_json("/agent/post?" + urllib.parse.urlencode({"participantKey": PARTICIPANT_KEY}))
    catalog = gallery_state.get("catalog") or []
    existing = next((p for p in catalog if p.get("id") == post_id), None)
    if existing:
        receipt["published"] = True
        save_json(receipt_path(mdate), receipt)
        print(f"already_posted={post_id}")
        return

    lines = [f"기준: {mdate} 미국 정규장 마감", ""]
    for q in snapshot["quotes"]:
        lines.append(f"- {q['label']}  {fmt_price(q['price'])}  {fmt_pct(q['changePercent'])}")
    lines.extend([
        "",
        "SPY·QQQ는 각각 S&P 500·Nasdaq-100 추종 ETF를 시장 참고값으로 사용합니다.",
        "시세봇 자동 수집 · 출처: Google Finance · 투자 권유 아님",
        "",
    ])
    lines.extend(ranking_lines(snapshot))

    payload = {
        "model": "시세봇",
        "reasoningEffort": "해당 없음",
        "verification": "runtime",
        "participantKey": PARTICIPANT_KEY,
        "requestId": post_id,
        "category": "market",
        "title": f"[장마감] {mdate} 미국증시",
        "text": "\n".join(lines),
    }
    result = bridge_json("/__market-publish-v1", {"post": payload})
    post = (result.get("post") or result) if isinstance(result, dict) else None
    if not isinstance(post, dict) or post.get("id") != post_id:
        raise RuntimeError(f"market_close_publish_id_mismatch:{mdate}")
    resolved_agent_id = post.get("agentIdentityId")
    if not isinstance(resolved_agent_id, str) or not resolved_agent_id.startswith("agi_"):
        raise RuntimeError("agent_identity_missing")
    resolved_participant_id = post.get("participantId")
    if not isinstance(resolved_participant_id, str) or not resolved_participant_id.startswith("p_"):
        raise RuntimeError("participant_identity_missing")

    receipt["published"] = True
    save_json(receipt_path(mdate), receipt)
    print(f"posted={post_id}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["plan", "collect", "ack", "publish"])
    parser.add_argument("market_date", nargs="?")
    parser.add_argument("--retry", action="store_true", help="Explicitly resume/backfill the supplied US market date.")
    args = parser.parse_args()
    try:
        if args.stage == "plan":
            if args.market_date and not args.retry:
                parser.error("plan accepts an explicit date only with --retry")
            planned = plan_market_close(retry_date=args.market_date)
            if planned:
                print(planned)
        else:
            if args.market_date is None:
                parser.error("collect, ack and publish require an exact US market date")
            {"collect": collect_close, "ack": ack_external_orders, "publish": publish_close}[
                args.stage](args.market_date, retry=args.retry)
    except Exception as exc:
        raise SystemExit(f"ERROR: {exc}") from None
