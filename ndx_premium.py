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

With --theoretical, also estimate a fair value from the latest published
NAV (QDII NAVs lag 1-2 US sessions) adjusted for the underlying and FX
moves since the NAV date:

    fair = NAV * (QQQ_latest / QQQ_close_on_NAV_date)
               * (USDCNY_now / USDCNY_prev_close)
    theoretical premium = price / fair - 1

NAV from Eastmoney fund API, QQQ closes / latest / USDCNY / NQ futures
from Sina. It is an estimate (QQQ proxies the index; see README), not
investment advice.

Usage:
    python3 ndx_premium.py                 # one-shot table, sorted by premium
    python3 ndx_premium.py --json          # machine-readable output
    python3 ndx_premium.py --watch 30      # refresh every 30 seconds
    python3 ndx_premium.py --alert 10      # flag ETFs with premium >= 10%
    python3 ndx_premium.py --codes 513100,159941
    python3 ndx_premium.py --source tencent   # force the Tencent source
    python3 ndx_premium.py --theoretical     # add theoretical premium columns
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, time as dt_time
from zoneinfo import ZoneInfo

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

# --- Theoretical premium sources (all verified live 2026-12-14) ---
NAV_URL = (
    "https://api.fund.eastmoney.com/f10/lsjz"
    "?fundCode={code}&pageIndex=1&pageSize=2"
)
# Data.LSJZList[0]: FSRQ = NAV date, DWJZ = unit NAV. NAV dates differ
# per fund (513100 was 2026-12-10 on 2026-12-14 evening).
QQQ_DAILY_URL = (
    "https://stock.finance.sina.com.cn/usstock/api/jsonp.php/var/"
    "US_MinKService.getDailyK?symbol=QQQ"
)
# JSONP var([{d,o,h,l,c,v,a}, ...]) full history; tail holds recent closes.
SINA_QUOTES_URL = "https://hq.sinajs.cn/list=gb_qqq,fx_susdcny,hf_NQ"
# gb_qqq: 1=latest price, 2=change %, 26=prev close (640.57/632.60-1
# reproduced the 1.26% change field); extended hours: 21=extended
# price, 22=extended change % vs field1, 23=extended change amount,
# 24=extended timestamp ('Dec 14 08:02AM EST'), 25=regular-session
# timestamp. fx_susdcny: 1=bid now, 2=ask, 3=prev close (verified:
# mid field8 - field3 = change field11, and field11/field3 = change%
# field10; field5 is the open, not prev close).
# hf_NQ: 0=futures latest, 8=prev settle.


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


@dataclass
class Theoretical:
    """Fair-value estimate for one fund; fields stay None when unknown."""

    nav: float | None = None
    nav_date: str | None = None
    fair_value: float | None = None

    def premium_pct(self, price: float | None) -> float | None:
        if not price or not self.fair_value:
            return None
        return (price / self.fair_value - 1.0) * 100.0


ET = ZoneInfo("America/New_York")

# US session -> Chinese label shown in the context line.
SESSION_LABELS = {
    "premarket": "盘前",
    "regular": "盘中",
    "afterhours": "盘后",
    "overnight": "夜盘·期货参照",
}


def qqq_session(now_et: datetime) -> str:
    """US equity session for an America/New_York datetime.

    premarket 04:00-09:30, regular 09:30-16:00, afterhours
    16:00-20:00 ET; overnight/weekend otherwise. Pure function so
    boundaries and DST conversion are unit-testable.
    """
    if now_et.weekday() >= 5:
        return "overnight"
    t = now_et.timetz().replace(tzinfo=None)
    if dt_time(4, 0) <= t < dt_time(9, 30):
        return "premarket"
    if dt_time(9, 30) <= t < dt_time(16, 0):
        return "regular"
    if dt_time(16, 0) <= t < dt_time(20, 0):
        return "afterhours"
    return "overnight"


def extended_is_today(timestamp: str | None, today_et: datetime) -> bool:
    """True when a Sina extended-hours timestamp ('Dec 14 08:02AM EST')
    falls on today's ET date. The string carries no year, so month/day
    is all that can be checked; unparseable stamps count as stale."""
    if not timestamp:
        return False
    parts = timestamp.split()
    if len(parts) < 2:
        return False
    try:
        parsed = datetime.strptime(f"{parts[0]} {parts[1]}", "%b %d")
    except ValueError:
        return False
    return (parsed.month, parsed.day) == (today_et.month, today_et.day)


