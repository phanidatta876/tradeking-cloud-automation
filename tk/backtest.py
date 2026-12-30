"""Bar-by-bar trade simulation for intraday setups (conservative fills).

Entry  = open of the bar after the signal candle.
Exits  = stop / target checked on 5-minute highs and lows; if one bar touches both,
         the STOP is assumed first. Optional move-stop-to-breakeven at be_at R.
Square-off at 15:15 IST (open of the 15:15 bar).
Costs  = Angel One intraday charges + slippage, ~0.12% of price per round trip.
"""
import datetime as dt

import numpy as np
import pandas as pd

COST_PCT = 0.12
TARGETS = [1.0, 1.5, 2.0, 3.0, 99.0]
BE = [0.0, 1.0]
SQ = dt.time(15, 15)


def _outcome(side, entry, stop, H, L, C, O_exit, target_r, be_at):
    risk = (entry - stop) * side
    tgt = entry + side * target_r * risk
    if side == 1:
        hit_stop, hit_tgt = L <= stop, H >= tgt
    else:
        hit_stop, hit_tgt = H >= stop, L <= tgt
    n = len(H)
    i_stop = np.argmax(hit_stop) if hit_stop.any() else n
    i_tgt = np.argmax(hit_tgt) if hit_tgt.any() else n
    if be_at > 0:
        lvl = entry + side * be_at * risk
        reach = (H >= lvl) if side == 1 else (L <= lvl)
        if reach.any():
            i_be = np.argmax(reach)
            if i_be < min(i_stop, i_tgt):
                after = np.zeros(n, bool)
                after[i_be + 1:] = True
                hit_be = after & ((L <= entry) if side == 1 else (H >= entry))
                if hit_be.any():
                    j = np.argmax(hit_be)
                    if j < i_tgt and j < i_stop:
                        return 0.0, j, "BE"
    if i_stop <= i_tgt and i_stop < n:
        return -1.0, i_stop, "SL"
    if i_tgt < n:
        return target_r, i_tgt, "TGT"
    px = O_exit if O_exit is not None else C[-1]
    return (px - entry) * side / risk, n - 1, "EOD"


def stop_for(variant, side, entry, stop, atr5):
    """S = structural stop, A/B = at least 1.5 / 2.5 x 5-min ATR away (wider of the two)."""
    if variant == "S":
        return stop
    k = {"A": 1.5, "B": 2.5}[variant]
    far = entry - side * k * atr5
    return min(stop, far) if side == 1 else max(stop, far)


STOPS = ["S", "A", "B"]


def simulate(cands, frames, targets=TARGETS, be_levels=BE, cost_pct=COST_PCT, stops=STOPS):
    """Adds columns r_<stop>_<tgt>_<be> (net R after costs) for each candidate."""
    out = []
    for sym, g in cands.groupby("sym"):
        df = frames[sym]
        idx = df.index
        pos = {t: i for i, t in enumerate(idx)}
        H, L, C, O = (df[k].values for k in ("high", "low", "close", "open"))
        dates = df["date"].values
        tod = df["tod"].values
        for _, r in g.iterrows():
            i = pos.get(r["time"])
            if i is None or i + 1 >= len(idx) or dates[i + 1] != dates[i] or tod[i + 1] >= SQ:
                continue
            j0 = i + 1
            j1 = j0
            while j1 < len(idx) and dates[j1] == dates[i] and tod[j1] < SQ:
                j1 += 1
            o_exit = O[j1] if j1 < len(idx) and dates[j1] == dates[i] else None
            entry, side = O[j0], int(r["side"])
            rec = {"key": r.name, "entry": entry}
            for sv in stops:
                stop = stop_for(sv, side, entry, float(r["stop"]), float(r["atr5"]))
                if (entry - stop) * side <= 0:
                    break  # gapped through the stop: skip the trade
                risk = (entry - stop) * side
                cost_r = cost_pct / 100 * entry / risk
                rec[f"riskpct_{sv}"] = risk / entry * 100
                for tr in targets:
                    for be in be_levels:
                        res, k, why = _outcome(side, entry, stop, H[j0:j1], L[j0:j1],
                                               C[j0:j1], o_exit, tr, be)
                        rec[f"r_{sv}_{tr:g}_{be:g}"] = res - cost_r
            else:
                out.append(rec)
    res = pd.DataFrame(out).set_index("key")
    return cands.join(res, how="inner")


def stats(r):
    """Summary of a series of net R results."""
    r = pd.Series(r).dropna()
    if r.empty:
        return {"n": 0, "win": 0, "avg_r": 0, "pf": 0, "total_r": 0, "max_dd_r": 0}
    w, lsum = r[r > 0].sum(), -r[r < 0].sum()
    eq = r.cumsum()
    return {"n": int(len(r)), "win": round(float((r > 0).mean() * 100), 1),
            "avg_r": round(float(r.mean()), 3), "pf": round(float(w / lsum), 2) if lsum else 99,
            "total_r": round(float(r.sum()), 1),
            "max_dd_r": round(float((eq.cummax() - eq).max()), 1)}
