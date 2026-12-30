"""Produce data/report.json (backtest results shown in the app's Backtest tab).

python -m tk.report          (uses cached research data; add --fresh to re-download)
"""
import datetime as dt
import json
import sys

import numpy as np
import pandas as pd

from .backtest import stats
from .core import DATA_DIR, UNIVERSE
from .data import cached
from .strategies import CORE, MIDDAY, SESSIONS, core_signals, midday_signals, nifty_ret5
from . import swing

RCOL = "r_A_1.5_1"    # session 1: SL 1.5 ATR, T2 = 1.5R, stop to entry once 1R (T1) is reached
RCOL2 = "r_A_2_0"     # session 2: SL 1.5 ATR, target 2R

# Findings from tk/research_h1.py + tk/regime.py (Yahoo hourly bars, 99 stocks,
# Jan-2024 -> Dec-2026, 47,745 stock-days, costs 0.12% per round trip)
LONG_HORIZON = {
    "data": "3 years of hourly bars, 99 NSE stocks (Jan 2024 - Dec 2026), 47,745 stock-days",
    "findings": [
        "Plain first-hour breakout/momentum LOSES after costs in every half-year (avg -0.04R); "
        "entry quality and market regime decide the result.",
        "Chasing after NIFTY already ran > 1% in 5 days in the trade direction lost in 6 of 6 half-years "
        "-> now filtered out.",
        "Trading while NIFTY is flat (< 0.1% from open) lost -> NIFTY must be moving the trade's way.",
        "Stocks extended above their 20-day average (for buys) did worse in 6 of 6 half-years "
        "-> kept as the 'fresh move' grade point.",
        "Midday (11:00-14:00) breakouts and VWAP-reversions lose after costs; only strong trend-day "
        "continuation stayed positive -> Session 2 rule.",
        "Optimised rule combos that looked best on 2024-25 failed on 2025-26 (overfitting) - so only "
        "filters that held in every period were adopted.",
    ],
}


def _curve(dates, r):
    s = pd.Series(np.asarray(r, float), index=pd.to_datetime(dates)).groupby(level=0).sum().sort_index()
    return [{"d": str(k.date()), "r": round(float(v), 2), "eq": round(float(e), 2)}
            for k, v, e in zip(s.index, s.values, s.cumsum().values)]


def intraday_report(cands, nifty_d1=None):
    cands = cands.copy()
    if nifty_d1 is not None:
        cands["n_ret5"] = pd.to_datetime(cands["date"]).map(nifty_ret5(nifty_d1))
    t = core_signals(cands)
    t = t[t[RCOL].notna()].copy()
    t["d"] = pd.to_datetime(t["date"])
    days = sorted(t["d"].unique())
    cut = days[int(len(days) * 0.67)]
    out = {"rule": CORE, "period": [str(days[0].date()), str(days[-1].date())],
           "split": str(pd.Timestamp(cut).date()), "days": len(days), "grades": {}}
    for mp, name in [(5, "A+"), (4, "A and above"), (3, "B and above"), (0, "All core")]:
        g = t[t["points"] >= mp]
        out["grades"][name] = {"all": stats(g[RCOL]), "train": stats(g[g.d < cut][RCOL]),
                               "test": stats(g[g.d >= cut][RCOL]),
                               "per_day": round(len(g) / len(days), 1)}
    a = t[t["points"] >= CORE["min_points"]].sort_values("time")
    out["curve"] = _curve(a["d"], a[RCOL])
    dd = a.groupby("d")[RCOL].sum()
    out["day_stats"] = {"green_days": int((dd > 0).sum()), "red_days": int((dd <= 0).sum()),
                        "best": round(float(dd.max()), 1), "worst": round(float(dd.min()), 1)}
    out["by_setup"] = {k: stats(g[RCOL]) for k, g in a.groupby("strat")}
    out["by_side"] = {("BUY" if k == 1 else "SELL"): stats(g[RCOL]) for k, g in a.groupby("side")}
    last = a.tail(60)
    out["recent"] = [{"time": str(r.time)[:16], "sym": r.sym, "side": "BUY" if r.side == 1 else "SELL",
                      "setup": r.strat, "grade": r.grade, "entry": round(float(r.entry), 2),
                      "sl": round(float(r.sl), 2), "r": round(float(rv), 2)}
                     for r, rv in zip(last.itertuples(), last[RCOL])][::-1]
    # ---- the two trading sessions
    m = midday_signals(cands)
    m = m[m[RCOL2].notna()].copy()
    m["d"] = pd.to_datetime(m["date"])
    sess = {}
    for sid, g, col in [("S1", a, RCOL), ("S2", m, RCOL2)]:
        dd = g.groupby("d")[col].sum()
        sess[sid] = {"all": stats(g[col]), "train": stats(g[g.d < cut][col]),
                     "test": stats(g[g.d >= cut][col]), "per_day": round(len(g) / len(days), 1),
                     "green_days": int((dd > 0).sum()), "red_days": int((dd <= 0).sum())}
    both = pd.concat([a[["d", "time", RCOL]].rename(columns={RCOL: "R"}),
                      m[["d", "time", RCOL2]].rename(columns={RCOL2: "R"})]).sort_values("time")
    sess["combined"] = {"all": stats(both["R"]), "per_day": round(len(both) / len(days), 1)}
    out["sessions"] = sess
    out["sessions_meta"] = SESSIONS
    out["midday_rule"] = MIDDAY
    out["curve_s2"] = _curve(m["d"], m[RCOL2]) if len(m) else []
    out["recent_s2"] = [{"time": str(r.time)[:16], "sym": r.sym, "side": "BUY" if r.side == 1 else "SELL",
                         "setup": r.strat, "grade": r.grade, "entry": round(float(r.entry), 2),
                         "sl": round(float(r.sl), 2), "r": round(float(getattr(r, RCOL2)), 2)}
                        for r in m.sort_values("time").tail(40).itertuples()][::-1]
    out["long_horizon"] = LONG_HORIZON
    return out


