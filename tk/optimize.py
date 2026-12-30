"""Walk-forward optimizer: picks filters + exits per setup that held up across time folds.

Selection uses only the training days; the latest days are kept as an unseen test.
Writes data/params.json (used live) and data/report.json (shown in the UI).
"""
import datetime as dt
import itertools
import json
import os

import numpy as np
import pandas as pd

from .backtest import BE, STOPS, TARGETS, stats
from .core import DATA_DIR
from .strategies import STRATEGIES

TIME_CUTS = ["10:00", "10:30", "11:30", "13:00", "14:30"]
GRID = {
    "nifty": [False, True],          # trade only with NIFTY's direction since open
    "dtrend": [None, 1, -1],         # daily trend with (1) / against (-1) the trade
    "last": TIME_CUTS,               # last signal candle start
    "rvol": [0.0, 1.2, 2.0],         # relative volume of the signal candle
    "rs": [False, True],             # stock stronger than NIFTY in trade direction
    "minrisk": [0.0, 0.6],           # minimum stop distance in % (cost drag)
    "adx": [0, 25],
}
MIN_TRADES_PER_DAY = 0.6


def masks(c):
    tod = c["time"].dt.strftime("%H:%M").values
    m = {}
    m["nifty"] = {False: np.ones(len(c), bool), True: (c["a_nifty"] > 0).values}
    m["dtrend"] = {None: np.ones(len(c), bool), 1: (c["a_dtrend"] > 0).values,
                   -1: (c["a_dtrend"] < 0).values}
    m["last"] = {t: tod <= t for t in TIME_CUTS}
    m["rvol"] = {v: (c["rvol"] >= v).values for v in GRID["rvol"]}
    m["rs"] = {False: np.ones(len(c), bool), True: (c["a_rs"] > 0).values}
    m["adx"] = {v: (c["adx"] >= v).values for v in GRID["adx"]}
    return m


def search(c, folds, min_n):
    """Return a ranked DataFrame of (strategy, filters, exit) combos over the given folds."""
    rows = []
    keys = list(GRID)
    fold_ids = c["fold"].values
    for strat in STRATEGIES:
        cs = c[c["strat"] == strat]
        if cs.empty:
            continue
        mk = masks(cs)
        fid = cs["fold"].values
        exits = [(s, t, b) for s in STOPS for t in TARGETS for b in BE]
        R = {e: cs[f"r_{e[0]}_{e[1]:g}_{e[2]:g}"].values for e in exits}
        RP = {s: cs[f"riskpct_{s}"].values for s in STOPS}
        for combo in itertools.product(*[GRID[k] for k in keys]):
            f = dict(zip(keys, combo))
            base = np.ones(len(cs), bool)
            for k in keys:
                if k != "minrisk":
                    base &= mk[k][f[k]]
            if base.sum() < min_n:
                continue
            for e in exits:
                m = base & (RP[e[0]] >= f["minrisk"])
                n = int(m.sum())
                if n < min_n:
                    continue
                r = R[e][m]
                fm = [r[fid[m] == k].mean() if (fid[m] == k).sum() >= 10 else -9 for k in folds]
                rows.append({"strat": strat, **f, "stop": e[0], "target": e[1], "be": e[2],
                             "n": n, "avg": r.mean(), "min_fold": min(fm),
                             "t": r.mean() / (r.std() + 1e-9) * np.sqrt(n)})
    df = pd.DataFrame(rows)
    return df.sort_values(["strat", "t"], ascending=[True, False])


def pick(ranked, per_strat=1):
    ok = ranked[(ranked["min_fold"] > 0) & (ranked["avg"] > 0.05)]
    return ok.groupby("strat").head(per_strat)


def apply_rule(c, rule):
    m = np.ones(len(c), bool)
    m &= (c["strat"] == rule["strat"]).values
    if rule["nifty"]:
        m &= (c["a_nifty"] > 0).values
    if rule["dtrend"] == 1:
        m &= (c["a_dtrend"] > 0).values
    elif rule["dtrend"] == -1:
        m &= (c["a_dtrend"] < 0).values
    m &= (c["time"].dt.strftime("%H:%M") <= rule["last"]).values
    m &= (c["rvol"] >= rule["rvol"]).values
    if rule["rs"]:
        m &= (c["a_rs"] > 0).values
    m &= (c["adx"] >= rule["adx"]).values
    m &= (c[f"riskpct_{rule['stop']}"] >= rule["minrisk"]).values
    col = f"r_{rule['stop']}_{rule['target']:g}_{rule['be']:g}"
    out = c[m].copy()
    out["R"] = out[col]
    return out


def _clean(rule):
    keep = ["strat", "nifty", "dtrend", "last", "rvol", "rs", "minrisk", "adx", "stop",
            "target", "be"]
    r = {k: rule[k] for k in keep}
    r["dtrend"] = None if pd.isna(r["dtrend"]) else int(r["dtrend"])
    for k in ("rvol", "minrisk", "target", "be"):
        r[k] = float(r[k])
    r["adx"] = int(r["adx"])
    r["nifty"], r["rs"] = bool(r["nifty"]), bool(r["rs"])
    return r


def run(cands=None, test_days=19, fold_days=20, verbose=True):
    c = cands if cands is not None else pd.read_pickle(os.path.join(DATA_DIR, "cands.pkl"))
    today = dt.date.today()
    c = c[c["date"] < today].copy()
    days = sorted(c["date"].unique())
    train_days, test = days[:-test_days], days[-test_days:]
    c["fold"] = -1
    for k in range(0, len(train_days), fold_days):
        chunk = set(train_days[k:k + fold_days])
        c.loc[c["date"].isin(chunk), "fold"] = k // fold_days
    folds = sorted(c.loc[c["fold"] >= 0, "fold"].unique())
    # merge a trailing short fold into the previous one
    if len(folds) > 1 and (c["fold"] == folds[-1]).groupby(c["date"]).any().sum() < fold_days // 2:
        c.loc[c["fold"] == folds[-1], "fold"] = folds[-2]
        folds = folds[:-1]
    tr = c[c["fold"] >= 0]
    ranked = search(tr, folds, int(MIN_TRADES_PER_DAY * len(train_days)))
    chosen = pick(ranked)
    report = {"generated": dt.datetime.now().isoformat(timespec="seconds"),
              "train": [str(train_days[0]), str(train_days[-1]), len(train_days)],
              "test": [str(test[0]), str(test[-1]), len(test)], "rules": []}
    te = c[c["date"].isin(set(test))]
    all_test = []
    for _, rule in chosen.iterrows():
        rr = _clean(rule)
        a, b = apply_rule(tr, rr), apply_rule(te, rr)
        all_test.append(b)
        report["rules"].append({"rule": rr, "train": stats(a["R"]), "test": stats(b["R"])})
        if verbose:
            print(rr)
            print("   train", stats(a["R"]))
            print("   test ", stats(b["R"]))
    if all_test:
        comb = pd.concat(all_test).sort_values("time")
        report["test_all"] = stats(comb["R"])
        if verbose:
            print("ALL TEST", report["test_all"])
    return report, ranked, c


if __name__ == "__main__":
    rep, ranked, _ = run()
    ranked.to_pickle(os.path.join(DATA_DIR, "ranked.pkl"))
    with open(os.path.join(DATA_DIR, "report_wf.json"), "w") as f:
        json.dump(rep, f, indent=1, default=str)
