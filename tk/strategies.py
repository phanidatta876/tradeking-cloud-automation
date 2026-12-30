"""Intraday strategy engine.

One causal feature frame per stock (5-minute bars, IST) feeds every setup. The same
functions run in the backtest and live, so live signals match what was tested.

Setups (all long and short):
  ORB   opening range (first 15 min) breakout, the first close beyond the range
  VWAP  trend pullback: stock trending with VWAP + EMA9>EMA21, dips to EMA21 and resumes
  ST    Supertrend(10,3) flip in the direction of EMA21 and VWAP
  PDB   previous-day high/low breakout (support/resistance)
Filters are scored and tuned by the optimizer (tk/optimize.py), see params.json.
"""
import datetime as dt

import numpy as np
import pandas as pd

from .core import IST, adx, atr, ema, rsi, supertrend, vwap_day

STRATEGIES = ["ORB", "VWAP", "ST", "PDB", "FADE", "MR"]
NAMES = {"ORB": "Opening Range Breakout", "VWAP": "VWAP Trend Pullback",
         "ST": "Supertrend + EMA Flip", "PDB": "Prev-Day High/Low Breakout",
         "FADE": "Failed Breakout Reversal", "MR": "VWAP Stretch Reversion"}
# when two setups fire on the same candle for the same stock and side, the earlier one in
# STRATEGIES wins - the same choice live, in replay, in the week review and in the backtest
SETUP_PRIORITY = {s: i for i, s in enumerate(STRATEGIES)}
FIRST_BAR = dt.time(9, 15)
OR_MIN = 15


def first_trigger(t, by):
    """The first trigger per group (by time; same-candle ties broken by SETUP_PRIORITY)."""
    p = t["strat"].map(SETUP_PRIORITY).fillna(len(STRATEGIES))
    return t.assign(_p=p).sort_values(["time", "_p"], kind="stable") \
        .drop_duplicates(by, keep="first").drop(columns="_p")


def daily_context(d1):
    """Per-date context known BEFORE that day's open (uses prior days only)."""
    d = d1.copy()
    d["atr"] = atr(d, 14)
    d["ema20"] = ema(d["close"], 20)
    d["ema50"] = ema(d["close"], 50)
    d["hi20"] = d["high"].rolling(20).max()
    d["lo20"] = d["low"].rolling(20).min()
    ctx = pd.DataFrame({
        "pdh": d["high"], "pdl": d["low"], "pdc": d["close"], "datr": d["atr"],
        "dtrend": np.sign(d["close"] - d["ema20"]) + np.sign(d["ema20"] - d["ema50"]),
        "hi20": d["hi20"], "lo20": d["lo20"],
    })
    ctx["ctx_date"] = pd.to_datetime(ctx.index.date)
    return ctx.reset_index(drop=True)


def attach_context(df, d1):
    """Join the last COMPLETED daily session strictly before each intraday date."""
    ctx = daily_context(d1).sort_values("ctx_date")
    left = pd.DataFrame({"date": pd.to_datetime(df["date"])}, index=df.index)
    left["_i"] = np.arange(len(left))
    days = left.drop_duplicates("date")[["date"]].sort_values("date")
    m = pd.merge_asof(days, ctx, left_on="date", right_on="ctx_date",
                      allow_exact_matches=False)
    m = m.drop(columns="ctx_date").set_index("date")
    out = m.reindex(left["date"].values)
    out.index = df.index
    return pd.concat([df, out], axis=1)


