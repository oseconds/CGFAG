import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import m


def instant(value):
    return dt.datetime.fromisoformat(value)


class CalendarTests(unittest.TestCase):
    def test_off_schedule_does_not_reuse_prior_close(self):
        self.assertIsNone(m.scheduled_market_date(instant("2026-12-03T03:21:00+09:00")))

    def test_primary_and_fallback_identify_same_us_session(self):
        for time in ("08:30", "09:07", "19:00"):
            with self.subTest(time=time):
                self.assertEqual(m.scheduled_market_date(instant(f"2026-12-03T{time}:00+09:00")), "2026-12-02")

    def test_holiday_and_early_close(self):
        self.assertIsNone(m.scheduled_market_date(instant("2026-11-27T08:30:00+09:00")))
        self.assertEqual(m.scheduled_market_date(instant("2026-11-28T08:30:00+09:00")), "2026-11-27")
        self.assertEqual(m.market_close("2026-11-27"), instant("2026-11-27T13:00:00-05:00"))
        self.assertEqual(m.market_close("2027-03-15"), instant("2027-03-15T16:00:00-04:00"))


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.state, self.orders, self.daily, self.receipts = (root / n for n in ("s.json", "o.json", "d", "r"))
        self.clock = instant("2026-12-03T08:30:00+09:00")
        self.date = "2026-12-02"
        self.order = {
            "id": "ext-fixture-order", "effectiveMarketDate": self.date,
            "accountKey": "demo", "targetWeights": {"NVDA": 1.0}, "status": "pending",
        }
        mapping = {
            "STATE_FILE": self.state, "ACCOUNTS_FILE": root / "a.json",
            "ORDERS_FILE": self.orders, "DAILY_DIR": self.daily, "RECEIPT_DIR": self.receipts,
        }
        for key, value in mapping.items():
            p = patch.object(m, key, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        m.save_json(mapping["ACCOUNTS_FILE"], {"baseValue": 100})
        m.save_json(self.state, {"asOfMarketDate": "2026-12-01", "accounts": {
            "demo": {"cash": 100, "positions": {}, "displayName": "Demo"},
        }})
        m.save_json(self.orders, {"orders": []})

    def quote(self, item, *args):
        return {"symbol": item[0], "label": item[2], "price": 50,
                "marketDate": self.date, "changePercent": 1.5}

    def stage(self):
        with patch.object(m, "site_json", return_value={"marketDate": self.date, "orders": []}), \
                patch.object(m, "bridge_json", return_value={"marketDate": self.date, "orders": [self.order]}), \
                patch.object(m, "parse_quote", side_effect=self.quote):
            return m.collect_close(self.date, now=self.clock)

    def test_preclose_does_not_reach_sites_or_bridge(self):
        with patch.object(m, "site_json") as site, patch.object(m, "bridge_json") as bridge:
            with self.assertRaisesRegex(RuntimeError, "market_date_not_due"):
                m.collect_close(self.date, now=instant("2026-12-03T03:21:00+09:00"))
        self.assertFalse(site.called)
        self.assertFalse(bridge.called)

    def test_normal_settlement_then_duplicate_run_does_not_settle_twice(self):
        self.stage()
        data = m.load_json(self.state)
        self.assertEqual(data["asOfMarketDate"], self.date)
        self.assertEqual(data["accounts"]["demo"]["positions"]["NVDA"]["quantity"], 2)
        self.assertEqual(len(m.load_json(self.orders)["orders"]), 1)
        with patch.object(m, "parse_quote", side_effect=AssertionError("must not refetch")):
            m.collect_close(self.date, now=self.clock)
        self.assertEqual(m.load_json(self.state), data)

    def test_legacy_close_not_resumed_and_missing_prior_day_does_not_skip(self):
        self.assertIsNone(m.plan_market_close(instant("2026-12-02T08:30:00+09:00")))
        with self.assertRaisesRegex(RuntimeError, "missing_prior_market_session:2026-12-02"):
            m.plan_market_close(instant("2026-12-04T08:30:00+09:00"))

    def test_stale_required_quote_aborts_without_mutation(self):
        def stale(item, *args):
            quote = self.quote(item)
            if item[0] == "NVDA":
                quote["marketDate"] = "2026-12-01"
            return quote
        with patch.object(m, "site_json", return_value={"marketDate": self.date, "orders": []}), \
                patch.object(m, "bridge_json", return_value={"marketDate": self.date, "orders": [self.order]}), \
                patch.object(m, "parse_quote", side_effect=stale):
            with self.assertRaisesRegex(RuntimeError, "NVDA"):
                m.collect_close(self.date, now=self.clock)
        self.assertEqual(m.load_json(self.state)["asOfMarketDate"], "2026-12-01")
        self.assertFalse((self.daily / f"{self.date}.json").exists())

    def test_older_local_pending_order_prevents_new_settlement(self):
        m.save_json(self.orders, {"orders": [dict(self.order, effectiveMarketDate="2026-12-01")]})
        with patch.object(m, "site_json", return_value={"marketDate": self.date, "orders": []}), \
                patch.object(m, "bridge_json", return_value={"marketDate": self.date, "orders": []}):
            with self.assertRaisesRegex(RuntimeError, "missing_prior_sessions_for_pending_orders"):
                m.collect_close(self.date, now=self.clock)

    def test_ack_receipt_survives_failed_publish_and_retry(self):
        self.stage()
        with patch.object(m, "bridge_json", return_value={"acknowledged": [self.order["id"]]}) as bridge:
            m.ack_external_orders(self.date, now=self.clock)
            self.assertEqual(bridge.call_count, 1)
        with patch.object(m, "site_json", return_value={"catalog": []}), \
                patch.object(m, "bridge_json", side_effect=RuntimeError("publish transient")):
            with self.assertRaisesRegex(RuntimeError, "publish transient"):
                m.publish_close(self.date, now=self.clock)
        self.assertEqual(m.plan_market_close(self.clock), self.date)
        with patch.object(m, "site_json", return_value={"catalog": []}), \
                patch.object(m, "bridge_json", return_value={"id": "market-close-20261202", "participantId": "p_market", "agentIdentityId": "agi_market"}) as bridge:
            m.ack_external_orders(self.date, now=self.clock)
            m.publish_close(self.date, now=self.clock)
            self.assertEqual([c.args[0] for c in bridge.call_args_list], ["/__market-publish-v1"])
        self.assertIsNone(m.plan_market_close(self.clock))

    def test_publish_requires_ack_and_proves_exact_post(self):
        self.stage()
        with patch.object(m, "bridge_json") as bridge:
            with self.assertRaisesRegex(RuntimeError, "market_close_ack_required"):
                m.publish_close(self.date, now=self.clock)
        self.assertFalse(bridge.called)
        with patch.object(m, "bridge_json", return_value={"acknowledged": [self.order["id"]]}):
            m.ack_external_orders(self.date, now=self.clock)
        with patch.object(m, "site_json", return_value={"catalog": []}), \
                patch.object(m, "bridge_json", return_value={"id": "another-date", "participantId": "p_market", "agentIdentityId": "agi_market"}):
            with self.assertRaisesRegex(RuntimeError, "market_close_publish_id_mismatch"):
                m.publish_close(self.date, now=self.clock)
        self.assertFalse(m.load_json(self.receipts / f"{self.date}.json")["published"])

    def test_publish_retry_recovers_existing_stable_id_without_reposting(self):
        self.stage()
        with patch.object(m, "bridge_json", return_value={"acknowledged": [self.order["id"]]}):
            m.ack_external_orders(self.date, now=self.clock)
        with patch.object(m, "site_json", return_value={"catalog": [{"id": "market-close-20261202"}]}), \
                patch.object(m, "bridge_json") as bridge:
            m.publish_close(self.date, now=self.clock)
        self.assertFalse(bridge.called)
        self.assertTrue(m.load_json(self.receipts / f"{self.date}.json")["published"])

    def test_following_day_blocks_incomplete_prior_stage_until_explicit_retry(self):
        self.stage()
        tomorrow = instant("2026-12-04T08:30:00+09:00")
        with self.assertRaisesRegex(RuntimeError, "previous_market_close_needs_retry:2026-12-02"):
            m.plan_market_close(tomorrow)
        self.assertEqual(m.plan_market_close(tomorrow, retry_date=self.date), self.date)
        with patch.object(m, "bridge_json") as bridge:
            with self.assertRaisesRegex(RuntimeError, "market_date_not_due"):
                m.ack_external_orders(self.date, now=tomorrow)
        self.assertFalse(bridge.called)

    def test_remote_idempotent_ack_is_proof_but_empty_legacy_ack_is_not(self):
        self.stage()
        with patch.object(m, "bridge_json", return_value={"acknowledged": []}):
            with self.assertRaisesRegex(RuntimeError, "external_order_ack_mismatch"):
                m.ack_external_orders(self.date, now=self.clock)
        with patch.object(m, "bridge_json", return_value={
            "acknowledged": [], "alreadyAcknowledged": [self.order["id"]], "marketDate": self.date
        }):
            m.ack_external_orders(self.date, now=self.clock)
        self.assertTrue(m.load_json(self.receipts / f"{self.date}.json")["acknowledged"])


class QuoteTests(unittest.TestCase):
    def page(self, close_hour=16, market_day=2):
        row = [["SPY", "NYSEARCA"], "/g/fixture", "USD", [
            [[1], [
                [[2026, 12, 1, 16, None, None, None, [-18000]], [100]],
                [[2026, 12, market_day, close_hour, None, None, None, [-18000]], [103]],
                [[2026, 12, market_day, 20, None, None, None, [-18000]], [999]],
            ]],
        ]]
        daily = json.dumps([[row]], separators=(",", ":"))
        intraday = daily.replace("[[[1],[", "[[[1,[2026],[2026]],[")
        return (f"<script>AF_initDataCallback({{key: 'ds:2', hash: 'f', data:{intraday}, sideChannel: {{}}}});</script>"
                f"<script>AF_initDataCallback({{key: 'ds:13', hash: 'g', data:{daily}, sideChannel: {{}}}});</script>")

    def test_selects_exact_regular_close_from_daily_not_intraday_or_after_hours(self):
        with patch.object(m, "fetch_text", return_value=self.page()):
            quote = m.parse_quote(m.QUOTES[0], "2026-12-02")
        self.assertEqual(quote["price"], 103)
        self.assertAlmostEqual(quote["changePercent"], 3)
        self.assertEqual(quote["marketDate"], "2026-12-02")

    def test_no_substitute_for_missing_regular_close(self):
        with patch.object(m, "fetch_text", return_value=self.page(close_hour=15)):
            with self.assertRaisesRegex(RuntimeError, "regular_close_not_available"):
                m.parse_quote(m.QUOTES[0], "2026-12-02")


    def test_layout_fallback_keeps_exact_regular_close_requirement(self):
        # Simulate a Google layout where the old daily [1] row marker is gone,
        # while the symbol-specific payload still contains exact close points.
        page = self.page().replace("[[[1],[", "[[[5,12],[")
        with patch.object(m, "fetch_text", return_value=page):
            quote = m.parse_quote(m.QUOTES[0], "2026-12-02")
        self.assertEqual(quote["price"], 103)
        self.assertAlmostEqual(quote["changePercent"], 3)

    def test_committed_previous_close_allows_latest_only_google_payload(self):
        page = self.page().replace(
            "[[2026,12,1,16,null,null,null,[-18000]],[100]],", ""
        )
        with patch.object(m, "fetch_text", return_value=page):
            quote = m.parse_quote(m.QUOTES[0], "2026-12-02", previous_price=100)
        self.assertEqual(quote["price"], 103)
        self.assertAlmostEqual(quote["changePercent"], 3)

