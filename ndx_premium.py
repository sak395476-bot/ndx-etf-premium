#!/usr/bin/env python3
"""场内纳指 ETF 实时溢价监控 (Nasdaq-100 ETF premium monitor for A-shares).

Fetches real-time price and IOPV (intraday indicative net value) for
Nasdaq-100 ETFs listed on the Shanghai / Shenzhen exchanges and reports
the premium of market price over IOPV:

    premium = price / IOPV - 1

A high premium means buyers on-exchange are paying well above the
underlying basket value; QDII quota limits often push these premiums
into double digits, so checking before buying matters.

Data sources: Eastmoney public quote API (push2.eastmoney.com), with
Tencent (qt.gtimg.cn) as an automatic fallback when Eastmoney is
unreachable from the current network.
Standard library only, Python 3.9+.

Usage:
    python3 ndx_premium.py                 # one-shot table, sorted by premium
    python3 ndx_premium.py --json          # machine-readable output
    python3 ndx_premium.py --watch 30      # refresh every 30 seconds
    python3 ndx_premium.py --alert 10      # flag ETFs with premium >= 10%
    python3 ndx_premium.py --codes 513100,159941
    python3 ndx_premium.py --source tencent   # force the Tencent source
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from dataclasses import dataclass

# Default watchlist: Nasdaq-100 / Nasdaq-tech ETFs listed in mainland China.
# secid market prefix: 1 = Shanghai, 0 = Shenzhen.
DEFAULT_ETFS: dict[str, str] = {
    "513100": "纳指ETF国泰",
    "159941": "纳指ETF广发",
    "513300": "纳斯达克ETF华夏",
    "159632": "纳斯达克ETF华安",
    "513110": "纳指ETF华泰柏瑞",
    "159696": "纳指ETF易方达",
    "513390": "纳指100ETF博时",
    "159660": "纳指100ETF汇添富",
    "513870": "纳指ETF富国",
    "159501": "纳指ETF嘉实",
    "513290": "纳指生物科技ETF汇添富",
    "159513": "纳斯达克100ETF大成",
    "159509": "纳指科技ETF景顺",
}

API_URL = (
    "https://push2.eastmoney.com/api/qt/ulist.np/get"
    "?fltt=2&fields=f2,f3,f12,f14,f441&secids={secids}"
)
# f2 = latest price, f3 = change %, f12 = code, f14 = name, f441 = IOPV

TENCENT_URL = "https://qt.gtimg.cn/q={symbols}"
# Tencent tilde-separated fields (0-based): 1=name, 2=code, 3=price,
# 32=change %, 77=premium %, 78=IOPV. Verified 2026-12-14 against live
# quotes: price / field78 - 1 reproduces field77 for all 13 default ETFs.


def secid(code: str) -> str:
    """Eastmoney secid: Shanghai codes start with 5/6, Shenzhen with 1/0/3."""
    market = "1" if code[0] in "56" else "0"
    return f"{market}.{code}"


@dataclass
class Quote:
    code: str
    name: str
    price: float | None
    change_pct: float | None
    iopv: float | None

    @property
    def premium_pct(self) -> float | None:
        if not self.price or not self.iopv:
            return None
        return (self.price / self.iopv - 1.0) * 100.0


def premium_pct(price: float, iopv: float) -> float:
    """Premium of market price over IOPV, in percent."""
    if iopv <= 0:
        raise ValueError("IOPV must be positive")
    return (price / iopv - 1.0) * 100.0


def parse_response(payload: dict, names: dict[str, str]) -> list[Quote]:
    diff = (payload.get("data") or {}).get("diff") or []
    quotes: list[Quote] = []
    for row in diff:
        code = str(row.get("f12", ""))
        quotes.append(
            Quote(
                code=code,
                name=row.get("f14") or names.get(code, code),
                price=_as_float(row.get("f2")),
                change_pct=_as_float(row.get("f3")),
                iopv=_as_float(row.get("f441")),
            )
        )
    return quotes


def _as_float(value: object) -> float | None:
    if value in (None, "-", ""):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def fetch(codes: list[str], timeout: float = 10.0) -> list[Quote]:
    url = API_URL.format(secids=",".join(secid(c) for c in codes))
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (ndx-etf-premium)"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return parse_response(payload, DEFAULT_ETFS)


def tencent_symbol(code: str) -> str:
    """Tencent symbol: sh for Shanghai codes (5/6...), sz otherwise."""
    return ("sh" if code[0] in "56" else "sz") + code


def parse_tencent(text: str, names: dict[str, str]) -> list[Quote]:
    quotes: list[Quote] = []
    for line in text.strip().splitlines():
        if '"' not in line:
            continue
        fields = line.split('"')[1].split("~")
        if len(fields) <= 78:
            continue
        code = fields[2]
        quotes.append(
            Quote(
                code=code,
                name=fields[1] or names.get(code, code),
                price=_as_float(fields[3]),
                change_pct=_as_float(fields[32]),
                iopv=_as_float(fields[78]),
            )
        )
    return quotes


def fetch_tencent(codes: list[str], timeout: float = 10.0) -> list[Quote]:
    url = TENCENT_URL.format(symbols=",".join(tencent_symbol(c) for c in codes))
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (ndx-etf-premium)"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read().decode("gbk", errors="replace")
    quotes = parse_tencent(text, DEFAULT_ETFS)
    if not quotes:
        raise ValueError("Tencent returned no quotes")
    return quotes


def fetch_any(codes: list[str], source: str = "auto", timeout: float = 10.0) -> list[Quote]:
    """Fetch from the chosen source; 'auto' falls back to Tencent."""
    if source == "tencent":
        return fetch_tencent(codes, timeout)
    if source == "eastmoney":
        return fetch(codes, timeout)
    try:
        return fetch(codes, timeout)
    except Exception:
        return fetch_tencent(codes, timeout)


def render_table(quotes: list[Quote], alert_pct: float | None) -> str:
    rows = sorted(
        quotes,
        key=lambda q: (q.premium_pct is None, q.premium_pct or 0.0),
    )
    lines = [
        f"{'代码':<8}{'名称':<22}{'现价':>8}{'涨跌%':>9}{'IOPV':>9}{'溢价%':>9}",
        "-" * 65,
    ]
    for q in rows:
        flag = ""
        if alert_pct is not None and q.premium_pct is not None and q.premium_pct >= alert_pct:
            flag = "  ⚠ 高溢价"
        lines.append(
            f"{q.code:<8}{q.name:<20}"
            f"{_fmt(q.price):>8}{_fmt(q.change_pct):>9}"
            f"{_fmt(q.iopv):>9}{_fmt(q.premium_pct):>9}{flag}"
        )
    known = [q.premium_pct for q in quotes if q.premium_pct is not None]
    if known:
        lines.append("-" * 65)
        lines.append(f"平均溢价 {sum(known) / len(known):.2f}%  (n={len(known)})")
    return "\n".join(lines)


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}" if abs(value) < 10 else f"{value:.2f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="场内纳指 ETF 实时溢价监控")
    parser.add_argument("--codes", help="逗号分隔的 ETF 代码，默认监控全部纳指 ETF")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--watch", type=int, metavar="SECONDS", help="每隔 N 秒刷新")
    parser.add_argument("--alert", type=float, metavar="PCT", help="溢价达到该百分比时标记警告")
    parser.add_argument(
        "--source",
        choices=["auto", "eastmoney", "tencent"],
        default="auto",
        help="数据源：auto 东财失败时自动切腾讯（默认）",
    )
    args = parser.parse_args(argv)

    codes = (
        [c.strip() for c in args.codes.split(",") if c.strip()]
        if args.codes
        else list(DEFAULT_ETFS)
    )

    while True:
        try:
            quotes = fetch_any(codes, args.source)
        except Exception as exc:  # network/API failure: report, don't crash-loop silently
            print(f"数据获取失败: {exc}", file=sys.stderr)
            if not args.watch:
                return 1
            time.sleep(args.watch)
            continue

        if args.json:
            print(
                json.dumps(
                    [
                        {
                            "code": q.code,
                            "name": q.name,
                            "price": q.price,
                            "change_pct": q.change_pct,
                            "iopv": q.iopv,
                            "premium_pct": q.premium_pct,
                        }
                        for q in quotes
                    ],
                    ensure_ascii=False,
                )
            )
        else:
            print(time.strftime("%Y-%m-%d %H:%M:%S"))
            print(render_table(quotes, args.alert))

        if not args.watch:
            return 0
        time.sleep(args.watch)


if __name__ == "__main__":
    raise SystemExit(main())