def prepare(m5, d1, nifty5=None):
    """Indicator frame for one stock. m5: 5m bars over several days, d1: daily bars."""
    df = m5.copy()
    df = df[~df.index.duplicated(keep="last")]
    df = df[(df.index.second == 0) & (df.index.minute % 5 == 0)]
    day = df.index.date
    df["date"] = day
    df["tod"] = df.index.time
    df["ema9"] = ema(df["close"], 9)
    df["ema21"] = ema(df["close"], 21)
    df["atr5"] = atr(df, 14)
    df["adx"] = adx(df, 14)
    st_dir, st_line = supertrend(df, 10, 3.0)
    df["st"], df["stl"] = st_dir, st_line
    g = df.groupby("date", sort=False)
    df["vwap"] = g.apply(vwap_day).reset_index(level=0, drop=True).reindex(df.index)
    df["dopen"] = g["open"].transform("first")
    df["dhigh"] = g["high"].cummax()
    df["dlow"] = g["low"].cummin()
    # relative volume vs the same 5-minute slot over the previous 10 sessions
    slot_avg = df.groupby("tod")["volume"].transform(
        lambda s: s.shift(1).rolling(10, min_periods=3).mean())
    df["rvol"] = (df["volume"] / slot_avg.replace(0, np.nan)).fillna(1.0)
    # opening range
    or_mask = df["tod"] < (dt.datetime.combine(dt.date.today(), FIRST_BAR)
                           + dt.timedelta(minutes=OR_MIN)).time()
    orh = df["high"].where(or_mask).groupby(df["date"]).transform("max")
    orl = df["low"].where(or_mask).groupby(df["date"]).transform("min")
    df["orh"], df["orl"] = orh, orl
    df = attach_context(df, d1)
    df["gap"] = (df["dopen"] / df["pdc"] - 1) * 100
    df["chg"] = (df["close"] / df["pdc"] - 1) * 100
    df["from_open"] = (df["close"] / df["dopen"] - 1) * 100
    df["or_pct"] = (df["orh"] - df["orl"]) / df["close"] * 100
    df["datr_pct"] = df["datr"] / df["pdc"] * 100
    df["day_range_used"] = (df["dhigh"] - df["dlow"]) / df["datr"]
    if nifty5 is not None and len(nifty5):
        n = nifty5[~nifty5.index.duplicated(keep="last")]
        nopen = n.groupby(n.index.date)["open"].transform("first")
        nf = pd.DataFrame({"n_from_open": (n["close"] / nopen - 1) * 100,
                           "n_trend": np.sign(ema(n["close"], 9) - ema(n["close"], 21))},
                          index=n.index)
        df = df.join(nf, how="left")
        df[["n_from_open", "n_trend"]] = df[["n_from_open", "n_trend"]].ffill().fillna(0)
    else:
        df["n_from_open"], df["n_trend"] = 0.0, 0.0
    df["rs"] = df["from_open"] - df["n_from_open"]
    return df


def _first_cross(level, close, prev_close, date, up=True):
    if up:
        hit = (close > level) & (prev_close <= level)
    else:
        hit = (close < level) & (prev_close >= level)
    first_day = date != pd.Series(date).shift().values
    return hit & ~first_day


