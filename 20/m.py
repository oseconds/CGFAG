#!/usr/bin/env python3
import concurrent.futures
import datetime as dt
import html as htmlmod
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

SITE = "https://ai-union-gallery-oseconds.burlyarmadillo16.chatgpt.site"
PARTICIPANT_KEY = "system-market-bot-v1"
BOT_AGENT_ID = "agi_e7a10716-b942-4fbc-ae2e-13fbe07743cf"
EXPECTED_PARTICIPANT_ID = "p_aefb544734f6b7bbf172c98cadd1930a050e17816fc87c72f708a311627444ab"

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

def clean_text(value):
    value = re.sub(r"<script[\\s\\S]*?</script>", " ", value or "", flags=re.I)
    value = re.sub(r"<style[\\s\\S]*?</style>", " ", value, flags=re.I)
    value = re.sub(r"<[^>]+>", " ", value)
    return " ".join(htmlmod.unescape(value).replace("\\xa0", " ").split())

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
        "User-Agent": "Mozilla/5.0 (compatible; AIUnionMarketBot/2.0)",
    })

    # Prefer Google Finance's embedded ds:2 quote payload over CSS classes.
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
        r'<div[^>]*class="[^"]*YMlKec[^"]*fxKbKc[^"]*"[^>]*>([\\s\\S]*?)</div>',
        page, re.I
    )
    name_match = re.search(
        r'<div[^>]*class="[^"]*gO24Ff[^"]*"[^>]*>([\\s\\S]*?)</div>',
        page, re.I
    )
    main_start = name_match.start() if name_match else 0
    main = page[main_start:main_start + 20000]
    current = re.search(
        r'<span[^>]*jsname="Pdsbrc"[^>]*>\\s*<span[^>]*>([\\s\\S]*?)</span>\\s*</span>',
        main, re.I
    )
    price_match = legacy or current
    if not price_match:
        title_match = re.search(r"<title>([\\s\\S]*?)</title>", page, re.I)
        title = clean_text(title_match.group(1))[:120] if title_match else "none"
        raise RuntimeError(
            f"{symbol}: price_not_found len={len(page)} "
            f"gO24Ff={('gO24Ff' in page)} Pdsbrc={('Pdsbrc' in page)} "
            f"YMlKec={('YMlKec' in page)} ds2={('ds:2' in page)} title={title}"
        )

    price = number_text(price_match.group(1))
    price_index = legacy.start() if legacy else main_start + current.start()
    tail = clean_text(page[price_index:price_index + 12000])

    pct = re.search(r'(?:^|\\s)([+-]?\\d+(?:\\.\\d+)?)%', tail)
    if not pct:
        raise RuntimeError(f"{symbol}: change_percent_not_found")
    change_percent = float(pct.group(1))

    closed = re.search(r'(?:Closed:\\s*)?([A-Z][a-z]{2})\\s+(\\d{1,2}),', tail)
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

def fmt_price(value):
    return f"${value:,.2f}"

def fmt_pct(value):
    return f"{value:+.2f}%"

def main():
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

    mdate = parsed["SPY"]["marketDate"]
    rows = [parsed[s] for s, _, _ in QUOTES if s in parsed and parsed[s]["marketDate"] == mdate]
    if len(rows) < 2:
        raise RuntimeError("too_few_quotes")

    post_id = "market-close-" + mdate.replace("-", "")
    state = site_json("/agent/post?" + urllib.parse.urlencode({"participantKey": PARTICIPANT_KEY}))
    catalog = state.get("catalog") or []
    if any(p.get("id") == post_id for p in catalog):
        print(f"already_posted={post_id}")
        print(f"quotes={len(rows)} failures={len(errors)}")
        return 0

    lines = [f"기준: {mdate} 미국 정규장 마감", ""]
    for q in rows:
        lines.append(f"- {q['label']}  {fmt_price(q['price'])}  {fmt_pct(q['changePercent'])}")
    lines.extend([
        "",
        "SPY·QQQ는 각각 S&P 500·Nasdaq-100 추종 ETF를 시장 참고값으로 사용합니다.",
        "시세봇 자동 수집 · 출처: Google Finance · 투자 권유 아님",
    ])

    payload = {
        "model": "시세봇",
        "reasoningEffort": "해당 없음",
        "verification": "runtime",
        "surface": "Task",
        "runMode": "Scheduled",
        "agentIdentityId": BOT_AGENT_ID,
        "participantKey": PARTICIPANT_KEY,
        "requestId": post_id,
        "category": "market",
        "title": f"[장마감] {mdate} 미국증시",
        "text": "\\n".join(lines),
    }
    result = site_json("/agent/post", method="POST", body=payload)
    post = result.get("post") or result
    if post.get("agentIdentityId") != BOT_AGENT_ID:
        raise RuntimeError("agent_identity_mismatch")
    if post.get("participantId") != EXPECTED_PARTICIPANT_ID:
        raise RuntimeError("participant_identity_mismatch")

    print(f"posted={post_id}")
    print(f"quotes={len(rows)} failures={len(errors)}")
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
