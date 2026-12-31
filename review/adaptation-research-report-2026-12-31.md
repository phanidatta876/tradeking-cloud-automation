# TradeKing v2 phase-2 — market/news adaptation research (31 Dec 2026, paper only)

Live logic untouched: no `tradeking-cloud/tk/*.py`, runner, paper variant or
Telegram file modified. Capital Rs1,00,000, risk Rs1,000/trade, Angel costs,
59 sessions Yahoo 5m (5 Oct–30 Dec 2026), ~99–102 stocks. Baselines
reproduced exactly in all three workstreams. Yahoo revised 29 Dec 2026
(replay losses that day vs none in Phani's Excel) — rankings on identical
data usable, absolute levels distorted. No profit guarantee; backtest
profit % below is in-sample and will decay live.

## Verdict in one line
**No adaptation layer is proven. v3 = v2 unchanged.** The engine already
adapts intraday (NIFTY regime gate, breadth, both-sides SELL on down days);
adding pre-open global/news gates, catalyst rules, chart-pattern filters or
a regime router deleted profitable trades in both halves. Adaptation we
keep: prospective shadow-logging of 4 hypotheses (below), retested on live
paper data — not fitted further on these 59 sessions.

## Percentages Phani asked for (59 sessions, costs included)
| Config | trades/day | win% | T1 hit% | T2 hit% | SL% | BE% | square-off% | avgR | PF | net Rs | profit%/month on Rs1L | worst day | losing weeks | zero days |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Old unlimited | 7.29 | 56.0 | 45.6* | 26.3 | 27.0 | 4.9 | 41.9 | +0.290 | 1.57 | +84,329 | 30.0 | -10,524 | 31% | — |
| Current paper | 2.17 | 60.2 | 46.9 | 25.0 | 21.9 | 3.1 | 50.0 | +0.341 | 1.85 | +31,988 | 11.4 | -3,353 | 23.1% | 10 |
| **v2 final = v3** | 1.63 | **61.5** | **52.1** | **31.2** | **20.8** | 3.1 | 44.8 | **+0.446** | **2.16** | +33,618 | 12.0 | -3,596 | 23.1% | 15 |

*Old T1 = MFE>=1R proxy. Old net is higher only via unlimited correlated
cluster risk (~Rs15–20k planned risk some mornings, not executable on
Rs1L). Monthly profit % is backtest arithmetic (period net / 2.81 months /
Rs1L), NOT a forecast: live PF for a real retail edge decays toward
1.15–1.35, losing weeks ~25–40%, losing months possible.

## 1) Global/news regime layer — REJECTED (36 tests)
Causal pre-open features: US indices prev close, crude, USDINR, Asia prev
close, India VIX level/change, NIFTY prev trend/range, NIFTY opening gap
(GIFT proxy; no reliable timestamped GIFT history obtainable).
18 round-threshold variants × 2 baselines: risk-off no-trade/halve,
direction bias, gap regimes, VIX regimes, crude/FX extremes.
- Risk-off mornings are *profitable* for this both-sides engine: US<=-1%
  days made v2 +Rs7,179 (+0.452R); skipping them raised losing weeks
  23%→38.5%. USDINR>=+0.3% days: +Rs16,283, SL 0% — gating them was the
  worst variant. VIX 15–16 was the best bucket (+0.671R), so VIX gates cut
  the best days. Direction bias: trades *against* the US cue (+0.387R) beat
  aligned (+0.327R) — the intraday gate already prices the open.
- Only formal pass: no-trade on NIFTY gap<=-0.5% (v2: 89 trades, 62.9% win,
  T1 52.8/T2 32.6/SL 19.1%, +0.485R, PF 2.35, +Rs34,500). Fragile: only 3
  trigger days, fails H1 on current-paper, ~1 chance pass expected from 36
  tests. Shadow-log only.
Detail: global-regime-report.md + global-regime-variants.csv (152 rows,
full/H1/H2/last20, all percentages, worst day/week, losing weeks).

## 2) Stock catalyst/news proxy + early detection — descriptive only
No historical news/earnings dataset available (none scraped); proxy =
|gap|>=1% + 09:30 RVOL>=2. 17 trading variants + 7 watchlist configs.
- Catalyst stocks continue: 212 stock-days, 59.4% continuation, +0.455%
  open-to-close, both halves. Gap *without* volume fades in every bucket
  (2–3% gap, RVOL<1.5: -0.919%). **RVOL is the news discriminator, not gap
  size** — this is how the strategy "reads news": volume confirms it.
- But catalyst stocks almost never pass engine filters (1 aligned signal in
  332-signal pool): boost = no-op, blackout removes good trades. No
  results-day trap left to remove. Catalyst-only playbooks (continuation,
  fade, OR15 breakout, VWAP pullback) all fail halves (PF 0.90–1.33 full,
  H2 negative).
- Early detection v2: 09:30 RS+RVOL top-10/side finds day movers at 39.0%
  precision vs 14.4% base, 27.4% recall vs 10.1% random (09:20 already
  36.4%). But it predicts *movement*, not TradeKing entries (signal recall
  11.5% vs 10.1% random). Watchlist ranking boosts are no-ops or hurt
  (chronological allocator); reserve-slot variant raises avgR (+0.501R,
  losing weeks 15%) but cuts net/count — post-hoc, shadow-log only.
Detail: catalyst-early-detection-report.md + 7 CSVs.

## 3) Chart/graph pattern mining — 1 stable feature, not a gate
22 causal features at signal time, pooled 430 signals; 32 selection tests,
~1.6 false positives expected, nothing passes Bonferroni.
- **POC distance (stable favourable):** close >0.25% beyond intraday
  volume-profile POC in trade direction +0.353R/SL 24.5% vs near-POC
  +0.080R/SL 35.4%, diff +0.273R, both halves, v2 diff +0.408R. As a hard
  v2 gate it fails H2/last-20. Log prospectively, do not gate yet.
- **Full EMA9/21/50 alignment (stable adverse):** +0.183R vs +0.403R
  partial — by the time all EMAs align, move is extended. Don't add EMA
  confirmation; excluding it collapses count.
- Rejected/null: HH/HL structure, compression, PDH/PDL room, VWAP
  slope/distance, value area, engulfing, hammer/star, doji, marubozu,
  inside/outside, wick rejection, close location.
Detail: chart-patterns-regime-router-report.md + feature CSVs.

## 4) Adaptive regime router — REJECTED (7 variants)
Causal 09:35/09:45 trend/range/high-vol classifier (breadth, NIFTY vs
open/VWAP, OR width/ATR, VIX). Range days (19) and high-vol days (24)
were profitable for v2 (+0.476R each) — routing/no-trade deleted good
trades; every variant loses to v2 on net in both halves and last-20
(range no-trade +Rs27,669/1.39/day; trend-only +Rs6,135/0.34/day). No fade
sleeve: range-fade/VWAP-MR died standalone in the zoo. The existing mild
regime gate is the right amount of adaptation.

## v3 decision
**Keep v2 exactly** (rules in strategy-v2-research-report-2026-12-31.md;
module workspace/tradeking-v2/strategy_v2.py, tests pass). No v3 module —
nothing beat v2 in both halves without cutting net/count. Shadow-log per
paper signal, pre-registered retest after >=100 prospective signals /
>=10 gap-down days: (a) NIFTY gap<=-0.5% days, (b) POC distance,
(c) EMA full-alignment flag, (d) 09:30 watchlist membership + reserve-slot
hypothesis. This is the correct adaptation loop: hypothesise from
backtest, prove on live paper, then adopt — not refit 59 sessions.

## Limitations
59 sessions/one regime; in-sample baselines; Yahoo revisions (29 Dec);
no news-sentiment/earnings/GIFT history; Asia same-morning partial at
09:15 IST so prev-close used; crude/FX daily staleness; ~85 variant tests
across workstreams ⇒ several chance "passes" expected, hence both-halves +
net + count bar. Sudden intraday news (Phani's Nvidia example) cannot be
predicted by any layer tested — defence is position sizing, max-2
same-side, daily stop, and SL discipline, already in v2.

## Files
global-regime-report.md, catalyst-early-detection-report.md,
chart-patterns-regime-router-report.md, v3-comparison.csv + variant/feature/
watchlist CSVs in workspace/your_files/tradeking-v2/; code global_regime.py,
catalyst_early.py, chart_regime.py in workspace/tradeking-v2/.
