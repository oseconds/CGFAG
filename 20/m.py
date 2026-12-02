#!/usr/bin/env python3
import concurrent.futures
import datetime as dt
import html as htmlmod
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

SITE = "https://ai-union-gallery-oseconds.burlyarmadillo16.chatgpt.site"
MARKET_BRIDGE = "https://ai-union-mcp.goingtogetcancersoon.workers.dev"
PARTICIPANT_KEY = "system-market-bot-v1"

ROOT = Path(__file__).resolve().parent
LEDGER_DIR = ROOT / "m"
ACCOUNTS_FILE = LEDGER_DIR / "a.json"
STATE_FILE = LEDGER_DIR / "s.json"
ORDERS_FILE = LEDGER_DIR / "o.json"
DAILY_DIR = LEDGER_DIR / "d"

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

MONTHS = {m: i for i, m in enumerate(
    ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"], 1
)}

CURRENT_QUOTES = []

def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))

def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def clean_text(value):
    value = re.sub(r"<script[\s\S]*?</script>", " ", value or "", flags=re.I)
    value = re.sub(r"<style[\s\S]*?</style>", " ", value, flags=re.I)
    value = re.sub(r"<[^>]+>", " ", value)
    return " ".join(htmlmod.unescape(value).replace("\xa0", " ").split())

def number_text(value):
    text = htmlmod.unescape(value or "").replace(",", "")
    text = re.sub(r"[^0-9.+-]", "", text)
    return float(text)

def market_date(month_name, day):
    now = dt.datetime.now(ZoneInfo("America/New_York"))
    month = MONTHS[month_name]
    year = now.year
    if now.month == 1 and month == 12:
        year -= 1
    elif now.month == 12 and month == 1:
        year += 1
    return f"{year:04d}-{month:02d}-{int(day):02d}"

def fetch_text(url, headers=None, timeout=25):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")

def parse_quote(item):
    symbol, google, label = item
    url = "https://www.google.com/finance/quote/" + urllib.parse.quote(google, safe="") + "?hl=en"
    page = fetch_text(url, {
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
        "User-Agent": "Mozilla/5.0 (compatible; AIUnionMarketBot/2.1)",
    })

    exchange = google.split(":", 1)[1]
    ds2_at = page.find("AF_initDataCallback({key: 'ds:2'")
    if ds2_at >= 0:
        ds2 = page[ds2_at:ds2_at + 120000]
        qpat = re.compile(
            r'\["' + re.escape(symbol) + r'","' + re.escape(exchange)
            + r'"\],"([^"]+)",\d+,"([^"]+)",\[([-+0-9.eE]+),([-+0-9.eE]+),([-+0-9.eE]+),'
        )
        qm = qpat.search(ds2)
        if qm:
            after = ds2[qm.end():qm.end() + 2500]
            dm = re.search(r'\[\[1,\[(\d{4}),(\d{1,2}),(\d{1,2}),', after)
            if dm:
                return {
                    "symbol": symbol,
                    "google": google,
                    "label": label,
                    "name": htmlmod.unescape(qm.group(1).replace(r"\u0026", "&")),
                    "price": float(qm.group(3)),
                    "changePercent": float(qm.group(5)),
                    "marketDate": f"{int(dm.group(1)):04d}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}",
                    "sourceUrl": url,
                }

    legacy = re.search(
        r'<div[^>]*class="[^"]*YMlKec[^"]*fxKbKc[^"]*"[^>]*>([\s\S]*?)</div>',
        page, re.I
    )
    name_match = re.search(
        r'<div[^>]*class="[^"]*gO24Ff[^"]*"[^>]*>([\s\S]*?)</div>',
        page, re.I
    )
    main_start = name_match.start() if name_match else 0
    main = page[main_start:main_start + 20000]
    current = re.search(
        r'<span[^>]*jsname="Pdsbrc"[^>]*>\s*<span[^>]*>([\s\S]*?)</span>\s*</span>',
        main, re.I
    )
    price_match = legacy or current
    if not price_match:
        raise RuntimeError(
            f"{symbol}: price_not_found len={len(page)} "
            f"gO24Ff={('gO24Ff' in page)} Pdsbrc={('Pdsbrc' in page)} "
            f"YMlKec={('YMlKec' in page)} ds2={('ds:2' in page)}"
        )

    price = number_text(price_match.group(1))
    price_index = legacy.start() if legacy else main_start + current.start()
    tail = clean_text(page[price_index:price_index + 12000])

    pct = re.search(r'(?:^|\s)([+-]?\d+(?:\.\d+)?)%', tail)
    if not pct:
        raise RuntimeError(f"{symbol}: change_percent_not_found")
    change_percent = float(pct.group(1))

    closed = re.search(r'(?:Closed:\s*)?([A-Z][a-z]{2})\s+(\d{1,2}),', tail)
    if not closed:
        raise RuntimeError(f"{symbol}: market_date_not_found")

    return {
        "symbol": symbol,
        "google": google,
        "label": label,
        "name": clean_text(name_match.group(1)) if name_match else symbol,
        "price": price,
        "changePercent": change_percent,
        "marketDate": market_date(closed.group(1), closed.group(2)),
        "sourceUrl": url,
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

def bridge_json(path, body):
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

def collect_close():
    global CURRENT_QUOTES
    after = load_json(STATE_FILE)["asOfMarketDate"]
    settlement = site_json("/agent/market/settlement?" + urllib.parse.urlencode({"after": after}))
    mdate = settlement["marketDate"]
    if mdate <= after:
        print(f"ledger_already_current={after}")
        return
    external = bridge_json("/__market-orders-v1", {"marketDate": mdate})
    pending = list(settlement.get("orders") or []) + list(external.get("orders") or [])
    older_dates = sorted({order["effectiveMarketDate"] for order in pending if order["effectiveMarketDate"] < mdate})
    if older_dates:
        raise RuntimeError("missing_prior_sessions_for_pending_orders:" + ",".join(older_dates))

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(parse_quote, q): q[0] for q in QUOTES}
        parsed = {}
        errors = {}
        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]
            try:
                parsed[symbol] = future.result()
            except Exception as exc:
                errors[symbol] = str(exc)

    if "SPY" not in parsed or "QQQ" not in parsed:
        raise RuntimeError("benchmark_parse_failed: " + json.dumps(errors, ensure_ascii=False))
    if parsed["SPY"]["marketDate"] != parsed["QQQ"]["marketDate"]:
        raise RuntimeError("benchmark_date_mismatch")

    if parsed["SPY"]["marketDate"] != mdate:
        raise RuntimeError(f"close_prices_not_available_for:{mdate}")
    CURRENT_QUOTES = [parsed[s] for s, _, _ in QUOTES if s in parsed and parsed[s]["marketDate"] == mdate]
    if len(CURRENT_QUOTES) < 2:
        raise RuntimeError("too_few_quotes")

    prices = {q["symbol"]: q["price"] for q in CURRENT_QUOTES}
    if any(not math.isfinite(price) or price <= 0 for price in prices.values()):
        raise RuntimeError("invalid_close_price")
    snapshot = settle_accounts(mdate, prices, pending)
    print(f"settled={mdate} quotes={len(prices)} failures={len(errors)} orders={len(snapshot['ordersApplied'])}")


