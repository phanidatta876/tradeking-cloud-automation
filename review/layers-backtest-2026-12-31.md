# TradeKing layers backtest — 31 Dec 2026 (paper only, main logic untouched)

Data: Yahoo 5-minute, 99 stocks, 59 sessions 5 Oct–30 Dec 2026 (today excluded, incomplete).
Baseline = old logic: S1 grade>=B + S2, first per stock/side/session, fill next bar open,
SL/T2/15:15, BE at T1 for S1, Rs1,000 risk/trade, 5x leverage cap, Angel costs.
Layers tested separately and combined. Script: workspace/tradeking-review/layers_backtest.py
Trades: layers-backtest-trades.csv · Numbers: layers-backtest-results.json

## Layer definitions
1. Regime gate (S1 only): NIFTY move from open in trade direction >=0.20% (mild variant 0.15%),
   NIFTY on trade side of its VWAP, breadth >=55% of universe above own VWAP (mirror for SELL).
2. Ranking allocator: max 3 trades/day (variants 2/4), max 3 concurrent (max Rs3,000 open risk),
   daily stop after -Rs2,000 realised; same-bar signals ranked by points + RVOL + relative strength - gap-fade.
3. Time-stop: exit at close after 45 min if MFE <0.5R and T1 not hit.

## Full 59 sessions
| Variant | Trades | /day | Win% | Avg R | Net PnL | PF | Worst day | Max DD | Days >=2 |
|---|---|---|---|---|---|---|---|---|---|
| Baseline old (unlimited cluster) | 430 | 7.29 | 56 | +0.290 | +Rs84,329 | 1.57 | -Rs10,524 | Rs10,998 | 45/59 |
| Regime only | 338 | 5.73 | 57 | +0.291 | +Rs66,416 | 1.58 | -Rs8,481 | Rs19,885 | 41/59 |
| Allocator only max4 | 152 | 2.58 | 59 | +0.305 | +Rs31,934 | 1.61 | -Rs3,353 | Rs9,523 | 45/59 |
| Time-stop only | 430 | 7.29 | 44 | +0.166 | +Rs31,554 | 1.26 | -Rs5,748 | Rs13,438 | 45/59 |
| ALL 3 layers max3 | 127 | 2.15 | 50 | +0.242 | +Rs19,188 | 1.60 | -Rs2,205 | Rs8,935 | 41/59 |
| Mild regime + Alloc3, NO time-stop | 128 | 2.17 | 60 | +0.341 | +Rs31,988 | 1.85 | -Rs3,353 | Rs5,925 | 41/59 |
| Regime + Alloc2, NO time-stop | 90 | 1.53 | 62 | +0.415 | +Rs28,977 | 2.25 | -Rs2,352 | Rs4,689 | 41/59 |

Baseline PnL is higher only because it takes unlimited correlated cluster risk
(up to ~15 trades / ~Rs15,000 planned risk in one morning). It is not executable
as-is on Rs1L with a sane risk cap. Per-trade quality (avg R, PF, worst day, drawdown)
is best for Mild regime + Alloc3 without time-stop, at 2.17 trades/day average.
On days with any signal it averages 2.6 trades; 41/59 days have >=2, 10/59 have zero.
No filter can guarantee 2 quality trades every day without forcing weak trades.

## Excel week (23-30 Dec) — data warning
Yahoo's current 5m history now shows 13 trades on 29 Dec (-Rs10,524) where the Excel
Week Review and journal show NO trades that day. Yahoo revised/backfilled that day
(this exact discrepancy was seen and retracted on 29 Dec evening). So the Excel-week
baseline here (47 trades, -Rs2,869) does not match the Excel file (32 trades, +Rs7,682).
Within this same downloaded data: Regime only +Rs7,806 (32 trades, 6.4/day),
Mild regime+Alloc3 +Rs1,286 (13 trades, 2.6/day), ALL 3 layers +Rs2,710.
Treat the Excel-week comparison as indicative only; the 59-session comparison is the decision basis.

## Split-half check (Mild regime + Alloc3, no time-stop)
First 29 sessions: 62 trades, 68% win, +Rs24,826, PF 2.76.
Second 30 sessions: 66 trades, 53% win, +Rs7,162, PF 1.30.
Positive in both halves, but clearly weaker recently — same decay as baseline
(PF 2.29 -> 1.27). Last 20 sessions: +Rs4,272, PF 1.25, 2.35/day.
Last 10 sessions: +Rs725, PF 1.08, 2.30/day.

## Verdicts per layer
- Regime gate: KEEP (mild 0.15% version). Cuts false S1 entries, improves PF/avg R with allocator.
  Alone it does not fix cluster risk or drawdown.
- Ranking allocator max3: KEEP. This is what makes the system executable on Rs1L:
  worst day -Rs10,524 -> -Rs3,353, max open risk capped at Rs3,000.
- Time-stop 45m/<0.5R: REJECT. It helped in the Excel week but destroyed expectancy
  over 59 sessions (avg R +0.290 -> +0.166, PnL +Rs84,329 -> +Rs31,554).
  Many eventual winners are slow starters. Do not add it.

## Recommendation
Do not change main logic yet. Paper-run "Mild regime + Alloc3, no time-stop" beside
the old signals for 4 weeks and compare live: trades/day, win%, avg R, worst day.
If it stays positive and >=2 trades on most active days, then add those two layers
to the main logic with Phani's confirmation. Otherwise keep the old logic.
Caveats: layers were designed after seeing the Excel week (in-sample design risk),
Yahoo data revisions, next-bar fills, costs modelled but extra slippage not included,
and the local EARLY EXIT (85%) exit is not in the cloud code used here.
