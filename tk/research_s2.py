"""Session-2 (11:00-14:00) research: trend-day continuation triggers on 60d 5m data."""
import datetime as dt
import pickle

import numpy as np
import pandas as pd

from .backtest import simulate
from .core import DATA_DIR, UNIVERSE
from .research import build_frames


def tc_triggers(df, fo_min, vw_min, nfo_min, start=dt.time(11, 0), last=dt.time(13, 55), kind="HOD"):
    c, h, l = df["close"], df["high"], df["low"]
    same = df["date"] == df["date"].shift()
    win = (df["tod"] >= start) & (df["tod"] <= last) & same
    prev_hi, prev_lo = df["dhigh"].shift(), df["dlow"].shift()
    vw = (c / df["vwap"] - 1) * 100
    rows = []
    for side in (1, -1):
        fo = df["from_open"] * side
        nfo = df["n_from_open"] * side
        if kind == "HOD":
            brk = (c > prev_hi) if side == 1 else (c < prev_lo)
        else:  # pullback to EMA21 then resume (VWAP-trend continuation)
            touch = (l.rolling(3).min() <= df["ema21"] * 1.001) if side == 1 else (h.rolling(3).max() >= df["ema21"] * 0.999)
            brk = touch & ((c > h.shift()) if side == 1 else (c < l.shift()))
        m = win & brk & (fo > fo_min) & (vw * side > vw_min) & (nfo > nfo_min)
        if m.any():
            r = df.loc[m].copy()
            r["side"] = side
            r["stop"] = (l.rolling(6).min() if side == 1 else h.rolling(6).max())[m]
            rows.append(r)
    if not rows:
        return pd.DataFrame()
    t = pd.concat(rows)
    t["time"] = t.index
    t = t.sort_values("time").drop_duplicates(["date", "side"], keep="first")
    t["strat"] = "TC"
    return t[(t["close"] - t["stop"]) * t["side"] > 0]


def s(r):
    r = pd.Series(r).dropna()
    if not len(r):
        return "n=0"
    l = -r[r <= 0].sum()
    return f"n={len(r):4d} avg={r.mean():+.3f} win={(r > 0).mean() * 100:4.1f}% pf={r[r > 0].sum() / l if l else 99:.2f}"


def main():
    m5 = pickle.load(open(f"{DATA_DIR}/m5_60d.pkl", "rb"))
    d1 = pickle.load(open(f"{DATA_DIR}/d1_3y.pkl", "rb"))
    m5 = m5["data"] if isinstance(m5, dict) and "data" in m5 else m5
    d1 = d1["data"] if isinstance(d1, dict) and "data" in d1 else d1
    frames = build_frames(m5, d1, [x for x in UNIVERSE if x in m5])
    res = []
    for kind in ("HOD", "PB"):
        for fo_min in (0.75, 1.0, 1.5, 2.0):
            for vw_min in (0.0, 0.5):
                for nfo_min in (0.1, 0.3):
                    parts = []
                    for sym, f in frames.items():
                        t = tc_triggers(f, fo_min, vw_min, nfo_min, kind=kind)
                        if len(t):
                            t["sym"] = sym
                            parts.append(t)
                    c = pd.concat(parts)
                    c.index = c["sym"] + "|TC|" + c["side"].astype(str) + "|" + c["time"].astype(str)
                    sim = simulate(c, frames, targets=[1.5, 2.0, 99.0], be_levels=[0.0], stops=["S", "A"])
                    days = sorted(sim["date"].unique())
                    mid = days[len(days) // 2]
                    for col in [x for x in sim.columns if x.startswith("r_")]:
                        a, b = sim.loc[sim["date"] < mid, col], sim.loc[sim["date"] >= mid, col]
                        res.append(dict(kind=kind, fo=fo_min, vw=vw_min, nfo=nfo_min, col=col, n=len(sim),
                                        avg=sim[col].mean(), h1=a.mean(), h2=b.mean(),
                                        win=(sim[col] > 0).mean(), perday=len(sim) / len(days)))
    R = pd.DataFrame(res)
    R["minh"] = R[["h1", "h2"]].min(axis=1)
    pd.set_option("display.width", 200)
    print(R.sort_values("minh", ascending=False).head(25).round(3).to_string(index=False))
    R.to_pickle(f"{DATA_DIR}/s2_grid.pkl")


if __name__ == "__main__":
    main()