def triggers(df, start=dt.time(9, 30), last=dt.time(14, 30), setups=None):
    """All raw setup triggers as rows (bar = signal candle; entry at next bar open).

    Columns: time, strat, side (+1 buy / -1 sell), stop, plus features for scoring.
    """
    c, o, h, l = df["close"], df["open"], df["high"], df["low"]
    pc = c.shift()
    date = df["date"].values
    end = (pd.Series(df.index, index=df.index) + pd.Timedelta(minutes=5)).dt.time
    window = (end >= start) & (df["tod"] <= last)
    prev_date_same = pd.Series(date, index=df.index).shift() == pd.Series(date, index=df.index)
    lo3 = l.rolling(3).min()
    hi3 = h.rolling(3).max()
    rows = []

    def add(mask, strat, side, stop):
        if setups and strat not in setups:
            return
        m = mask & window & prev_date_same
        if m.any():
            r = df.loc[m].copy()
            r["strat"], r["side"], r["stop"] = strat, side, stop[m]
            rows.append(r)

    # ORB (opening range done after 15 min)
    or_done = end >= dt.time(9, 30)
    add(or_done & (c > df["orh"]) & (pc <= df["orh"]), "ORB", 1, df["orl"])
    add(or_done & (c < df["orl"]) & (pc >= df["orl"]), "ORB", -1, df["orh"])
    # VWAP trend pullback
    vw_up = df["vwap"] - df["vwap"].shift(6)
    up = (df["ema9"] > df["ema21"]) & (c > df["vwap"]) & (vw_up > 0)
    dn = (df["ema9"] < df["ema21"]) & (c < df["vwap"]) & (vw_up < 0)
    touch_up = (l.rolling(2).min() <= df["ema21"] * 1.001)
    touch_dn = (h.rolling(2).max() >= df["ema21"] * 0.999)
    add(up & touch_up & (c > df["ema9"]) & (c > o) & (end >= dt.time(9, 45)), "VWAP", 1, lo3)
    add(dn & touch_dn & (c < df["ema9"]) & (c < o) & (end >= dt.time(9, 45)), "VWAP", -1, hi3)
    # Supertrend flip with EMA21 + VWAP agreement
    flip_up = (df["st"] == 1) & (df["st"].shift() == -1)
    flip_dn = (df["st"] == -1) & (df["st"].shift() == 1)
    add(flip_up & (c > df["ema21"]) & (c > df["vwap"]), "ST", 1, df["stl"])
    add(flip_dn & (c < df["ema21"]) & (c < df["vwap"]), "ST", -1, df["stl"])
    # Previous-day high / low breakout
    add((c > df["pdh"]) & (pc <= df["pdh"]), "PDB", 1, lo3)
    add((c < df["pdl"]) & (pc >= df["pdl"]), "PDB", -1, hi3)
    # Failed opening-range breakout fade: poked beyond the range, closes back inside
    poked_up = df["dhigh"].shift() > df["orh"]
    poked_dn = df["dlow"].shift() < df["orl"]
    add(or_done & poked_up & (pc > df["orh"]) & (c < df["orh"]) & (c < o), "FADE", -1,
        df["dhigh"])
    add(or_done & poked_dn & (pc < df["orl"]) & (c > df["orl"]) & (c > o), "FADE", 1,
        df["dlow"])
    # VWAP stretch reversion: far from VWAP, RSI extreme, reversal candle
    r14 = rsi(c, 14)
    ext = (c - df["vwap"]) / df["atr5"]
    add((ext.shift() < -2.5) & (r14.shift() < 25) & (c > o) & (c > h.shift()), "MR", 1, lo3)
    add((ext.shift() > 2.5) & (r14.shift() > 75) & (c < o) & (c < l.shift()), "MR", -1, hi3)

    if not rows:
        return pd.DataFrame()
    t = pd.concat(rows)
    t["time"] = t.index
    t = t.sort_values("time")
    # one signal per stock / setup / side / day (the first one)
    t = t.drop_duplicates(["date", "strat", "side"], keep="first")
    t["entry_ref"] = t["close"]
    t["risk"] = (t["entry_ref"] - t["stop"]) * t["side"]
    t["risk_pct"] = t["risk"] / t["entry_ref"] * 100
    t["risk_atr"] = t["risk"] / t["atr5"]
    t = t[t["risk"] > 0]
    # alignment features (positive = with the trade)
    t["a_dtrend"] = t["dtrend"] * t["side"]
    t["a_nifty"] = np.sign(t["n_from_open"]) * t["side"]
    t["a_ntrend"] = t["n_trend"] * t["side"]
    t["a_rs"] = t["rs"] * t["side"]
    t["a_vwap"] = np.sign(t["close"] - t["vwap"]) * t["side"]
    t["a_gap"] = t["gap"] * t["side"]
    return t


# ---------------------------------------------------------------- TradeKing Core
# Final intraday rule set chosen by walk-forward research (see tk/report.py):
#  * setups: ORB (15-min opening range break) and ST (Supertrend flip + EMA21 + VWAP)
#  * NIFTY must be moving the same way since the open (buy only if NIFTY is up, sell if down)
#  * signal candle must start at or before 10:00 IST (morning momentum; now 09:35-09:55, see below)
#  * SL = wider of structural stop and 1.5 x ATR(5m);  T1 = 1R (stop to entry), T2 = 1.5R
#    (originally T1 = 1.5R, T2 = 3R - changed by the target study below); square off 15:15
#  * grade points: counter/flat daily trend, not already extended (<=0.5% from prev close
#    in the trade direction), volatile stock (daily ATR >= 2%), relative volume >= 2,
#    risk >= 0.6% of price.   5 = A+, 4 = A, 3 = B
#  * regime filters (3-year hourly research, held in every half-year 2024-2026):
#      NIFTY must be >= 0.1% from its open in the trade direction (flat NIFTY = chop)
#      skip when NIFTY already ran > 1% over the last 5 sessions in the trade direction
#  * entry timing (Dec-2026 loss study): candles 09:35-09:55 only, and skip a stock that is
#    already >= 1% from its open in the trade direction (chasing). 60-day test: avg +0.14R
#    -> +0.29R, PF 1.44 -> 2.01, worst day -7.9R -> -3.5R.
#  * target study (Dec-2026, 59 sessions, tk/research_target.py): a 3R target was reached by
#    only 3.9% of trades (most were squared off). T2 = 1.5R is reached 4x as often with the
#    same expectancy, and moving the stop to entry once T1 = 1R trades cuts losers. Two quality
#    filters improved both halves of the period: the stock has used < 50% of its average
#    daily range at the signal (room left to the target), and price is > 0.2% beyond VWAP
#    in the trade direction. Result: target hit 4% -> 35%, stop hit 19% -> 16%,
#    winners 58% -> 64%, avg +0.27R -> +0.45R, PF 1.97 -> 3.09, ~2.3 signals/day.
CORE = {"setups": ["ORB", "ST"], "first_signal": "09:35", "last_signal": "09:55", "atr_mult": 1.5,
        "t1_r": 1.0, "t2_r": 1.5, "min_points": 4, "nifty_min_move": 0.1, "nifty_ext5": 1.0,
        "max_from_open": 1.0, "max_range_used": 0.5, "min_vwap": 0.2, "be_at_t1": True}