@dataclass
class MarketContext:
    """Shared inputs for the theoretical estimate, fetched once per run."""

    qqq_latest: float | None = None
    qqq_extended_price: float | None = None
    qqq_extended_change_pct: float | None = None
    qqq_extended_time: str | None = None
    fx_now: float | None = None
    fx_prev_close: float | None = None
    nq_latest: float | None = None
    nq_prev_settle: float | None = None
    qqq_closes: list[tuple[str, float]] | None = None  # (date, close), ascending
    # Filled by resolve(): which QQQ price the fair value actually uses.
    session: str | None = None
    qqq_price_used: float | None = None
    used_extended: bool = False

    @property
    def nq_change_pct(self) -> float | None:
        if not self.nq_latest or not self.nq_prev_settle:
            return None
        return (self.nq_latest / self.nq_prev_settle - 1.0) * 100.0

    def resolve(self, now_et: datetime | None = None) -> None:
        """Pick the QQQ price for the fair-value estimate.

        During premarket/afterhours the regular print (field1) is the
        last regular close, so prefer today's extended-hours price
        (field21) when present. During regular hours field1 is live.
        Overnight/weekend there is no fresh QQQ print at all: keep the
        last price and let the NQ futures line carry the overnight
        move as context (folding futures into fair value would mix a
        futures basis into a NAV estimate).
        """
        now_et = now_et or datetime.now(ET)
        self.session = qqq_session(now_et)
        self.qqq_price_used = self.qqq_latest
        self.used_extended = False
        if (
            self.session in ("premarket", "afterhours")
            and self.qqq_extended_price
            and extended_is_today(self.qqq_extended_time, now_et)
        ):
            self.qqq_price_used = self.qqq_extended_price
            self.used_extended = True


def fair_value(
    nav: float,
    qqq_latest: float,
    qqq_close_on_nav_date: float,
    fx_now: float,
    fx_prev_close: float,
) -> float:
    """NAV adjusted for underlying + FX movement since the NAV date."""
    for value in (nav, qqq_latest, qqq_close_on_nav_date, fx_now, fx_prev_close):
        if value <= 0:
            raise ValueError("fair-value inputs must be positive")
    return nav * (qqq_latest / qqq_close_on_nav_date) * (fx_now / fx_prev_close)


def close_on_or_before(
    closes: list[tuple[str, float]], date: str
) -> float | None:
    """Close on `date`, or the last trading day before it (NAV dates can
    fall on US holidays/weekends). `closes` must be date-ascending."""
    result = None
    for day, close in closes:
        if day > date:
            break
        result = close
    return result


def parse_nav(payload: dict) -> tuple[str, float] | None:
    rows = ((payload.get("Data") or {}).get("LSJZList")) or []
    if not rows:
        return None
    nav = _as_float(rows[0].get("DWJZ"))
    date = rows[0].get("FSRQ")
    if nav is None or not date:
        return None
    return str(date), nav


def parse_qqq_daily(text: str) -> list[tuple[str, float]]:
    start, end = text.find("(["), text.rfind("])")
    if start < 0 or end < 0:
        return []
    rows = json.loads(text[start + 1 : end + 1])
    closes = []
    for row in rows:
        close = _as_float(row.get("c"))
        if row.get("d") and close is not None:
            closes.append((str(row["d"]), close))
    return closes


def parse_sina_quotes(text: str) -> MarketContext:
    ctx = MarketContext()
    for line in text.strip().splitlines():
        if '"' not in line:
            continue
        fields = line.split('"')[1].split(",")
        if line.startswith("var hq_str_gb_qqq=") and len(fields) > 26:
            ctx.qqq_latest = _as_float(fields[1])
            # Extended-hours fields are empty/zero during regular hours.
            ctx.qqq_extended_price = _as_float(fields[21]) or None
            ctx.qqq_extended_change_pct = _as_float(fields[22])
            ctx.qqq_extended_time = fields[24].strip() or None
        elif line.startswith("var hq_str_fx_susdcny=") and len(fields) > 3:
            ctx.fx_now = _as_float(fields[1])  # bid
            ctx.fx_prev_close = _as_float(fields[3])
        elif line.startswith("var hq_str_hf_NQ=") and len(fields) > 8:
            ctx.nq_latest = _as_float(fields[0])
            ctx.nq_prev_settle = _as_float(fields[8])
    return ctx


def _get(url: str, referer: str, encoding: str, timeout: float) -> str:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (ndx-etf-premium)", "Referer": referer},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode(encoding, errors="replace")


def fetch_market_context(timeout: float = 10.0) -> MarketContext:
    """QQQ latest/history + USDCNY + NQ futures; each leg may fail alone."""
    ctx = MarketContext()
    try:
        ctx = parse_sina_quotes(
            _get(SINA_QUOTES_URL, "https://finance.sina.com.cn", "gbk", timeout)
        )
    except Exception:
        pass
    try:
        ctx.qqq_closes = parse_qqq_daily(
            _get(QQQ_DAILY_URL, "https://finance.sina.com.cn", "utf-8", timeout)
        ) or None
    except Exception:
        pass
    ctx.resolve()
    return ctx


def fetch_nav(code: str, timeout: float = 10.0) -> tuple[str, float] | None:
    text = _get(NAV_URL.format(code=code), "https://fundf10.eastmoney.com/", "utf-8", timeout)
    return parse_nav(json.loads(text))


