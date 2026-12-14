import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ndx_premium import (
    ET,
    MarketContext,
    Quote,
    Theoretical,
    close_on_or_before,
    extended_is_today,
    fair_value,
    parse_nav,
    parse_qqq_daily,
    parse_response,
    parse_sina_quotes,
    parse_tencent,
    premium_pct,
    qqq_session,
    secid,
    tencent_symbol,
)


class TestPremium(unittest.TestCase):
    def test_premium_math(self):
        self.assertAlmostEqual(premium_pct(1.10, 1.00), 10.0)
        self.assertAlmostEqual(premium_pct(0.99, 1.00), -1.0)
        self.assertAlmostEqual(premium_pct(2.055, 1.889), 8.787, places=2)

    def test_premium_rejects_bad_iopv(self):
        with self.assertRaises(ValueError):
            premium_pct(1.0, 0.0)

    def test_secid_market_prefix(self):
        self.assertEqual(secid("513100"), "1.513100")  # Shanghai
        self.assertEqual(secid("159941"), "0.159941")  # Shenzhen

    def test_parse_response(self):
        payload = {
            "data": {
                "diff": [
                    {"f2": 2.055, "f3": 0.92, "f12": "513100", "f14": "纳指ETF国泰", "f441": 1.889},
                    {"f2": "-", "f3": "-", "f12": "159941", "f14": "纳指ETF广发", "f441": "-"},
                ]
            }
        }
        quotes = parse_response(payload, {})
        self.assertEqual(len(quotes), 2)
        self.assertAlmostEqual(quotes[0].premium_pct, 8.787, places=2)
        self.assertIsNone(quotes[1].price)
        self.assertIsNone(quotes[1].premium_pct)

    def test_quote_missing_iopv(self):
        q = Quote(code="513100", name="x", price=2.0, change_pct=0.0, iopv=None)
        self.assertIsNone(q.premium_pct)



class TestTencent(unittest.TestCase):
    def test_tencent_symbol(self):
        self.assertEqual(tencent_symbol("513100"), "sh513100")
        self.assertEqual(tencent_symbol("159941"), "sz159941")

    def test_parse_tencent(self):
        fields = [""] * 88
        fields[1], fields[2], fields[3] = "纳指ETF国泰", "513100", "2.092"
        fields[32], fields[77], fields[78] = "1.80", "18.94", "1.7588"
        line = 'v_sh513100="' + "~".join(fields) + '";'
        quotes = parse_tencent(line, {})
        self.assertEqual(len(quotes), 1)
        self.assertAlmostEqual(quotes[0].price, 2.092)
        self.assertAlmostEqual(quotes[0].iopv, 1.7588)
        # computed premium matches Tencent's own premium field (77)
        self.assertAlmostEqual(quotes[0].premium_pct, 18.94, places=2)


class TestTheoretical(unittest.TestCase):
    def test_fair_value_math(self):
        # 513100 sample verified 2026-12-14: NAV 1.7352 (2026-12-10),
        # QQQ 632.60 -> 640.57, USDCNY 6.6829 -> 6.6922
        fair = fair_value(1.7352, 640.57, 632.60, 6.6922, 6.6829)
        self.assertAlmostEqual(fair, 1.7352 * (640.57 / 632.60) * (6.6922 / 6.6829))
        self.assertAlmostEqual(fair, 1.7595, places=3)

    def test_fair_value_rejects_non_positive(self):
        with self.assertRaises(ValueError):
            fair_value(1.0, 0.0, 100.0, 7.0, 7.0)

    def test_close_on_or_before(self):
        closes = [("2026-12-09", 653.69), ("2026-12-10", 632.60), ("2026-12-11", 640.57)]
        self.assertEqual(close_on_or_before(closes, "2026-12-10"), 632.60)
        self.assertEqual(close_on_or_before(closes, "2026-12-12"), 640.57)  # weekend
        self.assertIsNone(close_on_or_before(closes, "2026-12-08"))

    def test_parse_nav(self):
        payload = {"Data": {"LSJZList": [{"FSRQ": "2026-12-10", "DWJZ": "1.7352"}]}}
        self.assertEqual(parse_nav(payload), ("2026-12-10", 1.7352))
        self.assertIsNone(parse_nav({"Data": {"LSJZList": []}}))
        self.assertIsNone(parse_nav({}))

    def test_parse_qqq_daily(self):
        text = (
            '/*<script>location.href=\'//sina.com\';</script>*/\n'
            'var([{"d":"2026-12-10","o":"646.71","h":"657.43","l":"631.66","c":"632.60"},'
            '{"d":"2026-12-11","o":"633.64","h":"645.28","l":"631.67","c":"640.57"}]);'
        )
        self.assertEqual(
            parse_qqq_daily(text),
            [("2026-12-10", 632.60), ("2026-12-11", 640.57)],
        )
        self.assertEqual(parse_qqq_daily("garbage"), [])

    def test_parse_sina_quotes(self):
        # Live sample 2026-12-14 21:02 CST (08:02 EST, premarket):
        # gb_qqq extended fields 21-24, hf_NQ prev settle is field 8.
        gb = ["纳百ETF", "640.5700", "1.26"] + ["0"] * 18 + [
            "641.3851", "0.13", "0.82", "Dec 14 08:02AM EST",
            "Dec 11 04:00PM EST", "632.6000",
        ]
        fx = ["20:24:52", "6.6922000000", "6.6929000000", "6.6829000000"]
        nq = ["26336.350", "", "26345.000", "26346.750", "26560.000",
              "26247.250", "20:25:57", "26322.500", "26472.000"]
        text = "\n".join(
            [
                'var hq_str_gb_qqq="' + ",".join(gb) + '";',
                'var hq_str_fx_susdcny="' + ",".join(fx) + '";',
                'var hq_str_hf_NQ="' + ",".join(nq) + '";',
            ]
        )
        ctx = parse_sina_quotes(text)
        self.assertAlmostEqual(ctx.qqq_latest, 640.57)
        self.assertAlmostEqual(ctx.qqq_extended_price, 641.3851)
        self.assertAlmostEqual(ctx.qqq_extended_change_pct, 0.13)
        self.assertEqual(ctx.qqq_extended_time, "Dec 14 08:02AM EST")
        self.assertAlmostEqual(ctx.fx_now, 6.6922)
        self.assertAlmostEqual(ctx.fx_prev_close, 6.6829)
        self.assertAlmostEqual(ctx.nq_change_pct, (26336.35 / 26472.0 - 1) * 100)

    def test_parse_sina_quotes_no_extended(self):
        # Regular hours: extended fields empty/zero must not crash.
        gb = ["纳百ETF", "640.5700", "1.26"] + ["0"] * 18 + [
            "", "0.00", "0.00", "", "Dec 14 11:00AM EST", "632.6000",
        ]
        ctx = parse_sina_quotes('var hq_str_gb_qqq="' + ",".join(gb) + '";')
        self.assertAlmostEqual(ctx.qqq_latest, 640.57)
        self.assertIsNone(ctx.qqq_extended_price)
        self.assertIsNone(ctx.qqq_extended_time)