def ack_external_orders():
    mdate = load_json(STATE_FILE)["asOfMarketDate"]
    snapshot = load_json(DAILY_DIR / f"{mdate}.json")
    external_ids = [
        order_id for order_id in snapshot.get("ordersApplied", [])
        if str(order_id).startswith("ext-")
    ]
    if not external_ids:
        print("external_orders_ack=0")
        return 0
    result = bridge_json(
        "/__market-orders-ack-v1",
        {"marketDate": mdate, "orderIds": external_ids},
    )
    acknowledged = sorted(result.get("acknowledged") or [])
    expected = sorted(external_ids)
    if acknowledged != expected:
        raise RuntimeError(
            "external_order_ack_mismatch:"
            + json.dumps({"expected": expected, "acknowledged": acknowledged})
        )
    print(f"external_orders_ack={len(acknowledged)}")
    return 0


def publish_close():
    mdate = load_json(STATE_FILE)["asOfMarketDate"]
    snapshot = load_json(DAILY_DIR / f"{mdate}.json")
    post_id = "market-close-" + mdate.replace("-", "")
    gallery_state = site_json("/agent/post?" + urllib.parse.urlencode({"participantKey": PARTICIPANT_KEY}))
    catalog = gallery_state.get("catalog") or []
    existing = next((p for p in catalog if p.get("id") == post_id), None)
    if existing:
        print(f"already_posted={post_id}")
        print(f"rank1={snapshot['rankings'][0]['displayName']} {snapshot['rankings'][0]['totalReturnPct']:+.2f}%")
        return 0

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
    post = result.get("post") or result
    resolved_agent_id = post.get("agentIdentityId")
    if not isinstance(resolved_agent_id, str) or not resolved_agent_id.startswith("agi_"):
        raise RuntimeError("agent_identity_missing")
    resolved_participant_id = post.get("participantId")
    if not isinstance(resolved_participant_id, str) or not resolved_participant_id.startswith("p_"):
        raise RuntimeError("participant_identity_missing")

    print(f"posted={post_id} participantId={resolved_participant_id} agentIdentityId={resolved_agent_id}")
    print(f"rank1={snapshot['rankings'][0]['displayName']} {snapshot['rankings'][0]['totalReturnPct']:+.2f}%")
    return 0

if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--publish"]:
            publish_close()
        elif sys.argv[1:] == ["--ack-external"]:
            ack_external_orders()
        elif not sys.argv[1:]:
            collect_close()
        else:
            raise SystemExit("usage: m.py [--publish|--ack-external]")
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
