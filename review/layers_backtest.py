"""Paper-only variant backtest: baseline TradeKing vs +regime gate / +allocator / +time-stop.
Imports the original tk modules read-only; does not modify any strategy file.
Baseline mirrors Week Review: S1 grade>=B (points>=3) cap 12, S2 all, first per
stock/side/session/day, fill next bar open, SL/T2/15:15, BE at T1 for S1,
qty = risk 1000 capped at 5x leverage on 1L, Angel round-trip costs.
"""
import datetime as dt
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.expanduser("~/workspace/tradeking-cloud"))
from tk.core import UNIVERSE, round_trip_cost, tick_round, vwap_day  # noqa: E402
from tk.data import yahoo_many  # noqa: E402
from tk.strategies import core_signals, midday_signals, nifty_ret5, prepare, triggers  # noqa: E402

OUT = os.path.expanduser("~/workspace/your_files/tradeking-review")
SQ = dt.time(15, 15)
TODAY = dt.date(2026, 12, 31)


def clean5(df):
    if df is None or not len(df):
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = df[~df.index.duplicated(keep="last")]
    return df[(df.index.second == 0) & (df.index.minute % 5 == 0)].sort_index()


def exit_path(after, side, fill, sl, t1, t2, be, timestop_bars=0, timestop_mfe=0.5):
    """Replica of tk.live._exit_path base mode, plus optional time-stop:
    after `timestop_bars` bars, if MFE < timestop_mfe R and T1 not hit, exit at close."""
    stop, moved, hit1 = sl, False, False
    risk = abs(fill - sl) or 0.05
    mfe = 0.0
    for i, (ts, b) in enumerate(after.iterrows(), start=1):
        if ts.time() >= SQ:
            return float(b["open"]), ts, "SQUARED OFF"
        lo, hi = float(b["low"]), float(b["high"])
        mfe = max(mfe, ((hi - fill) if side == 1 else (fill - lo)) / risk)
        if (side == 1 and lo <= stop) or (side == -1 and hi >= stop):
            return stop, ts, ("BE STOP" if moved else "SL HIT")
        if (side == 1 and hi >= t1) or (side == -1 and lo <= t1):
            hit1 = True
        if (side == 1 and hi >= t2) or (side == -1 and lo <= t2):
            return t2, ts, "TARGET HIT"
        if be and hit1 and not moved:
            moved = True
            stop = max(stop, fill) if side == 1 else min(stop, fill)
        if timestop_bars and i >= timestop_bars and not hit1 and mfe < timestop_mfe:
            return float(b["close"]), ts, "TIME STOP"
    return float(after["close"].iat[-1]), after.index[-1], "SQUARED OFF"