class TestSession(unittest.TestCase):
    def et(self, *args):
        return datetime(*args, tzinfo=ET)

    def test_session_boundaries(self):
        # 2026-12-14 is a Monday.
        cases = [
            ((2026, 12, 14, 3, 59), "overnight"),
            ((2026, 12, 14, 4, 0), "premarket"),
            ((2026, 12, 14, 9, 29), "premarket"),
            ((2026, 12, 14, 9, 30), "regular"),
            ((2026, 12, 14, 15, 59), "regular"),
            ((2026, 12, 14, 16, 0), "afterhours"),
            ((2026, 12, 14, 19, 59), "afterhours"),
            ((2026, 12, 14, 20, 0), "overnight"),
            ((2026, 12, 12, 10, 0), "overnight"),  # Saturday
            ((2026, 12, 13, 10, 0), "overnight"),  # Sunday
        ]
        for args, expected in cases:
            self.assertEqual(qqq_session(self.et(*args)), expected, args)

    def test_session_dst_aware_from_utc(self):
        # Winter (EST, UTC-5): 14:30 UTC = 09:30 ET, regular open.
        winter = datetime(2026, 12, 14, 14, 30, tzinfo=timezone.utc).astimezone(ET)
        self.assertEqual(qqq_session(winter), "regular")
        # Summer (EDT, UTC-4): 13:30 UTC = 09:30 ET, regular open;
        # the same UTC clock in winter would still be premarket.
        summer = datetime(2026, 7, 13, 13, 30, tzinfo=timezone.utc).astimezone(ET)
        self.assertEqual(qqq_session(summer), "regular")
        self.assertEqual(
            qqq_session(datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc).astimezone(ET)),
            "premarket",
        )

    def test_extended_is_today(self):
        today = self.et(2026, 12, 14, 8, 2)
        self.assertTrue(extended_is_today("Dec 14 08:02AM EST", today))
        self.assertFalse(extended_is_today("Dec 11 07:59PM EST", today))
        self.assertFalse(extended_is_today(None, today))
        self.assertFalse(extended_is_today("garbage", today))

    def _ctx(self, **kw):
        base = dict(
            qqq_latest=640.57,
            qqq_extended_price=641.3851,
            qqq_extended_change_pct=0.13,
            qqq_extended_time="Dec 14 08:02AM EST",
        )
        base.update(kw)
        return MarketContext(**base)

    def test_price_selection_premarket_uses_extended(self):
        ctx = self._ctx()
        ctx.resolve(self.et(2026, 12, 14, 8, 2))
        self.assertEqual(ctx.session, "premarket")
        self.assertAlmostEqual(ctx.qqq_price_used, 641.3851)
        self.assertTrue(ctx.used_extended)

    def test_price_selection_afterhours_uses_extended(self):
        ctx = self._ctx(qqq_extended_time="Dec 14 05:30PM EST")
        ctx.resolve(self.et(2026, 12, 14, 17, 30))
        self.assertEqual(ctx.session, "afterhours")
        self.assertAlmostEqual(ctx.qqq_price_used, 641.3851)

    def test_price_selection_stale_extended_ignored(self):
        ctx = self._ctx(qqq_extended_time="Dec 11 07:59PM EST")
        ctx.resolve(self.et(2026, 12, 14, 8, 2))
        self.assertAlmostEqual(ctx.qqq_price_used, 640.57)
        self.assertFalse(ctx.used_extended)

    def test_price_selection_regular_and_overnight_keep_latest(self):
        ctx = self._ctx()
        ctx.resolve(self.et(2026, 12, 14, 11, 0))
        self.assertEqual(ctx.session, "regular")
        self.assertAlmostEqual(ctx.qqq_price_used, 640.57)
        ctx.resolve(self.et(2026, 12, 14, 22, 0))
        self.assertEqual(ctx.session, "overnight")
        self.assertAlmostEqual(ctx.qqq_price_used, 640.57)
        self.assertFalse(ctx.used_extended)

    def test_theoretical_premium_none_when_unknown(self):
        self.assertIsNone(Theoretical().premium_pct(2.0))
        self.assertIsNone(Theoretical(fair_value=1.75).premium_pct(None))
        self.assertAlmostEqual(
            Theoretical(fair_value=1.75).premium_pct(1.925), 10.0
        )


if __name__ == "__main__":
    unittest.main()
