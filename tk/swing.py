"""Swing (positional, delivery, long only) on daily candles.

Rules chosen by a 10-year study (train 2017-2022, test 2023-2026). Weak rules that failed
out of sample (plain 55-day breakouts, EMA-20 bounces, RSI-2 dips without filters)
were dropped.

  LEADER-BRK  Market leader breakout: close above its 55-day high on volume >= 1.5x the
              20-day average, stock in the top 20% of the universe by 60/120-day momentum,
              NIFTY in an uptrend (close > EMA50 > EMA200).
              Stop 2 x ATR, trailing 3 x ATR, exit if close < 97% of EMA10, max 60 days.
  LEADER-DIP  Leader pullback: same leaders + NIFTY filter, close > EMA200, RSI(2) < 10.
              Stop 2.5 x ATR, exit on the first close above EMA5, max 10 days.
Entry at the next session's open. Costs + slippage 0.25% round trip.
"""
import pandas as pd

from .core import atr, ema, rsi

SWING = {"LEADER-BRK": "Leader 55-Day Breakout", "LEADER-DIP": "Leader RSI-2 Pullback"}
COST_PCT = 0.25
MIN_RANK = 0.8


def market_ok(nifty):
    n = nifty["close"]
    e50, e200 = ema(n, 50), ema(n, 200)
    return (n > e50) & (e50 > e200)


def momentum_rank(d1, symbols, index):
    closes = pd.DataFrame({s: d1[s]["close"] for s in symbols if s in d1}).reindex(index).ffill(limit=3)
    r = (closes / closes.shift(120) - 1).rank(axis=1, pct=True) \
        + (closes / closes.shift(60) - 1).rank(axis=1, pct=True)
    return r / 2


def _frame(d, rank_s, mkt):
    d = d.copy()
    c = d["close"]
    d["ema5"], d["ema10"], d["ema200"] = ema(c, 5), ema(c, 10), ema(c, 200)
    d["rsi2"], d["rsi14"], d["atr"] = rsi(c, 2), rsi(c, 14), atr(d, 14)
    d["hi55"] = d["high"].rolling(55).max().shift()
    d["v20"] = d["volume"].rolling(20).mean().shift()
    d["rank"] = rank_s.reindex(d.index)
    d["mkt"] = mkt.reindex(d.index).fillna(False).astype(bool)
    lead = (d["rank"] >= MIN_RANK) & d["mkt"]
    d["LEADER-BRK"] = lead & (c > d["hi55"]) & (d["volume"] > 1.5 * d["v20"])
    d["LEADER-DIP"] = lead & (c > d["ema200"]) & (d["rsi2"] < 10)
    return d


def _plan(strat, close, a):
    if strat == "LEADER-BRK":
        return close - 2 * a, close + 4 * a, 60
    return close - 2.5 * a, close + 1.5 * a, 10


def _sim(d, strat):
    O, H, L, C = (d[k].values for k in ("open", "high", "low", "close"))
    A, E5, E10 = d["atr"].values, d["ema5"].values, d["ema10"].values
    s = d[strat].values
    out, i, n = [], 200, len(d)
    while i < n - 1:
        if not s[i]:
            i += 1
            continue
        stop, _, hold = _plan(strat, C[i], A[i])
        e = O[i + 1]
        risk = e - stop
        if risk <= 0:
            i += 1
            continue
        j, trail, px, why = i + 1, stop, None, ""
        while j < n:
            if L[j] <= trail:
                px, why = min(O[j], trail), ("SL" if trail == stop else "TRAIL")
                break
            if strat == "LEADER-DIP" and C[j] > E5[j]:
                px, why = C[j], "EXIT"
                break
            if strat == "LEADER-BRK" and j - i > 3 and C[j] < E10[j] * 0.97:
                px, why = C[j], "EXIT"
                break
            if j - i >= hold:
                px, why = C[j], "TIME"
                break
            if strat == "LEADER-BRK":
                trail = max(trail, H[i + 1:j + 1].max() - 3 * A[j])
            j += 1
        if px is None:
            break
        out.append({"strat": strat, "entry_date": d.index[i + 1], "exit_date": d.index[j],
                    "entry": float(e), "exit": float(px), "stop": float(stop),
                    "R": float((px - e) / risk - COST_PCT / 100 * e / risk), "why": why,
                    "ret_pct": float((px / e - 1) * 100 - COST_PCT), "days": int(j - i)})
        i = j + 1
    return out


def frames(d1, symbols):
    nifty = d1["NIFTY"]
    mkt = market_ok(nifty)
    rank = momentum_rank(d1, symbols, nifty.index)
    out = {}
    for s in symbols:
        if s in d1 and len(d1[s]) >= 220 and s in rank:
            out[s] = _frame(d1[s], rank[s], mkt)
    return out


def backtest(d1, symbols):
    rows = []
    for s, d in frames(d1, symbols).items():
        for st in SWING:
            for t in _sim(d, st):
                t["sym"] = s
                rows.append(t)
    return pd.DataFrame(rows)


def scan(d1, symbols):
    """Swing signals on the latest completed daily candle (buy at the next open)."""
    rows = []
    fr = frames(d1, symbols)
    mkt_now = bool(market_ok(d1["NIFTY"]).iloc[-1])
    for s, d in fr.items():
        i = len(d) - 1
        for st, name in SWING.items():
            if bool(d[st].iat[i]):
                c, a = float(d["close"].iat[i]), float(d["atr"].iat[i])
                stop, tgt, hold = _plan(st, c, a)
                rows.append({"sym": s, "strat": st, "name": name, "date": str(d.index[i].date()),
                             "entry": round(c, 2), "sl": round(stop, 2), "target": round(tgt, 2),
                             "risk_pct": round((c - stop) / c * 100, 2), "max_days": hold,
                             "rank": round(float(d["rank"].iat[i]) * 100),
                             "rsi14": round(float(d["rsi14"].iat[i]), 1),
                             "exit_rule": ("Trail 3xATR / close < 97% of EMA10"
                                           if st == "LEADER-BRK" else "First close above EMA5")})
    lead = []
    for s, d in fr.items():
        rk = d["rank"].iat[-1]
        if pd.notna(rk) and rk >= MIN_RANK:
            lead.append({"sym": s, "rank": round(float(rk) * 100), "close": round(float(d["close"].iat[-1]), 2),
                         "rsi2": round(float(d["rsi2"].iat[-1]), 1),
                         "to_hi55_pct": round(float((d["hi55"].iat[-1] / d["close"].iat[-1] - 1) * 100), 2)})
    lead.sort(key=lambda x: -x["rank"])
    return {"market_ok": mkt_now, "signals": rows, "leaders": lead[:20]}
