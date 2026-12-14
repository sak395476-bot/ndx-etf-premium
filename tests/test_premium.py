import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ndx_premium import Quote, parse_response, parse_tencent, premium_pct, secid, tencent_symbol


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


if __name__ == "__main__":
    unittest.main()
