"""Target-hit research (Dec-2026): which S1 entries reach their target, and which exit plan
turns that into the best expectancy.  python -m tk.research_target

Uses ~60 sessions of Yahoo 5-minute candles for the whole universe. Each candidate is the
first ORB / Supertrend trigger per stock and side between 09:35 and 09:55 (same as Session 1),
filled at the next candle's open, stop first when a candle touches both stop and target,
costs included. Results are split into two halves of the period; a rule is only accepted
if it improves both halves.
"""
import datetime as dt
import os
import pickle
import sys

import numpy as np
import pandas as pd

from .core import DATA_DIR, UNIVERSE, round_trip_cost
from .data import cached, yahoo_many
from .strategies import CORE, MIDDAY, core_signals, prepare, triggers, nifty_ret5

SQ = dt.time(15, 15)
OUT = os.path.join(DATA_DIR, "target_research.txt")
CACHE = os.path.join(DATA_DIR, "target_cands.pkl")


def clean5(df):
    df = df[~df.index.duplicated(keep="last")]
    return df[(df.index.second == 0) & (df.index.minute % 5 == 0)].sort_index()


def build():
    syms = list(UNIVERSE)
    d1 = cached("d1_10y", syms + ["NIFTY", "BANKNIFTY"], "1d", "10y", 24 * 7)
    for s, df in yahoo_many(syms + ["NIFTY"], "1d", "3mo").items():
        o = d1.get(s)
        d = df if o is None else pd.concat([o, df])
        d1[s] = d[~d.index.duplicated(keep="last")].sort_index()
    m5 = {s: clean5(df) for s, df in yahoo_many(syms + ["NIFTY"], "5m", "60d").items()}
    nifty = m5["NIFTY"]
    nr5 = nifty_ret5(d1["NIFTY"])
    cands = []
    for s in syms:
        if s not in m5 or s not in d1 or len(m5[s]) < 500:
            continue
        f = prepare(m5[s], d1[s].iloc[-700:], nifty)
        t = triggers(f, last=dt.time(10, 30))
        if t.empty:
            continue
        t["sym"] = s
        t["n_ret5"] = nr5.reindex(pd.to_datetime(pd.Index(t["date"]))).values
        c = core_signals(t, last_signal="10:30", regime=False)
        if c.empty:
            continue
        cands.append(c)
    c = pd.concat(cands)
    c = c[c["date"] > min(c["date"])]          # first day has no OR context in history
    bars = {s: m5[s] for s in c["sym"].unique()}
    with open(CACHE, "wb") as fh:
        pickle.dump((c, bars, nifty), fh)
    return c, bars, nifty


def path(c, bars):
    """Per candidate: fill and the candles after it until 15:15 (high/low/close arrays)."""
    out = []
    for r in c.itertuples():
        b = bars[r.sym]
        day = b[(b.index.date == r.date)]
        after = day[(day.index > r.time) & (day.index.time <= SQ)]
        if not len(after):
            out.append(None)
            continue
        out.append((float(after["open"].iat[0]), after["high"].values, after["low"].values,
                    after["close"].values, after.index.time))
    return out


def exit_r(p, side, e, sl, tgt_r, be_at=None, time_exit=None, trail=None):
    """Return (R, status) for one trade. tgt_r in R of the planned risk (entry_ref - sl)."""
    fill, hi, lo, cl, tm = p
    risk = abs(e - sl)
    tgt = e + side * tgt_r * risk
    stop = sl
    best = fill
    for i in range(len(hi)):
        h, l = hi[i], lo[i]
        if side == 1:
            if l <= stop:
                return (stop - fill) / risk, "BE" if stop >= fill else "SL"
            if h >= tgt:
                return (tgt - fill) / risk, "TGT"
            best = max(best, h)
            if be_at is not None and best >= e + be_at * risk:
                stop = max(stop, fill)
            if trail is not None and best >= e + trail[0] * risk:
                stop = max(stop, best - trail[1] * risk)
        else:
            if h >= stop:
                return (fill - stop) / risk, "BE" if stop <= fill else "SL"
            if l <= tgt:
                return (fill - tgt) / risk, "TGT"
            best = min(best, l)
            if be_at is not None and best <= e - be_at * risk:
                stop = min(stop, fill)
            if trail is not None and best <= e - trail[0] * risk:
                stop = min(stop, best + trail[1] * risk)
        if time_exit is not None and tm[i] >= time_exit:
            return (cl[i] - fill) * side / risk, "TIME"
    return (cl[-1] - fill) * side / risk, "SQ"