def swing_report(d1):
    syms = [s for s in UNIVERSE if s in d1]
    t = swing.backtest(d1, syms)
    t["d"] = pd.to_datetime(t["entry_date"]).dt.tz_localize(None)
    out = {"rules": swing.SWING, "setups": {}}
    for st, g in t.groupby("strat"):
        tr, te = g[g.d < "2023-01-01"], g[g.d >= "2023-01-01"]
        out["setups"][st] = {"all": stats(g.R), "train": stats(tr.R), "test": stats(te.R),
                             "avg_ret_pct": round(float(g.ret_pct.mean()), 2),
                             "avg_days": round(float(g.days.mean()), 1),
                             "by_year": {int(y): stats(gg.R) for y, gg in g.groupby(g.d.dt.year)}}
    t = t.sort_values("d")
    out["curve"] = _curve(t["d"].dt.date, t["R"])
    out["period"] = [str(t.d.min().date()), str(t.d.max().date())]
    out["recent"] = [{"sym": r.sym, "setup": r.strat, "entry_date": str(r.d.date()),
                      "exit_date": str(pd.Timestamp(r.exit_date).date()), "entry": round(r.entry, 2),
                      "exit": round(r.exit, 2), "ret_pct": round(r.ret_pct, 2), "days": r.days, "why": r.why}
                     for r in t.tail(40).itertuples()][::-1]
    return out


def build(fresh=False):
    if fresh:
        from .research import build as rb
        cands, _ = rb(max_age_h=0)
    else:
        cands = pd.read_pickle(f"{DATA_DIR}/cands.pkl")
    d1 = cached("d1_10y", UNIVERSE + ["NIFTY", "BANKNIFTY"], "1d", "10y", 24 * 7)
    rep = {"generated": dt.datetime.now().isoformat(timespec="seconds"),
           "intraday": intraday_report(cands, d1.get("NIFTY")), "swing": swing_report(d1)}
    with open(f"{DATA_DIR}/report.json", "w") as f:
        json.dump(rep, f, indent=1, default=str)
    return rep


if __name__ == "__main__":
    r = build("--fresh" in sys.argv)
    i = r["intraday"]
    print("INTRADAY", i["period"], "split", i["split"])
    for k, v in i["grades"].items():
        print(f"  {k:12} train {v['train']}\n  {'':12} test  {v['test']}  /day {v['per_day']}")
    print("  days", i["day_stats"], "setups", i["by_setup"], "\n  sides", i["by_side"])
    for k, v in i["sessions"].items():
        print("SESSION", k, v)
    for k, v in r["swing"]["setups"].items():
        print("SWING", k, "train", v["train"], "\n      test", v["test"], v["avg_ret_pct"], v["avg_days"])
