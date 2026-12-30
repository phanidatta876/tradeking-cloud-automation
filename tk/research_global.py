"""Do overnight global cues improve intraday signals?

Uses only information known before 09:15 IST on the trade date (prior US close, prior
VIX / crude / USD-INR / India VIX close, NIFTY gap at the open). Tests them on:
  * 3 years of hourly first-hour momentum trades (data/h1_panel.pkl), by half-year
  * the 60-day 5-minute Session-1 signals (data/cands.pkl, current CORE rule)
python -m tk.research_global
"""
import numpy as np
import pandas as pd

from .core import DATA_DIR
from .data import cached, yahoo_many

GLOBAL = {"SPX": "^GSPC", "NDX": "^IXIC", "VIX": "^VIX", "CRUDE": "BZ=F", "USDINR": "INR=X",
          "DXY": "DX-Y.NYB", "US10Y": "^TNX", "INVIX": "^INDIAVIX", "N225": "^N225", "HSI": "^HSI"}


def load_global(rng="3y"):
    path = f"{DATA_DIR}/global_{rng}.pkl"
    try:
        g = pd.read_pickle(path)
        if set(GLOBAL) <= set(g):
            return g
    except Exception:
        pass
    raw = yahoo_many(list(GLOBAL.values()), "1d", rng)
    g = {k: raw[v] for k, v in GLOBAL.items() if v in raw}
    pd.to_pickle(g, path)
    return g


def cue_table(g, dates):
    """One row per Indian trade date with cues known before 09:15 IST of that date."""
    dates = pd.DatetimeIndex(sorted(set(pd.to_datetime(dates))))
    out = pd.DataFrame(index=dates)
    for k, df in g.items():
        c = df["close"].copy()
        c.index = pd.DatetimeIndex(c.index.tz_localize(None) if c.index.tz else c.index).normalize()
        c = c[~c.index.duplicated(keep="last")]
        ret = c.pct_change() * 100
        # last bar strictly before the Indian date (US session of D-1 closes ~01:30 IST of D)
        out[f"{k}_ret"] = ret.reindex(dates, method=None).shift(0) * np.nan
        idx = c.index.searchsorted(dates, side="left") - 1
        ok = idx >= 0
        out.loc[ok, f"{k}_ret"] = ret.values[idx[ok]]
        out.loc[ok, f"{k}_lvl"] = c.values[idx[ok]]
        ma20 = c.rolling(20).mean()
        out.loc[ok, f"{k}_vs20"] = (c / ma20 - 1).values[idx[ok]] * 100
    return out


def s(r):
    r = pd.Series(r).dropna()
    if not len(r):
        return "n=0"
    l = -r[r <= 0].sum()
    return f"n={len(r):5d} avg={r.mean():+.3f} win={(r > 0).mean() * 100:4.1f}% pf={r[r > 0].sum() / l if l else 99:.2f}"


def by_feature(q, feats, halves_col="half"):
    halves = sorted(q[halves_col].unique())
    for f, bins in feats.items():
        print(f"  -- {f}")
        for lo, hi in zip(bins[:-1], bins[1:]):
            m = (q[f] > lo) & (q[f] <= hi)
            hv = [q.loc[m & (q[halves_col] == h), "R"].mean() for h in halves]
            pos = sum(1 for v in hv if v > 0)
            print(f"     ({lo:>6},{hi:>6}] {s(q.loc[m, 'R'])}  +halves={pos}/{len(halves)}  " +
                  " ".join(f"{v:+.2f}" if v == v else "  nan" for v in hv))


FEATS = {"a_spx": [-99, -1, -0.3, 0.3, 1, 99], "a_ndx": [-99, -1, -0.3, 0.3, 1, 99],
         "a_crude": [-99, -2, -0.5, 0.5, 2, 99], "a_inr": [-99, -0.3, -0.1, 0.1, 0.3, 99],
         "vix_chg": [-99, -5, 0, 5, 10, 99], "invix_vs20": [-99, -10, 0, 10, 99],
         "invix_lvl": [0, 12, 14, 16, 20, 99], "vix_lvl": [0, 15, 20, 25, 99],
         "a_gap_vs_spx": [-99, -0.5, 0, 0.5, 99], "agree": [-2, -0.5, 0.5, 2]}


def add_aligned(q, side):
    q["a_spx"] = q["SPX_ret"] * side
    q["a_ndx"] = q["NDX_ret"] * side
    q["a_crude"] = -q["CRUDE_ret"] * side          # crude down is good for India longs
    q["a_inr"] = -q["USDINR_ret"] * side           # rupee strengthening is good for longs
    q["vix_chg"] = q["VIX_ret"]
    q["invix_vs20"] = q["INVIX_vs20"]
    q["invix_lvl"] = q["INVIX_lvl"]
    q["vix_lvl"] = q["VIX_lvl"]
    # global bias score (same as the live engine's): sign agreement with the trade
    q["agree"] = np.sign(q["bias"]) * side
    return q


