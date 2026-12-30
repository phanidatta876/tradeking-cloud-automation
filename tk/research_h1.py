"""3-year intraday research on hourly NSE bars (Yahoo, Dec-2023 onwards).

Builds one row per stock-day with features known at 10:15 IST (end of the first
hour) and simulates trades entered at the 10:15 open, managed on hourly
high/low with the stop checked first (conservative), squared off at 15:15.

    python -m tk.research_h1          # build panel + print research tables
"""
import itertools
import json
import os
import pickle

import numpy as np
import pandas as pd

from .core import DATA_DIR

COST = 0.0012          # brokerage + STT + charges + slippage per round trip (fraction of price)
SPLIT = "2025-07-01"   # walk-forward: train before, test after
PANEL = os.path.join(DATA_DIR, "h1_panel.pkl")


def _day_matrix(df):
    """Pivot hourly bars into per-day arrays of 7 bars (09:15 ... 15:15)."""
    df = df[~df.index.duplicated(keep="last")].copy()
    df = df[df.index.minute == 15]
    df["d"] = df.index.date
    df["k"] = df.index.hour - 9
    df = df[(df["k"] >= 0) & (df["k"] <= 6)]
    full = df.groupby("d")["k"].nunique()
    days = full[full == 7].index
    df = df[df["d"].isin(days)]
    out = {}
    for f in ("open", "high", "low", "close", "volume"):
        out[f] = df.pivot(index="d", columns="k", values=f).sort_index()
    return out


def build_panel(h1):
    idx = _day_matrix(h1["NIFTY"])
    n = pd.DataFrame({"n_o": idx["open"][0], "n_c0": idx["close"][0], "n_c": idx["close"][6],
                      "n_o6": idx["open"][6]})
    n["n_pc"] = n["n_c"].shift(1)
    n["n_gap"] = n["n_o"] / n["n_pc"] - 1
    n["n_r1"] = n["n_c0"] / n["n_o"] - 1
    n["n_r1pc"] = n["n_c0"] / n["n_pc"] - 1
    n["n_rest"] = n["n_o6"] / n["n_c0"] - 1          # NIFTY 10:15 -> 15:15 (for analysis only)
    n["n_tr20"] = n["n_pc"] / n["n_c"].rolling(20).mean().shift(1) - 1
    n["n_ret5"] = n["n_pc"] / n["n_c"].shift(6) - 1
    rows = []
    for sym, df in h1.items():
        if sym.startswith("_") or sym in ("NIFTY", "BANKNIFTY") or df is None or len(df) < 500:
            continue
        m = _day_matrix(df)
        O, H, L, C, V = (m[f].values for f in ("open", "high", "low", "close", "volume"))
        d = pd.DataFrame(index=m["open"].index)
        dh, dl, dc = H.max(1), L.min(1), C[:, 6]
        d["pc"] = pd.Series(dc, index=d.index).shift(1)
        d["o0"], d["h0"], d["l0"], d["c0"], d["v0"] = O[:, 0], H[:, 0], L[:, 0], C[:, 0], V[:, 0]
        d["gap"] = d["o0"] / d["pc"] - 1
        d["r1"] = d["c0"] / d["o0"] - 1
        d["r1pc"] = d["c0"] / d["pc"] - 1
        rng = pd.Series((dh - dl) / dc, index=d.index)
        d["atr"] = rng.rolling(14).mean().shift(1)
        d["rng1"] = (d["h0"] - d["l0"]) / d["c0"] / d["atr"]
        d["pos1"] = (d["c0"] - d["l0"]) / (d["h0"] - d["l0"]).replace(0, np.nan)
        d["vrel"] = d["v0"] / d["v0"].rolling(20).mean().shift(1)
        cs = pd.Series(dc, index=d.index)
        d["tr20"] = d["pc"] / cs.rolling(20).mean().shift(1) - 1
        d["ret5"] = d["pc"] / cs.shift(6) - 1
        d["ret20"] = d["pc"] / cs.shift(21) - 1
        d["sym"] = sym
        # arrays for the simulator (bars 1..6 after the decision point)
        for k in range(7):
            d[f"O{k}"], d[f"H{k}"], d[f"L{k}"] = O[:, k], H[:, k], L[:, k]
        rows.append(d)
    p = pd.concat(rows)
    p = p.join(n, how="left")
    p["rel"] = p["r1pc"] - p["n_r1pc"]
    p.index.name = "date"
    p = p.reset_index()
    p = p.dropna(subset=["pc", "atr", "vrel", "tr20", "n_gap", "ret20"])
    p["xrank"] = p.groupby("date")["rel"].rank(pct=True)
    p["dow"] = pd.to_datetime(p["date"]).dt.dayofweek
    return p


def simulate(p, side, stop="l0", stop_atr=0.5, target_r=None):
    """Vector-ish simulator. side: +1/-1 array. Returns R and pct after costs."""
    O = p[[f"O{k}" for k in range(7)]].values
    H = p[[f"H{k}" for k in range(7)]].values
    L = p[[f"L{k}" for k in range(7)]].values
    side = np.asarray(side, float)
    e = O[:, 1]
    if stop == "l0":
        s = np.where(side > 0, p["l0"].values, p["h0"].values)
    elif stop == "mid":
        s = (p["l0"].values + p["h0"].values) / 2
    else:
        s = e - side * stop_atr * p["atr"].values * e
    risk = (e - s) * side
    ok = risk > e * 0.002
    risk = np.where(ok, risk, np.nan)
    tgt = e + side * target_r * risk if target_r else np.full(len(e), np.nan)
    ex = O[:, 6].copy()                       # 15:15 square-off
    done = np.zeros(len(e), bool)
    for k in range(1, 6):
        hit_s = ~done & (((side > 0) & (L[:, k] <= s)) | ((side < 0) & (H[:, k] >= s)))
        ex[hit_s] = s[hit_s]
        done |= hit_s
        if target_r:
            hit_t = ~done & (((side > 0) & (H[:, k] >= tgt)) | ((side < 0) & (L[:, k] <= tgt)))
            ex[hit_t] = tgt[hit_t]
            done |= hit_t
    gross = (ex - e) * side
    r = (gross - COST * e) / risk
    pct = gross / e - COST
    return r, pct, ok


