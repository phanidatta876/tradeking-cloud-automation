"""Regime analysis: which conditions make the morning momentum trade lose?"""
import numpy as np
import pandas as pd

from .core import DATA_DIR
from .strategies import core_signals

RCOL = "r_A_3_0"


def s(r):
    r = pd.Series(r).dropna()
    if not len(r):
        return "n=0"
    l = -r[r <= 0].sum()
    return f"n={len(r):5d} avg={r.mean():+.3f} win={(r > 0).mean() * 100:4.1f}% pf={r[r > 0].sum() / l if l else 99:.2f}"


def five_min():
    c = pd.read_pickle(f"{DATA_DIR}/cands.pkl")
    t = core_signals(c)
    t["R"] = t[RCOL]
    t["a_nfo"] = t["n_from_open"] * t["side"]
    t["a_gap2"] = t["gap"] * t["side"]
    t["a_ntr"] = t["n_trend"] * t["side"] if "n_trend" in t else np.nan
    print(f"\n#### 60-day 5m CORE signals ({t['date'].min()} -> {t['date'].max()})  all: {s(t['R'])}")
    for g in ["A+", "A", "B", "C"]:
        print(f"  grade {g:2s} {s(t.loc[t['grade'] == g, 'R'])}")
    A = t[t["points"] >= 4]
    print(f"  grade A/A+: {s(A['R'])}")
    for col, bins in [("a_nfo", [-9, 0.1, 0.2, 0.3, 0.5, 9]), ("a_gap2", [-9, -0.5, 0, 0.5, 9]),
                      ("a_ntr", [-99, 0, 99]), ("rs", [-99, 0, 99]), ("rvol", [0, 1, 2, 3, 99]),
                      ("datr_pct", [0, 1.5, 2, 3, 99]), ("riskpct_live", [0, 0.4, 0.6, 0.9, 9])]:
        if col not in A or A[col].isna().all():
            continue
        print(f"  -- {col}")
        for (lo, hi) in zip(bins[:-1], bins[1:]):
            m = (A[col] > lo) & (A[col] <= hi)
            print(f"     ({lo:5},{hi:5}] {s(A.loc[m, 'R'])}")
    print("  -- side");   [print(f"     {k:+d} {s(A.loc[A['side'] == k, 'R'])}") for k in (1, -1)]
    print("  -- time");   [print(f"     {k} {s(g['R'])}") for k, g in A.groupby(A["tod"].astype(str).str[:5])]
    # day-level: how many A signals fired that day, and NIFTY day result
    day = A.groupby("date").agg(n=("R", "size"), R=("R", "sum"), first=("R", lambda x: x.iloc[0]))
    print(f"  days={len(day)}  red days={(day['R'] < 0).mean() * 100:.0f}%")
    A = A.sort_values("time")
    A["k"] = A.groupby("date").cumcount()
    for k in range(4):
        print(f"     signal #{k + 1} of the day: {s(A.loc[A['k'] == k, 'R'])}")
    print(f"     signal #5+ of the day: {s(A.loc[A['k'] >= 4, 'R'])}")
    # direction-balance: days where both BUY and SELL A-signals fire (choppy)
    both = A.groupby("date")["side"].nunique()
    A["mixed"] = A["date"].map(both) > 1
    print(f"     mixed-direction days: {s(A.loc[A['mixed'], 'R'])} | one-direction: {s(A.loc[~A['mixed'], 'R'])}")
    return t


def hourly():
    p = pd.read_pickle(f"{DATA_DIR}/h1_panel.pkl")
    from .research_h1 import simulate
    p["half"] = pd.to_datetime(p["date"]).dt.year.astype(str) + "H" + ((pd.to_datetime(p["date"]).dt.month > 6) + 1).astype(str)
    sd = np.sign(p["rel"].values)
    base = (np.abs(p["rel"]) > 0.005) & (np.sign(p["n_r1pc"]) == sd) & (p["rng1"] > 0.5)
    r, _, ok = simulate(p, sd, stop="atr", stop_atr=0.5, target_r=3)
    p["R"] = np.where(ok, r, np.nan)
    p["side"] = sd
    q = p[base].copy()
    print(f"\n#### 3y hourly: first-hour momentum (rel>0.5%, NIFTY aligned)  {s(q['R'])}")
    print("  by half-year:", " | ".join(f"{h}: {q.loc[q['half'] == h, 'R'].mean():+.3f}" for h in sorted(q['half'].unique())))
    q["a_ngap"] = q["n_gap"] * q["side"]
    q["a_nr1"] = q["n_r1"] * q["side"]
    q["a_ntr"] = q["n_tr20"] * q["side"]
    q["a_nret5"] = q["n_ret5"] * q["side"]
    q["a_tr"] = q["tr20"] * q["side"]
    q["a_ret20"] = q["ret20"] * q["side"]
    q["a_gap"] = q["gap"] * q["side"]
    q["a_r1pc"] = q["r1pc"] * q["side"]
    q["atrp"] = q["atr"] * 100
    feats = {"a_nr1": [-1, .001, .002, .004, .007, 1], "a_ngap": [-1, -.003, 0, .003, 1],
             "a_ntr": [-1, -.02, 0, .02, 1], "a_nret5": [-1, -.01, 0, .01, 1],
             "a_tr": [-1, -.03, 0, .03, 1], "a_ret20": [-1, -.05, 0, .05, 1],
             "a_gap": [-1, -.005, 0, .005, .01, 1], "a_r1pc": [0, .01, .02, .03, 1],
             "vrel": [0, 1, 1.5, 2.5, 99], "rng1": [0, .8, 1.2, 99], "atrp": [0, 1.5, 2, 3, 99],
             "pos1": [-1, .3, .7, 2], "dow": [-1, 0, 1, 2, 3, 4], "side": [-2, 0, 2]}
    halves = sorted(q["half"].unique())
    for f, bins in feats.items():
        print(f"  -- {f}")
        for lo, hi in zip(bins[:-1], bins[1:]):
            m = (q[f] > lo) & (q[f] <= hi)
            hv = [q.loc[m & (q["half"] == h), "R"].mean() for h in halves]
            pos = sum(1 for v in hv if v > 0)
            print(f"     ({lo},{hi}] {s(q.loc[m, 'R'])}  +halves={pos}/{len(halves)}  " +
                  " ".join(f"{v:+.2f}" if v == v else "  nan" for v in hv))


if __name__ == "__main__":
    pd.set_option("display.width", 200)
    five_min()
    hourly()