def theoretical_for(
    codes: list[str], ctx: MarketContext, timeout: float = 10.0
) -> dict[str, Theoretical]:
    """Per-fund estimate; a failed NAV fetch yields n/a for that fund only."""
    result: dict[str, Theoretical] = {}
    for code in codes:
        entry = Theoretical()
        try:
            found = fetch_nav(code, timeout)
        except Exception:
            found = None
        if found:
            entry.nav_date, entry.nav = found
            base = (
                close_on_or_before(ctx.qqq_closes, entry.nav_date)
                if ctx.qqq_closes
                else None
            )
            qqq_price = ctx.qqq_price_used or ctx.qqq_latest
            if base and qqq_price and ctx.fx_now and ctx.fx_prev_close:
                try:
                    entry.fair_value = fair_value(
                        entry.nav, qqq_price, base, ctx.fx_now, ctx.fx_prev_close
                    )
                except ValueError:
                    pass
        result[code] = entry
    return result


def render_table(
    quotes: list[Quote],
    alert_pct: float | None,
    theoretical: dict[str, Theoretical] | None = None,
    ctx: MarketContext | None = None,
) -> str:
    rows = sorted(
        quotes,
        key=lambda q: (q.premium_pct is None, q.premium_pct or 0.0),
    )
    header = f"{'代码':<8}{'名称':<22}{'现价':>8}{'涨跌%':>9}{'IOPV':>9}{'溢价%':>9}"
    width = 65
    if theoretical is not None:
        header += f"{'NAV(日期)':>14}{'理论净值':>10}{'理论溢价%':>11}"
        width = 100
    lines = [header, "-" * width]
    for q in rows:
        flag = ""
        if alert_pct is not None and q.premium_pct is not None and q.premium_pct >= alert_pct:
            flag = "  ⚠ 高溢价"
        line = (
            f"{q.code:<8}{q.name:<20}"
            f"{_fmt(q.price):>8}{_fmt(q.change_pct):>9}"
            f"{_fmt(q.iopv):>9}{_fmt(q.premium_pct):>9}"
        )
        if theoretical is not None:
            entry = theoretical.get(q.code) or Theoretical()
            nav = (
                f"{entry.nav:.4f}({entry.nav_date[5:]})"
                if entry.nav is not None and entry.nav_date
                else "n/a"
            )
            fair = _fmt(entry.fair_value) if entry.fair_value else "n/a"
            theo = entry.premium_pct(q.price)
            line += f"{nav:>14}{fair:>10}{(_fmt(theo) if theo is not None else 'n/a'):>11}"
        lines.append(line + flag)
    known = [q.premium_pct for q in quotes if q.premium_pct is not None]
    if known:
        lines.append("-" * width)
        lines.append(f"平均溢价 {sum(known) / len(known):.2f}%  (n={len(known)})")
    if theoretical is not None and ctx is not None:
        lines.append(_context_line(ctx))
    return "\n".join(lines)


def _context_line(ctx: MarketContext) -> str:
    parts = []
    qqq_price = ctx.qqq_price_used or ctx.qqq_latest
    if qqq_price:
        label = SESSION_LABELS.get(ctx.session or "", "")
        text = f"QQQ {qqq_price:.2f}"
        if label:
            text += f"（{label}"
            if ctx.used_extended and ctx.qqq_extended_change_pct is not None:
                text += f" {ctx.qqq_extended_change_pct:+.2f}%"
            text += ")"
        parts.append(text)
    if ctx.fx_now:
        parts.append(f"USDCNY {ctx.fx_now:.4f}")
    if ctx.nq_change_pct is not None:
        parts.append(f"NQ期货 {ctx.nq_latest:.0f} ({ctx.nq_change_pct:+.2f}% vs 昨结算)")
    return "理论溢价口径: " + (" · ".join(parts) if parts else "数据源不可用")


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
    parser.add_argument(
        "--theoretical",
        action="store_true",
        help="同时估算理论溢价（最新净值按 QQQ 与汇率变动调整）",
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

        theoretical = ctx = None
        if args.theoretical:
            ctx = fetch_market_context()
            theoretical = theoretical_for([q.code for q in quotes], ctx)

        if args.json:
            rows = []
            for q in quotes:
                row = {
                    "code": q.code,
                    "name": q.name,
                    "price": q.price,
                    "change_pct": q.change_pct,
                    "iopv": q.iopv,
                    "premium_pct": q.premium_pct,
                }
                if theoretical is not None:
                    entry = theoretical.get(q.code) or Theoretical()
                    row.update(
                        nav=entry.nav,
                        nav_date=entry.nav_date,
                        fair_value=entry.fair_value,
                        theoretical_premium_pct=entry.premium_pct(q.price),
                        qqq_session=ctx.session if ctx else None,
                        qqq_price_used=ctx.qqq_price_used if ctx else None,
                        qqq_extended_change_pct=(
                            ctx.qqq_extended_change_pct if ctx else None
                        ),
                    )
                rows.append(row)
            print(json.dumps(rows, ensure_ascii=False))
        else:
            print(time.strftime("%Y-%m-%d %H:%M:%S"))
            print(render_table(quotes, args.alert, theoretical, ctx))

        if not args.watch:
            return 0
        time.sleep(args.watch)


if __name__ == "__main__":
    raise SystemExit(main())