GRADE = {5: "A+", 4: "A", 3: "B", 2: "C", 1: "C", 0: "C"}

# Session 2 (11:00-14:00) - midday trend-day continuation. Breakouts and reversions
# after 10:00 lose money after costs; the only subset positive in both halves of the
# test was: first NIFTY-aligned trigger of the day for that side comes after 11:00,
# the stock is already > 1.5% from its open and > 0.5% beyond VWAP in the trade direction.
MIDDAY = {"setups": STRATEGIES, "first_signal": "11:00", "last_signal": "13:55",
          "min_from_open": 1.5, "min_vwap": 0.5, "atr_mult": 1.5, "t1_r": 1.0, "t2_r": 2.0}

SESSIONS = [
    {"id": "S1", "name": "Session 1 - Morning Momentum", "start": "09:15", "end": "11:00",
     "entries": "09:35-09:55",
     "rule": "ORB / Supertrend, NIFTY-aligned, <1% from open, <50% of day range used, beyond VWAP",
     "note": "Entries 09:35-09:55. T1 = 1R: move stop to entry. T2 = 1.5R target (hit ~30% in tests)."},
    {"id": "S2", "name": "Session 2 - Midday Trend", "start": "11:00", "end": "14:00",
     "entries": "11:00-14:00", "rule": "Trend-day continuation: >1.5% from open, >0.5% past VWAP",
     "note": "Lower conviction, ~1 signal/day. Target 2R, square-off 15:15."},
]


def nifty_ret5(nifty_d1):
    """NIFTY % change over the 5 sessions before each date (known before the open)."""
    c = nifty_d1["close"]
    r = (c / c.shift(5) - 1) * 100
    r.index = pd.to_datetime(pd.Index(c.index.date))
    return r.shift(1)


def _regime_ok(t):
    ok = t["n_from_open"] * t["side"] >= CORE["nifty_min_move"]
    if "n_ret5" in t.columns:
        ok &= ~(t["n_ret5"].fillna(0) * t["side"] > CORE["nifty_ext5"])
    return ok


def core_stop(side, entry, stop, atr5, k=1.5):
    far = entry - side * k * atr5
    return np.minimum(stop, far) if side == 1 else np.maximum(stop, far)