def main():
    print("downloading 5m 60d ...", flush=True)
    m5 = {s: clean5(df) for s, df in yahoo_many(UNIVERSE + ["NIFTY"], "5m", "60d").items()}
    d1 = pd.read_pickle(os.path.expanduser("~/workspace/tradeking-cloud/data/d1_10y.pkl"))
    nifty = m5["NIFTY"]
    days = sorted(d for d in set(nifty.index.date) if d < TODAY)
    print(f"symbols={len(m5)} sessions={len(days)} {days[0]}..{days[-1]}", flush=True)

    # NIFTY VWAP + breadth (% universe above own VWAP) per timestamp
    nf = nifty.copy()
    nf["date"] = nf.index.date
    nf["vwap"] = nf.groupby("date", sort=False).apply(vwap_day).reset_index(level=0, drop=True).reindex(nf.index)
    n_vwap = nf["vwap"].to_dict()
    n_close = nf["close"].to_dict()

    frames, breadth_num, breadth_den = {}, {}, {}
    for s in UNIVERSE:
        if s not in m5 or s not in d1 or not len(m5[s]):
            continue
        try:
            f = prepare(m5[s], d1[s], nifty)
        except Exception as e:
            print("prepare fail", s, e)
            continue
        frames[s] = f
        above = (f["close"] > f["vwap"]).astype(float)
        for ts, v in above.items():
            breadth_num[ts] = breadth_num.get(ts, 0.0) + v
            breadth_den[ts] = breadth_den.get(ts, 0) + 1
    breadth = {ts: breadth_num[ts] / breadth_den[ts] * 100 for ts in breadth_num}
    print(f"frames={len(frames)}", flush=True)

    nret5 = nifty_ret5(d1["NIFTY"]) if "NIFTY" in d1 else None
    sigs = []
    for s, f in frames.items():
        t = triggers(f, last=dt.time(13, 55))
        if t.empty:
            continue
        t = t.copy()
        t["sym"] = s
        if nret5 is not None:
            t["n_ret5"] = pd.to_datetime(t["date"]).map(nret5)
        both = pd.concat([core_signals(t), midday_signals(t)])
        if both.empty:
            continue
        both = both.sort_values("time").drop_duplicates(["date", "side", "session"], keep="first")
        sigs.append(both)
    sig = pd.concat(sigs).sort_values("time")
    sig = sig[(sig["session"] == "S2") | (sig["points"] >= 3)]          # grade >= B for S1
    sig = sig[pd.to_datetime(sig["date"]).dt.date < TODAY]
    # Week Review cap: 12 per session per day, earliest first
    sig = sig.groupby(["date", "session"], group_keys=False).head(99)  # uncapped: Excel week had 15 S1 trades on 24 Dec
    print(f"baseline signals={len(sig)}", flush=True)

    rows = []
    for r in sig.itertuples():
        bars = m5[r.sym]
        day_bars = bars[bars.index.date == r.date]
        after = day_bars[day_bars.index > r.time]
        if not len(after):
            continue
        side = int(r.side)
        rd = "down" if side == 1 else "up"
        sl, t1, t2 = tick_round(r.sl, rd), tick_round(r.t1, rd), tick_round(r.t2, rd)
        fill = float(after["open"].iat[0])
        risk = abs(r.entry_ref - r.sl) or 0.05
        qty = max(0, min(int(1000 // risk), int(100000 * 5 // r.entry_ref)))
        if qty <= 0:
            continue
        be = r.session == "S1"
        rec = {"date": str(r.date), "time": r.time, "sym": r.sym, "side": side,
               "session": r.session, "strat": r.strat, "grade": r.grade, "points": int(r.points),
               "rvol": float(r.rvol), "a_rs": float(r.a_rs), "star": bool(getattr(r, "star", False) == True),  # noqa: E712
               "n_from_open": float(r.n_from_open), "qty": qty, "fill": fill}
        ts_sig = pd.Timestamp(r.time)
        rec["nifty_vs_vwap"] = (n_close.get(ts_sig, fill) / n_vwap.get(ts_sig, fill) - 1) * 100
        rec["breadth"] = breadth.get(ts_sig, 50.0)
        for name, tb, tm in [("base", 0, 0), ("ts9", 9, 0.5), ("ts6", 6, 0.5), ("ts9_03", 9, 0.3)]:
            px, ts_out, status = exit_path(after, side, fill, sl, t1, t2, be, tb, tm)
            rec[f"exit_{name}"] = ts_out
            rec[f"status_{name}"] = status
            rec[f"r_{name}"] = (px - fill) * side / risk
            rec[f"pnl_{name}"] = (px - fill) * side * qty - round_trip_cost(fill, px, qty)
        rec["score"] = rec["points"] + min(rec["rvol"], 3) * 0.5 + max(min(rec["a_rs"], 2), -1) * 0.25 - (0.5 if rec["star"] else 0)
        rows.append(rec)
    df = pd.DataFrame(rows).sort_values("time").reset_index(drop=True)
    df.to_csv(os.path.join(OUT, "layers-backtest-trades.csv"), index=False)
    print(f"simulated trades={len(df)}", flush=True)

    def regime_ok(d, nmin=0.20, bmin=55.0):
        s1 = d["session"] == "S1"
        ok = (d["n_from_open"] * d["side"] >= nmin) & (d["nifty_vs_vwap"] * d["side"] > 0) & \
             (((d["breadth"] >= bmin) & (d["side"] == 1)) | ((d["breadth"] <= 100 - bmin) & (d["side"] == -1)))
        return d[~s1 | ok]

    def allocate(d, max_day=4, max_conc=3, daily_stop=-2000):
        keep = []
        for date, g in d.groupby("date"):
            g = g.sort_values(["time", "score"], ascending=[True, False])
            taken, realized = [], 0.0
            for _, r in g.iterrows():
                if len(taken) >= max_day:
                    break
                closed = [x for x in taken if x["exit_base"] <= r["time"]]
                realized = sum(x["pnl_base"] for x in closed)
                if realized <= daily_stop:
                    break
                open_now = [x for x in taken if x["exit_base"] > r["time"]]
                if len(open_now) >= max_conc:
                    continue
                taken.append(r)
            keep.extend(taken)
        return pd.DataFrame(keep) if keep else d.iloc[0:0]

    def stats(d, period_days, pnl="pnl_base", rcol="r_base"):
        if len(d) == 0:
            return {"n": 0, "per_day": 0, "win": 0, "net_r": 0, "pnl": 0, "pf": 0,
                    "days_ge2": 0, "days_ge3": 0, "zero_days": len(period_days), "worst_day": 0, "max_dd": 0}
        per_day_counts = d.groupby("date").size()
        daily = d.groupby("date")[pnl].sum().reindex([str(x) for x in period_days], fill_value=0)
        w = d.loc[d[pnl] > 0, pnl].sum()
        l = -d.loc[d[pnl] < 0, pnl].sum()
        eq = daily.cumsum()
        return {"n": int(len(d)), "per_day": round(len(d) / len(period_days), 2),
                "win": round(float((d[pnl] > 0).mean() * 100), 1),
                "net_r": round(float(d[rcol].sum()), 2), "avg_r": round(float(d[rcol].mean()), 3),
                "pnl": int(round(d[pnl].sum())), "pf": round(float(w / l), 2) if l else 99,
                "days_ge2": int((per_day_counts >= 2).sum()), "days_ge3": int((per_day_counts >= 3).sum()),
                "zero_days": int(len(period_days) - d["date"].nunique()),
                "worst_day": int(round(daily.min())), "max_dd": int(round((eq.cummax() - eq).max()))}

    variants = {
        "Baseline (old)": (df, "pnl_base", "r_base"),
        "Regime only": (regime_ok(df), "pnl_base", "r_base"),
        "Allocator only (max4/day,3 conc)": (allocate(df, 4, 3), "pnl_base", "r_base"),
        "Time-stop only (45m,<0.5R)": (df, "pnl_ts9", "r_ts9"),
        "ALL 3 layers (max4/day)": (allocate(regime_ok(df), 4, 3), "pnl_ts9", "r_ts9"),
        "ALL 3 layers (max3/day)": (allocate(regime_ok(df), 3, 3), "pnl_ts9", "r_ts9"),
        "ALL 3 layers (max2/day)": (allocate(regime_ok(df), 2, 2), "pnl_ts9", "r_ts9"),
        "Regime+Alloc3 NO timestop": (allocate(regime_ok(df), 3, 3), "pnl_base", "r_base"),
        "MildRegime+Alloc3 NO timestop": (allocate(regime_ok(df, 0.15, 55), 3, 3), "pnl_base", "r_base"),
        "MildRegime+Alloc4 NO timestop": (allocate(regime_ok(df, 0.15, 55), 4, 3), "pnl_base", "r_base"),
        "Regime+Alloc2 NO timestop": (allocate(regime_ok(df), 2, 2), "pnl_base", "r_base"),
    }
    periods = {
        "Excel week 23-30Dec": [d for d in days if dt.date(2026, 12, 23) <= d <= dt.date(2026, 12, 30)],
        "Last 10 sessions": days[-10:],
        "Last 20 sessions": days[-20:],
        f"Full {len(days)} sessions": days,
        "First half": days[:len(days) // 2],
        "Second half": days[len(days) // 2:],
    }
    result = {"run_at": dt.datetime.now().isoformat(timespec="seconds"),
              "sessions": [str(days[0]), str(days[-1])], "n_sessions": len(days), "periods": {}}
    for pname, pdays in periods.items():
        pset = {str(d) for d in pdays}
        result["periods"][pname] = {}
        print(f"\n== {pname} ({len(pdays)} sessions) ==")
        for vname, (d, pnl, rcol) in variants.items():
            sub = d[d["date"].isin(pset)] if len(d) else d
            st = stats(sub, pdays, pnl, rcol)
            result["periods"][pname][vname] = st
            print(f"{vname:38} n={st['n']:4} /day={st['per_day']:.2f} win={st['win']}% "
                  f"R={st['net_r']:+.2f} avgR={st.get('avg_r',0):+.3f} PnL=Rs{st['pnl']:+,} PF={st['pf']} "
                  f">=2/day:{st['days_ge2']} zero:{st['zero_days']} worst:Rs{st['worst_day']:+,} maxDD:Rs{st['max_dd']:,}")
    # regime threshold sensitivity on full period
    print("\n== Regime threshold sensitivity (full period, regime only) ==")
    for nmin in [0.10, 0.15, 0.20, 0.25, 0.30]:
        for bmin in [50, 55, 60]:
            st = stats(regime_ok(df, nmin, bmin), days)
            print(f"NIFTY>={nmin:.2f}% breadth>={bmin}: n={st['n']} /day={st['per_day']} PnL=Rs{st['pnl']:+,} PF={st['pf']}")
    print("\n== Time-stop sensitivity (full period) ==")
    for col in ["base", "ts6", "ts9", "ts9_03"]:
        st = stats(df, days, f"pnl_{col}", f"r_{col}")
        print(f"{col}: n={st['n']} PnL=Rs{st['pnl']:+,} R={st['net_r']:+.2f} PF={st['pf']}")
    with open(os.path.join(OUT, "layers-backtest-results.json"), "w") as fh:
        json.dump(result, fh, indent=1)
    print("\nsaved", os.path.join(OUT, "layers-backtest-results.json"))


if __name__ == "__main__":
    main()