def bias_score(c):
    """Pre-open global bias in [-3, +3] (positive = supportive for Indian equities)."""
    b = (np.clip(c["SPX_ret"].fillna(0) / 0.75, -1, 1) +
         np.clip(-c["CRUDE_ret"].fillna(0) / 2.0, -1, 1) * 0.5 +
         np.clip(-c["USDINR_ret"].fillna(0) / 0.3, -1, 1) * 0.5 +
         np.clip(-c["VIX_ret"].fillna(0) / 8.0, -1, 1))
    return b.round(2)


def hourly(g):
    from .research_h1 import simulate
    p = pd.read_pickle(f"{DATA_DIR}/h1_panel.pkl")
    d = pd.to_datetime(p["date"])
    p["half"] = d.dt.year.astype(str) + "H" + ((d.dt.month > 6) + 1).astype(str)
    cues = cue_table(g, d)
    cues["bias"] = bias_score(cues)
    p = p.join(cues, on=d.values) if False else pd.concat([p.reset_index(drop=True),
                                                           cues.reindex(d.values).reset_index(drop=True)], axis=1)
    sd = np.sign(p["rel"].values)
    base = (np.abs(p["rel"]) > 0.005) & (np.sign(p["n_r1pc"]) == sd) & (p["rng1"] > 0.5)
    r, _, ok = simulate(p, sd, stop="atr", stop_atr=0.5, target_r=3)
    p["R"] = np.where(ok, r, np.nan)
    q = add_aligned(p[base].copy(), sd[base])
    q["a_gap_vs_spx"] = (q["n_gap"] * 100 - q["SPX_ret"] * 0.4) * sd[base]
    print(f"\n#### 3y hourly first-hour momentum (NIFTY aligned)  {s(q['R'])}")
    by_feature(q, FEATS)
    # day level: does the overnight US move predict NIFTY open->close?
    day = p.groupby("date").first()
    oc = (day["n_c"] / day["n_o"] - 1) * 100
    print("\n#### NIFTY open->close vs prior US session (day level)")
    for lo, hi in [(-99, -1), (-1, -0.3), (-0.3, 0.3), (0.3, 1), (1, 99)]:
        m = (day["SPX_ret"] > lo) & (day["SPX_ret"] <= hi)
        print(f"   SPX ({lo},{hi}] days={m.sum():4d}  NIFTY o->c avg {oc[m].mean():+.3f}%  up-days {(oc[m] > 0).mean() * 100:4.1f}%"
              f"  gap avg {day.loc[m, 'n_gap'].mean() * 100:+.2f}%")
    print("   corr(SPX_ret, NIFTY gap)", round(day["SPX_ret"].corr(day["n_gap"]), 3),
          " corr(SPX_ret, NIFTY o->c)", round(day["SPX_ret"].corr(oc), 3),
          " corr(bias, o->c)", round(day["bias"].corr(oc), 3))
    return q


def five_min(g):
    from .strategies import core_signals, midday_signals, nifty_ret5
    c = pd.read_pickle(f"{DATA_DIR}/cands.pkl")
    d1 = cached("d1_3y", ["NIFTY"], "1d", "3y", 24 * 30)
    c["n_ret5"] = pd.to_datetime(c["date"]).map(nifty_ret5(d1["NIFTY"]))
    cues = cue_table(g, pd.to_datetime(c["date"]))
    cues["bias"] = bias_score(cues)
    for name, t, col in [("S1 (current rule)", core_signals(c), "r_A_3_0"), ("S2", midday_signals(c), "r_A_2_0")]:
        t = t[t[col].notna()].copy()
        t["R"] = t[col]
        t = pd.concat([t.reset_index(drop=True), cues.reindex(pd.to_datetime(t["date"]).values).reset_index(drop=True)], axis=1)
        dd = pd.to_datetime(t["date"])
        t["half"] = np.where(dd < dd.min() + (dd.max() - dd.min()) / 2, "h1", "h2")
        t = add_aligned(t, t["side"].values)
        t["a_gap_vs_spx"] = (t["gap"] * 0 + t["n_from_open"] * 0) if False else 0
        print(f"\n#### 60-day 5m {name}  {s(t['R'])}")
        by_feature(t, {k: v for k, v in FEATS.items() if k != "a_gap_vs_spx"})


if __name__ == "__main__":
    pd.set_option("display.width", 200)
    g = load_global()
    hourly(g)
    five_min(g)