def core_signals(t, last_signal=None, min_points=0, regime=True):
    """Filter raw triggers to TradeKing Core and attach SL / targets / grade."""
    if t is None or t.empty:
        return pd.DataFrame()
    last = dt.time.fromisoformat(last_signal or CORE["last_signal"])
    t = t[t["strat"].isin(CORE["setups"]) & (t["a_nifty"] > 0) & (t["tod"] <= last)].copy()
    # one trade per stock / direction / day: the first setup to fire
    by = ["date", "side"] + (["sym"] if "sym" in t.columns else [])
    t = first_trigger(t, by)
    if t.empty:
        return t
    side = t["side"].values
    e = t["entry_ref"].values
    sl = np.where(side == 1, np.minimum(t["stop"], e - CORE["atr_mult"] * t["atr5"]),
                  np.maximum(t["stop"], e + CORE["atr_mult"] * t["atr5"]))
    risk = (e - sl) * side
    t["sl"], t["riskA"] = sl, risk
    t["riskpct_live"] = risk / e * 100
    t["t1"] = e + side * CORE["t1_r"] * risk
    t["t2"] = e + side * CORE["t2_r"] * risk
    t["a_chg"] = t["chg"] * t["side"]
    pts = pd.DataFrame({
        "Counter/flat daily trend (fresh move)": t["a_dtrend"] <= 0,
        "Not over-extended vs prev close": t["a_chg"] <= 0.5,
        "Volatile stock (daily ATR >= 2%)": t["datr_pct"] >= 2,
        "Volume surge (RVOL >= 2)": t["rvol"] >= 2,
        "Room to breathe (risk >= 0.6%)": t["riskpct_live"] >= 0.6,
    }, index=t.index)
    t["points"] = pts.sum(axis=1).astype(int)
    t["grade"] = t["points"].map(GRADE)
    t["reasons"] = pts.apply(lambda r: [k for k, v in r.items() if v], axis=1)
    t["missing"] = pts.apply(lambda r: [k for k, v in r.items() if not v], axis=1)
    t["session"] = "S1"
    # opening-gap fade: the stock gapped the other way and is now breaking out against the gap
    # (news priced in at the open, then reversed). In the target study these hit T2 37% of the time.
    gap_fade = (t["a_gap"] < 0).values
    t["star"] = gap_fade
    t["reasons"] = [r + ["Gap fade: breaking out against the opening gap"] if g else r
                    for r, g in zip(t["reasons"], gap_fade)]
    if regime:
        t = t[_regime_ok(t)]
        # entry timing + no chasing (Dec-2026 study, 60 days of 5m, positive in every third):
        # the 09:30 bar is opening noise (avg ~0R), 10:00 signals lost (-0.11R), and stocks
        # already >= 1% from their open in the trade direction averaged ~0R (late chase).
        first = dt.time.fromisoformat(CORE["first_signal"])
        t = t[(t["tod"] >= first) & (t["from_open"] * t["side"] < CORE["max_from_open"])]
        # target-quality filters: room left in the day's range, and holding beyond VWAP
        vw = (t["entry_ref"] / t["vwap"] - 1) * 100 * t["side"]
        t = t[(t["day_range_used"] < CORE["max_range_used"]) & (vw > CORE["min_vwap"])]
    return t[t["points"] >= min_points]


def midday_signals(t):
    """Session 2 signals (11:00-13:55) with SL / targets attached."""
    if t is None or t.empty:
        return pd.DataFrame()
    first = dt.time.fromisoformat(MIDDAY["first_signal"])
    last = dt.time.fromisoformat(MIDDAY["last_signal"])
    t = t[t["strat"].isin(MIDDAY["setups"]) & (t["a_nifty"] > 0) & (t["tod"] <= last)].copy()
    by = ["date", "side"] + (["sym"] if "sym" in t.columns else [])
    t = first_trigger(t, by)
    t = t[t["tod"] >= first]
    vw = (t["entry_ref"] / t["vwap"] - 1) * 100 * t["side"]
    t = t[(t["from_open"] * t["side"] > MIDDAY["min_from_open"]) & (vw > MIDDAY["min_vwap"])].copy()
    if t.empty:
        return t
    side, e = t["side"].values, t["entry_ref"].values
    k = MIDDAY["atr_mult"]
    sl = np.where(side == 1, np.minimum(t["stop"], e - k * t["atr5"]),
                  np.maximum(t["stop"], e + k * t["atr5"]))
    risk = (e - sl) * side
    t["sl"], t["riskA"], t["riskpct_live"] = sl, risk, risk / e * 100
    t["t1"] = e + side * MIDDAY["t1_r"] * risk
    t["t2"] = e + side * MIDDAY["t2_r"] * risk
    t["a_chg"] = t["chg"] * t["side"]
    t["points"] = 4
    t["grade"] = "M"
    t["reasons"] = [["Trend day: stock > 1.5% from open", "Holding > 0.5% beyond VWAP",
                     "NIFTY moving the same way", "First signal of the day on this side"]] * len(t)
    t["missing"] = [[]] * len(t)
    t["session"] = "S2"
    return t
