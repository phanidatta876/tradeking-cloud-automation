# TradeKing v2 — extensive strategy research & build (31 Dec 2026, paper only)

Live logic untouched: no file in `tradeking-cloud/tk/`, runner, paper variant,
supervisor, settings or Telegram was modified. All work in
`workspace/tradeking-v2/`, deliverables in `workspace/your_files/tradeking-v2/`.
Capital Rs1,00,000, risk Rs1,000/trade, Angel costs, next-bar fill, stop-first.
Data: Yahoo 5m/15m 59 sessions 5 Oct–30 Dec 2026, 99 stocks + NIFTY +
BANKNIFTY + India VIX; daily 3y. Yahoo 15m ceiling is 60d (probed: 6mo/1y
return 0 bars). Yahoo revised 29 Dec (13 trades/-Rs10,524 in replay vs none
in Phani's Excel) — rankings on identical data usable, absolute levels
distorted. No profit guarantee anywhere below; weekly/monthly loss is
normal and quantified.

## Executive verdict
1. **No new raw strategy beats Phani's engine.** 24 families backtested
   standalone on identical risk/costs (93,803 trades): 19 have PF<1 in both
   halves (kill list below). Only stocks-in-play ORB (RVOL>=1.5, top-10/day)
   is positive both halves: +0.064R net/trade, PF 1.20 — and +10bps
   slippage kills it, last-20 PF 0.75. Gap-fade is breakeven then dead.
   The edge in current paper/vNext is grading + regime + selection +
   allocator, not any textbook setup.
2. **ML ranking rejected out-of-sample.** Walk-forward logit/GBM AUC
   0.52–0.55 (CIs include 0.50), precision@2/day 0.39 vs rule 0.565,
   allocator test-half ML negative vs rule +Rs12,999. Do not add ML.
   Revisit after >=1,000 logged live-paper signals.
3. **Detect earlier, enter later.** 09:30 watchlist (RVOL+RS) finds day's
   movers at 29.7% precision vs 10.1% random, and signals inside the
   top-10 list earn +0.142R/SL 16.3% vs +0.062R/SL 35.8% outside — use as
   allocator ranking feature, not hard gate. But every earlier-entry,
   15m-confirmation-wait, and limit-retest variant lost money vs next-open.
   Late first-breaks (09:50) are the best trades. Sector RS aligned is a
   second ranking feature (+0.139R vs +0.034R against).
4. **Final v2 = vNext + cost/risk gate** (iterations below): 96 trades,
   1.63/day, 61.5% win, +0.446R/trade, PF 2.16, +Rs33,618, worst day
   -Rs3,596, maxDD Rs3,596, losing weeks 23% (3/13), months Oct/Nov/Dec
   +11,993/+8,827/+12,798 in-sample. Survives +10bps slippage
   (+Rs20,933, PF 1.62). Trade count honesty: 1.63/day average, ~2.2 on
   active days, 15 zero days — below literal 2–3/day. No tested config
   delivers 2–3 quality trades daily without forcing false ones.

## Comparison on identical data (59 sessions)
| Config | n | /day | win% | avgR | net | PF | worst | maxDD | H1 | H2 | L20 | losing wks |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Old unlimited | 430 | 7.29 | 56.0 | +0.290 | +84,329 | 1.57 | -10,524 | 10,998 | +56,535 | +27,794 | +10,625 | 31% |
| Current paper | 128 | 2.17 | 60.2 | +0.341 | +31,988 | 1.85 | -3,353 | 5,925 | +24,826 | +7,162 | +4,272 | — |
| vNext | 100 | 1.69 | 61.0 | +0.439 | +33,963 | 2.13 | -1,240 | 3,062 | +18,438 | +15,526 | +11,026 | 31% |
| **v2 final (I3)** | **96** | **1.63** | **61.5** | **+0.446** | **+33,618** | **2.16** | **-3,596** | **3,596** | **+16,479** | **+17,139** | **+12,640** | **23%** |

Old net is higher only via unlimited correlated cluster risk
(~Rs15–20k planned risk some mornings, not executable on Rs1L).

## Build-compare-modify iterations (each justified by prior result)
- I0 current paper → I1 +max2 same-side S1 +drop S2 ORB (autopsy: strongest
  robust change; S2 ORB dead +0.02R): PF up, worst day halved.
- I2 ranking without gap-fade star penalty (autopsy+ML coef: penalty
  wrong-signed): 100 trades, +0.439R, PF 2.13 = vNext.
- **I3 +cost gate (reject cost>15% of risk, stop<0.30%) = v2 final:**
  halves most balanced, L20 strongest, losing weeks 23%.
- I4 extension cap 2% / I5 RVOL dead-zone filter: avgR flat, trades fall
  to 1.34/1.25/day, DD up — rejected (count cost > quality gain).
- I6/I7 square-off exit (zoo suggested for breakouts): no improvement on
  graded signals — rejected, keep BE@T1→T2 cap.
- Slippage stress I3: +5bps PF 1.87, +10bps PF 1.62 — survives.

## Strategy zoo kill list (PF<1 both halves, do not add)
Range fade (-0.322R), VWAP mean reversion, CPR narrow, EMA pullback,
prev-day breakout standalone, last-hour momentum, volume ignition,
VWAP pullback standalone, PDB+retest, RSI reversion/momentum, NR7/inside,
MACD, opening drive, failed-breakout fade, Bollinger squeeze, RS-leader
breakout standalone, Supertrend flip, gap-and-go. Weak/one-half: ORB5/15/30.
Note: several exist inside Phani's engine *with grading/regime/S2 trend
filters* — standalone death does not mean delete from engine; it means do
not add them as new unfiltered signal sources. FADE/MR remain dormant
(zero trades in 59 sessions), unproven either way.

## Final v2 exact rules (paper selection over original engine signals)
S1 grade>=B; mild regime gate (NIFTY >=0.15% from open in direction +
NIFTY trade-side of VWAP + breadth >=55% aligned); allocator max3/day,
max3 concurrent, max2 same-side S1 concurrent, -Rs2,000 daily stop;
drop S2 ORB; cost<=15% of risk and stop>=0.30%; ranking
points+RVOL+RS (no star penalty); exit BE@T1 (S1), T2 1.5R/2R, 15:15
square-off, no time-stop. Implemented clean in
`workspace/tradeking-v2/strategy_v2.py` (no orders/credentials/network),
synthetic tests pass. Next paper A/B candidates (not in v2): watchlist+
sector-RS ranking bonus, stop-entry vs next-open, SIP-ORB+regime sleeve.

## Realistic expectations
Backtest PF 2.16 will decay live. Research base rates: SEBI 71% of
intraday cash traders lost money FY23; costs ~Rs110–175/trade hurdle;
a good retail system is PF 1.15–1.35, +0.05–0.15R/trade, 42–50% wins,
8–12 trade losing streaks, losing weeks ~25–40%, losing months possible
even if edge is real. Judge v2 on live paper avgR/PF, not backtest rupees.
Weekly/monthly "no loss" cannot be promised by any honest system.

## 4-week live paper gates (beside current paper, labelled, no mid-run changes)
GO: >=30 trades, avgR>+0.15 after costs, PF>1.3, worst day>-Rs2,500,
maxDD<Rs6,000, >=2 trades on >=60% sessions, v2 avgR>=current same-days.
NO-GO: avgR<=0, PF<1.0, any day<-Rs3,500, <1.2 trades/day.
Else extend 2 weeks. Log every skipped signal with reason.

## Risks / limitations
59 sessions only (Yahoo intraday ceiling); in-sample iteration risk;
29 Dec data revision; unadjusted prices; pseudo-VWAP for indices;
09:15 volume systematically zero; no earnings/news/VIX-event filter tested
(data foundation now caches VIX for future work); sector map not yet in
ranking; fills assume next-bar open (live slippage will differ).

## Next phase: site/subscription prerequisites (not now)
Do not sell signals on backtest. Prerequisites: (1) 3–6 months live paper
track record with timestamped signals, fills, costs, drawdowns published
honestly incl. losing weeks; (2) SEBI Research Analyst registration
(or advice through a registered entity) before charging for
recommendations/alerts in India — delayed-free-alert models still need
legal review; (3) risk disclosures, no return promises, grievance/
refund policy; (4) Angel One integration only after paper gates pass.
Trust comes from audited live record, not god-mode claims.

## Files
Data/features: `tradeking-v2/data_foundation.py`, `features.py`, `data/`
(coverage: `your_files/tradeking-v2/data-coverage.md`, leakage test pass).
Zoo: `zoo.py`, `run_zoo.py`, `strategy-zoo-report.md/-results.csv`,
`zoo-trades.csv`. Timing: `timing_study.py`, `timing-study-report.md`.
ML: `ml_ranking.py`, `ml-ranking-report.md`. Iterations: `iterations.py`,
`v2-iterations.csv`. Build: `strategy_v2.py`, `test_strategy_v2.py`,
`README.md`.
