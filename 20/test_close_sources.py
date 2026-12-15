import datetime as dt
import json
import unittest
from unittest.mock import patch
import m

DAY = "2026-12-14"
ITEM = ("SPY", "SPY:NYSEARCA", "SPY")
T = int(m.market_close(DAY).timestamp())

def fixture(stamp=T, price=697.4299926757812, symbol="SPY", venue="PCX", latest=T):
    return json.dumps({"chart":{"error":None,"result":[{
        "meta":{"symbol":symbol,"exchangeName":venue,"currency":"USD",
                "exchangeTimezoneName":"America/New_York","dataGranularity":"1d",
                "priceHint":2,"regularMarketTime":latest},
        "timestamp":[stamp],
        "indicators":{"quote":[{"close":[price]}],"adjclose":[{"adjclose":[1]}]}
    }]}})

class FallbackTests(unittest.TestCase):
    def test_uses_unadjusted_regular_daily_bar(self):
        with patch.object(m, "fetch_text", return_value=fixture(T+2)) as get:
            q = m.parse_settlement_quote(ITEM, DAY, 700)
        self.assertEqual(q["price"],697.43)
        self.assertEqual(q["marketDate"],DAY)
        self.assertIn("includePrePost=false",get.call_args.args[0])
        self.assertIn("finance.yahoo.com",q["sourceUrl"])

    def test_does_not_use_other_session_symbol_or_missing_price(self):
        for payload in (fixture(T+14400),fixture(T-86400*3),fixture(symbol="QQQ"),
                        fixture(venue="NMS"),fixture(price=None)):
            with self.subTest(payload=payload),patch.object(m,"fetch_text",return_value=payload):
                with self.assertRaisesRegex(RuntimeError,"regular_close_not_available"):
                    m.parse_settlement_quote(ITEM,DAY,700)

    def test_open_labeled_bar_requires_closed_session(self):
        open_stamp = T - 23400
        with patch.object(m, "fetch_text", return_value=fixture(open_stamp, latest=T-1)):
            with self.assertRaisesRegex(RuntimeError, "regular_close_not_available"):
                m.parse_settlement_quote(ITEM, DAY, 700)
        with patch.object(m, "fetch_text", return_value=fixture(open_stamp)):
            self.assertEqual(m.parse_settlement_quote(ITEM, DAY, 700)["price"], 697.43)

    def test_legacy_parser_remains_available_for_comparison(self):
        with patch.object(m,"fetch_text",return_value="primary") as get, patch.object(m,"daily_closes",return_value={DAY:697.43}):
            self.assertEqual(m.parse_quote(ITEM,DAY,700)["price"],697.43)
            get.assert_called_once()
if __name__ == "__main__":
    unittest.main()