def stats(rs, st):
    rs = np.asarray(rs, float)
    n = len(rs)
    if not n:
        return dict(n=0, tgt=0, sl=0, win=0, avg=0, pf=0, tot=0)
    pos, neg = rs[rs > 0].sum(), -rs[rs < 0].sum()
    return dict(n=n, tgt=round(100 * np.mean([s == "TGT" for s in st]), 1),
                sl=round(100 * np.mean([s == "SL" for s in st]), 1),
                win=round(100 * np.mean(rs > 0), 1), avg=round(rs.mean(), 3),
                pf=round(pos / neg, 2) if neg else 99, tot=round(rs.sum(), 1))


def run_plan(c, P, plan):
    rs, st = [], []
    for r, p in zip(c.itertuples(), P):
        if p is None:
            rs.append(np.nan); st.append("NA")
            continue
        x, s = exit_r(p, int(r.side), r.entry_ref, r.sl, **plan)
        risk = abs(r.entry_ref - r.sl)
        qty = max(1, int(1000 // risk))
        x -= round_trip_cost(p[0], p[0] + x * risk * r.side, qty) / (qty * risk)
        rs.append(x); st.append(s)
    return np.array(rs), np.array(st)


def main():
    if "--cached" in sys.argv and os.path.exists(CACHE):
        with open(CACHE, "rb") as fh:
            c, bars, nifty = pickle.load(fh)
    else:
        c, bars, nifty = build()
    c = c.sort_values("time").reset_index(drop=True)
    # live sizing uses atr mult 1.5 (already in c.sl); add extra features
    c["vw"] = (c["entry_ref"] / c["vwap"] - 1) * 100 * c["side"]
    c["a_nabs"] = c["n_from_open"] * c["side"]
    c["or_atr"] = (c["orh"] - c["orl"]) / c["datr"]
    c["room"] = 1 - c["day_range_used"]
    P = path(c, bars)
    days = sorted(c["date"].unique())
    half = days[len(days) // 2]
    lines = []

    def log(s=""):
        print(s, flush=True)
        lines.append(s)

    log(f"Target research  {days[0]} .. {days[-1]}  ({len(days)} sessions, split at {half})")

    live = (c["tod"] >= dt.time(9, 35)) & (c["tod"] <= dt.time(9, 55)) & \
           (c["from_open"] * c["side"] < CORE["max_from_open"]) & \
           (c["a_nabs"] >= CORE["nifty_min_move"]) & ~(c["n_ret5"].fillna(0) * c["side"] > CORE["nifty_ext5"]) & \
           (c["points"] >= 4)
    plans = {
        "current 3R": dict(tgt_r=3.0),
        "1R": dict(tgt_r=1.0), "1.25R": dict(tgt_r=1.25), "1.5R": dict(tgt_r=1.5), "2R": dict(tgt_r=2.0),
        "1.5R +BE@1R": dict(tgt_r=1.5, be_at=1.0),
        "2R +BE@1R": dict(tgt_r=2.0, be_at=1.0),
        "3R trail 1R@1.5": dict(tgt_r=3.0, trail=(1.5, 1.0)),
        "1.5R exit 12:00": dict(tgt_r=1.5, time_exit=dt.time(12, 0)),
        "1.5R exit 13:00": dict(tgt_r=1.5, time_exit=dt.time(13, 0)),
        "2R exit 13:00": dict(tgt_r=2.0, time_exit=dt.time(13, 0)),
    }
    res = {k: run_plan(c, P, v) for k, v in plans.items()}
    first = c["date"] < half

    def show(name, mask, plan):
        rs, st = res[plan]
        m = mask & ~np.isnan(rs)
        a = stats(rs[m], st[m]); h1 = stats(rs[m & first], st[m & first]); h2 = stats(rs[m & ~first], st[m & ~first])
        log(f"{name:38s} {plan:17s} n={a['n']:4d} tgt%={a['tgt']:5.1f} sl%={a['sl']:5.1f} win%={a['win']:5.1f} "
            f"avg={a['avg']:+.3f}R pf={a['pf']:5.2f} tot={a['tot']:+6.1f}R | H1 {h1['avg']:+.3f} ({h1['n']}) "
            f"H2 {h2['avg']:+.3f} ({h2['n']})")
        return a, h1, h2

    log("\n== A. Current S1 entries, different exit plans")
    for p in plans:
        show("current S1 (A/A+)", live, p)

    log("\n== B. Quality filters on top of current S1 (exit 1.5R and current 3R)")
    filt = {
        "RVOL>=1.5": c["rvol"] >= 1.5, "RVOL>=2": c["rvol"] >= 2,
        "rel strength vs NIFTY>0": c["a_rs"] > 0, "rel strength >0.3": c["a_rs"] > 0.3,
        "NIFTY 9/21 EMA trend with": c["a_ntrend"] > 0,
        "price on right side VWAP": c["vw"] > 0, "VWAP>0.2%": c["vw"] > 0.2,
        "ADX>=20": c["adx"] >= 20, "ADX>=25": c["adx"] >= 25,
        "gap with trade": c["a_gap"] > 0, "gap against trade": c["a_gap"] < 0,
        "OR < 0.5 dATR": c["or_atr"] < 0.5, "OR >= 0.5 dATR": c["or_atr"] >= 0.5,
        "day range used<0.5": c["day_range_used"] < 0.5,
        "risk 0.4-1.2%": c["riskpct_live"].between(0.4, 1.2),
        "risk >=0.6%": c["riskpct_live"] >= 0.6, "risk <0.6%": c["riskpct_live"] < 0.6,
        "NIFTY >=0.2% with": c["a_nabs"] >= 0.2, "NIFTY >=0.3% with": c["a_nabs"] >= 0.3,
        "ORB only": c["strat"] == "ORB", "ST only": c["strat"] == "ST",
        "A+ only": c["points"] >= 5, "buys": c["side"] == 1, "sells": c["side"] == -1,
        "datr>=2%": c["datr_pct"] >= 2,
    }
    rows = []
    for k, m in filt.items():
        for p in ("1.5R", "current 3R"):
            a, h1, h2 = show(k, live & m, p)
            rows.append((k, p, a, h1, h2))

    log("\n== C. Wider candidate pool (grade B, regime off) with the best filters - checking signal count")
    pool = (c["tod"] >= dt.time(9, 35)) & (c["tod"] <= dt.time(9, 55)) & \
           (c["from_open"] * c["side"] < CORE["max_from_open"])
    for k in ("rel strength vs NIFTY>0", "price on right side VWAP", "NIFTY 9/21 EMA trend with", "RVOL>=1.5"):
        show("pool(B+) + " + k, pool & (c["points"] >= 3) & filt[k], "1.5R")
    combo = filt["rel strength vs NIFTY>0"] & filt["price on right side VWAP"]
    for p in ("1.25R", "1.5R", "1.5R +BE@1R", "2R", "current 3R"):
        show("S1 + RS>0 + VWAP side", live & combo, p)
        show("pool(B+) + RS>0 + VWAP + NIFTY>=0.1", pool & (c["points"] >= 3) & combo & (c["a_nabs"] >= 0.1), p)

    with open(OUT, "w") as fh:
        fh.write("\n".join(lines))
    c.to_pickle(os.path.join(DATA_DIR, "target_feat.pkl"))
    return c, res


if __name__ == "__main__":
    main()