def stats(r, dates=None):
    r = pd.Series(r).dropna()
    if not len(r):
        return dict(n=0)
    w, l = r[r > 0].sum(), -r[r <= 0].sum()
    out = dict(n=int(len(r)), avg=round(r.mean(), 3), win=round((r > 0).mean() * 100, 1),
               pf=round(w / l, 2) if l else 99.0, tot=round(r.sum(), 1))
    return out


def evaluate(p, mask, side, **kw):
    q = p[mask]
    sd = np.asarray(side)[np.asarray(mask)]
    r, pct, ok = simulate(q, sd, **kw)
    q = q.assign(R=r, pct=pct)
    q = q[ok]
    tr, te = q[q["date"] < pd.Timestamp(SPLIT).date()], q[q["date"] >= pd.Timestamp(SPLIT).date()]
    return q, stats(tr["R"]), stats(te["R"])


def main():
    if os.path.exists(PANEL) and os.path.getmtime(PANEL) > os.path.getmtime(os.path.join(DATA_DIR, "h1_3y.pkl")):
        p = pd.read_pickle(PANEL)
    else:
        h1 = pickle.load(open(os.path.join(DATA_DIR, "h1_3y.pkl"), "rb"))
        p = build_panel(h1)
        p.to_pickle(PANEL)
    print(f"panel: {len(p):,} stock-days, {p['sym'].nunique()} stocks, {p['date'].min()} -> {p['date'].max()}")

    # ---- 1. how does the rest of the day follow the first hour?
    mom = np.sign(p["r1pc"].values)
    print("\n== baseline: trade in the direction of the first hour (vs prev close), stop at first-hour extreme, exit 15:15")
    for nm, m in [("all", np.ones(len(p), bool)),
                  ("rel>0.5% & NIFTY same dir", (np.abs(p["rel"]) > 0.005) & (np.sign(p["n_r1pc"]) == mom)),
                  ("xrank top/bottom 5%", (p["xrank"] > 0.95) | (p["xrank"] < 0.05))]:
        for sd_name, sd in [("MOM", mom), ("REV", -mom)]:
            _, a, b = evaluate(p, m, sd, stop="l0")
            print(f"  {nm:28s} {sd_name}  train {a}  test {b}")

    # ---- 2. grid search on train, report test
    res = []
    grid = dict(
        side=["MOM", "REV"],
        rel=[0.0, 0.005, 0.01, 0.02],
        nalign=[0, 1],
        vrel=[0, 1.5, 2.5],
        gapc=["any", "with", "against", "small"],
        pos=[0, 1],
        trend=[0, 1],
        rng=["any", "lo", "hi"],
        stop=["l0", "atr"],
        tgt=[None, 2.0, 3.0],
    )
    keys = list(grid)
    P = p
    sgn = np.sign(P["rel"].values)
    for combo in itertools.product(*grid.values()):
        g = dict(zip(keys, combo))
        sd = sgn if g["side"] == "MOM" else -sgn
        m = np.abs(P["rel"].values) > g["rel"]
        if g["nalign"]:
            m &= np.sign(P["n_r1pc"].values) == sd
        if g["vrel"]:
            m &= P["vrel"].values > g["vrel"]
        gap_dir = np.sign(P["gap"].values) * sd
        if g["gapc"] == "with":
            m &= gap_dir > 0
        elif g["gapc"] == "against":
            m &= gap_dir < 0
        elif g["gapc"] == "small":
            m &= np.abs(P["gap"].values) < 0.004
        if g["pos"]:
            m &= np.where(sd > 0, P["pos1"].values > 0.7, P["pos1"].values < 0.3)
        if g["trend"]:
            m &= np.sign(P["tr20"].values) == sd
        if g["rng"] == "lo":
            m &= P["rng1"].values < 0.5
        elif g["rng"] == "hi":
            m &= P["rng1"].values > 0.8
        if m.sum() < 150:
            continue
        q, a, b = evaluate(P, m, sd, stop=g["stop"], stop_atr=0.5, target_r=g["tgt"])
        if a.get("n", 0) < 100:
            continue
        days_tr = q[q["date"] < pd.Timestamp(SPLIT).date()]["date"].nunique()
        res.append(dict(**g, tr_n=a["n"], tr_avg=a["avg"], tr_pf=a["pf"], tr_win=a["win"],
                        te_n=b.get("n", 0), te_avg=b.get("avg"), te_pf=b.get("pf"), te_win=b.get("win"),
                        per_day=round(a["n"] / max(days_tr, 1), 2)))
    R = pd.DataFrame(res)
    R.to_pickle(os.path.join(DATA_DIR, "h1_grid.pkl"))
    print(f"\n== grid: {len(R)} rule combos evaluated")
    top = R[R["tr_n"] >= 200].sort_values("tr_avg", ascending=False).head(25)
    pd.set_option("display.width", 250)
    print("top 25 by TRAIN avg R (n>=200), with their unseen TEST result:")
    print(top.to_string(index=False))
    corr = R[R["tr_n"] >= 200][["tr_avg", "te_avg"]].corr().iloc[0, 1]
    print(f"\ntrain-vs-test correlation of avg R across rules: {corr:.2f}")


if __name__ == "__main__":
    main()
