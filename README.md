# 场内纳指 ETF 溢价监控 / ndx-etf-premium

监控沪深场内纳斯达克100 ETF 的实时溢价率（现价相对 IOPV 参考净值的溢价），买入前先看溢价，避免在 QDII 额度紧张、溢价冲到两位数时追高。

Monitor the real-time premium of Nasdaq-100 ETFs listed on the Shanghai/Shenzhen exchanges (market price vs. IOPV). QDII quota limits frequently push these premiums into double digits — check before you buy.

## 为什么需要它

场内纳指 ETF 受 QDII 额度限制，申购受限时场内价格会明显高于基金净值。溢价 15% 意味着你为同样的底层资产多付了 15%，且溢价回落本身就是亏损来源。本工具一次性拉取全部主流纳指 ETF 的现价与 IOPV，算出溢价并排序，方便挑溢价最低的那只。

## 使用

零依赖，Python 3.9+ 标准库即可：

```bash
python3 ndx_premium.py                # 一次性输出，按溢价从低到高排序
python3 ndx_premium.py --alert 10     # 溢价 ≥10% 时标记警告
python3 ndx_premium.py --watch 30     # 每 30 秒刷新
python3 ndx_premium.py --json         # JSON 输出，便于接入自己的脚本
python3 ndx_premium.py --codes 513100,159941,513300
python3 ndx_premium.py --source tencent   # 强制用腾讯源（默认 auto：东财失败自动切腾讯）
python3 ndx_premium.py --theoretical      # 附加理论溢价估算（见下）
```

## 理论溢价估算（--theoretical）

IOPV 在美股休市时段基本停留在上一交易日口径，QDII 基金净值又滞后 1–2 个美股交易日公布，只看 IOPV 溢价容易误判。`--theoretical` 用最新公布净值、按净值日以来标的与汇率的变动滚动估算一个"理论净值"：

```
理论净值 = 最新净值 × (QQQ 最新价 / QQQ 在净值日的收盘价) × (USDCNY 现价 / USDCNY 昨收)
理论溢价 = 现价 / 理论净值 − 1
```

表格会多出 `NAV(日期)`、`理论净值`、`理论溢价%` 三列，底部附 QQQ / USDCNY / 纳指期货（NQ，相对昨结算）作为隔夜行情参照；`--json` 同步输出 `nav`、`nav_date`、`fair_value`、`theoretical_premium_pct`、`qqq_session`、`qqq_price_used`、`qqq_extended_change_pct` 字段。单只基金净值取不到时该行显示 `n/a`，不影响其他行。

QQQ 价格按美东时段选价（底部口径行会标注）：盘前（04:00–09:30 ET）/盘后（16:00–20:00 ET）优先用当日盘前盘后价，如 `QQQ 641.39（盘前 +0.13%)`；盘中用实时价；夜盘/周末没有新鲜 QQQ 报价，保留上一价格、隔夜变动看 NQ 期货参照行（不把期货基差折进理论净值）。

数据来源：净值取东方财富基金接口（api.fund.eastmoney.com，各基金净值日期可能不同）；QQQ 日收盘、QQQ 最新价、USDCNY、NQ 期货取新浪行情（hq.sinajs.cn / stock.finance.sina.com.cn）。

局限（重要）：

- 用 QQQ 代理纳斯达克100 指数，与各基金实际持仓（纳指科技、生物科技等主题基金尤其）存在跟踪偏差；
- 汇率用在岸 USDCNY 买入价与昨收之比，是近似口径，基金实际估值汇率（中间价/离岸）可能不同；
- 美股夜盘（20:00–04:00 ET）/周末 QQQ 无新鲜报价，理论净值停留在上一价格口径，隔夜变动主要靠底部 NQ 期货参照，理论净值会低估隔夜涨幅；盘前/盘后价流动性薄，可能与开盘价有偏差；
- 净值本身滞后且含申赎、费用等因素，理论净值只是估算，不构成投资建议。

Theoretical premium (`--theoretical`): rolls the latest published NAV forward by QQQ and USDCNY moves since the NAV date to estimate fair value, since QDII NAVs lag 1–2 US sessions and IOPV is stale while the US market is closed. The QQQ price is session-aware (America/New_York): premarket (04:00–09:30 ET) and after-hours (16:00–20:00 ET) use today's extended-hours print when available, regular hours use the live print, and overnight/weekend keeps the last print with the NQ futures change shown as context (futures basis is not folded into fair value). QQQ is only a proxy for the index and the FX leg uses onshore bid vs. prev close. Estimate only, not investment advice.

输出示例（示意）：

```
2026-12-14 10:30:00
代码      名称                    现价    涨跌%     IOPV     溢价%
-----------------------------------------------------------------
159941  纳指ETF广发            1.511     0.85    1.402     7.78
513100  纳指ETF国泰            2.055     0.92    1.889     8.79
...
-----------------------------------------------------------------
平均溢价 12.34%  (n=13)
```

## 数据来源与口径

- 数据源：东方财富公开行情接口（push2.eastmoney.com），字段 f2=现价、f3=涨跌幅、f441=IOPV 参考净值；东财在某些网络下不可达时，默认自动切到腾讯行情（qt.gtimg.cn，字段 3=现价、32=涨跌幅、78=IOPV），也可用 `--source eastmoney|tencent` 强制指定。
- 溢价率 = 现价 / IOPV − 1。IOPV 在美股休市时段为上一交易日净值口径，溢价会包含隔夜美股期货变动，解读时请结合纳指期货涨跌。
- 接口为公开行情源，可能限流或变更；获取失败时工具会报错退出（`--watch` 模式下重试），不会输出假数据。

## 默认监控列表

513100 国泰、159941 广发、513300 华夏、159632 华安、513110 华泰柏瑞、159696 易方达、513390 博时、159660 汇添富、513870 富国、159501 嘉实、513290 汇添富纳指生物科技、159513 大成、159509 景顺纳指科技。用 `--codes` 可自定义。

## 测试

```bash
python3 -m unittest discover -s tests
```

## 免责声明

本工具仅提供行情数据整理，不构成投资建议。溢价数据以交易所与基金公司披露为准。

## License

MIT
