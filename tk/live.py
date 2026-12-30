"""Live signal engine.

Data
  * history: 10y daily + ~1 month of 5-minute candles (Yahoo, Angel One as fallback)
  * today:   Angel One SmartAPI websocket ticks -> 5-minute candles (LIVE mode), or
             Yahoo 5-minute candles polled at each candle close (DEMO mode, before login)
Every 5-minute close (+1.5 s) the TradeKing Core rules run on all stocks in parallel
processes; new signals carry entry, SL, T1, T2, quantity and grade, then are tracked
tick by tick until target, stop or the 15:15 square-off.
"""
import collections
import concurrent.futures as cf
import configparser
import datetime as dt
import json
import math
import os
import threading
import time

import pandas as pd

from .core import APP_DIR, DATA_DIR, IST, UNIVERSE, now_ist, round_trip_cost, tick_round
from .data import Angel, angel_tokens, cached, yahoo_many
from .strategies import CORE, MIDDAY, NAMES, SESSIONS, core_signals, midday_signals, prepare, triggers
from . import swing
from .globalcues import SECTOR_OF, Globe

SYMBOLS = list(UNIVERSE)
INDICES = ["NIFTY", "BANKNIFTY"]
HIST_SESSIONS = 12
GRADE_PTS = {"A+": 5, "A": 4, "B": 3}
OPEN_T, CLOSE_T, SQ_T = dt.time(9, 15), dt.time(15, 30), dt.time(15, 15)
EVAL_UNTIL = dt.time(14, 0)
JOURNAL_DIR = os.path.join(DATA_DIR, "journal")
os.makedirs(JOURNAL_DIR, exist_ok=True)
DEFAULT_SETTINGS = {"capital": 100000, "risk_per_trade": 1000, "leverage": 5, "min_grade": "A",
                    "max_signals": 12, "sound": True, "swing_capital": 200000, "swing_risk": 2000}


# ---------------------------------------------------------------- worker (separate process)
def _eval(args):
    sym, m5, d1, nifty, day, n_ret5 = args
    try:
        f = prepare(m5, d1, nifty)
        t = triggers(f, last=dt.time.fromisoformat(MIDDAY["last_signal"]))
        if t.empty:
            return sym, []
        t = t[t["date"] == day].copy()
        t["n_ret5"] = n_ret5
        t = pd.concat([core_signals(t), midday_signals(t)])
    except Exception as e:  # never let one stock break the scan
        return sym, [{"error": str(e)}]
    out = []
    for r in t.itertuples():
        out.append({"time": r.time.isoformat(), "strat": r.strat, "side": int(r.side),
                    "session": r.session,
                    "entry": float(r.entry_ref), "sl": float(r.sl), "t1": float(r.t1),
                    "t2": float(r.t2), "points": int(r.points), "grade": r.grade,
                    "reasons": list(r.reasons), "missing": list(r.missing),
                    "rvol": round(float(r.rvol), 2), "adx": round(float(r.adx), 1),
                    "datr_pct": round(float(r.datr_pct), 2), "chg": round(float(r.chg), 2),
                    "atr5": float(r.atr5), "star": bool(getattr(r, "star", False) == True)})  # noqa: E712
    return sym, out


def _warm(_=None):
    return os.getpid()


def bar_floor(ts):
    return ts.replace(minute=ts.minute - ts.minute % 5, second=0, microsecond=0)


def clean5(df):
    if df is None or not len(df):
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = df[~df.index.duplicated(keep="last")]
    return df[(df.index.second == 0) & (df.index.minute % 5 == 0)].sort_index()


def read_config():
    for path in (os.path.join(APP_DIR, "config.ini"), r"C:\orb_fyers\config.ini"):
        if os.path.exists(path):
            cp = configparser.ConfigParser()
            cp.read(path)
            if cp.has_section("angel"):
                return {k: v.strip() for k, v in cp["angel"].items()}, path
    return {}, None


def is_trading_day(d):
    return d.weekday() < 5


# ---------------------------------------------------------------- week review helpers (pure)
NIFTY_GUARD = 0.35   # % NIFTY move against the trade (from the signal candle) that triggers the guard exit
VARIANTS = {"base": "As traded (SL / T2 / 15:15)",
            "half": "Book 50% at T1, move SL to entry",
            "t1": "Exit everything at T1",
            "guard": f"Exit if NIFTY moves {NIFTY_GUARD}% against"}


def _exit_path(after, side, fill, sl, t1, t2, mode, n_close=None, n_ref=None, be=False):
    stop, part, booked, moved = sl, 0.0, 0.0, False
    px, ts_out, status = None, None, None
    for ts, b in after.iterrows():
        if ts.time() >= SQ_T:
            px, ts_out, status = float(b["open"]), ts, "SQUARED OFF"
            break
        lo, hi = float(b["low"]), float(b["high"])
        if (side == 1 and lo <= stop) or (side == -1 and hi >= stop):
            px, ts_out, status = stop, ts, ("BE STOP" if part or moved else "SL HIT")
            break
        hit1 = (side == 1 and hi >= t1) or (side == -1 and lo <= t1)
        if mode == "t1" and hit1:
            px, ts_out, status = t1, ts, "T1 EXIT"
            break
        if (side == 1 and hi >= t2) or (side == -1 and lo <= t2):
            px, ts_out, status = t2, ts, "TARGET HIT"
            break
        if mode == "half" and hit1 and not part:
            part, booked, stop = 0.5, t1, fill
        elif be and hit1 and not moved:
            moved = True
            stop = max(stop, fill) if side == 1 else min(stop, fill)
        if mode == "guard" and n_close is not None and n_ref:
            nc = n_close.get(ts)
            if nc is not None and (nc / n_ref - 1) * 100 * side <= -NIFTY_GUARD:
                px, ts_out, status = float(b["close"]), ts, "NIFTY GUARD"
                break
    if px is None:
        px, ts_out, status = float(after["close"].iat[-1]), after.index[-1], "SQUARED OFF"
    return part * booked + (1 - part) * px, ts_out, status


def simulate_trade(r, bars, nifty=None):
    """Replay one signal on its day's 5-minute candles (fill at the next candle's open)."""
    side = r["side"]
    rd = "down" if side == 1 else "up"
    entry, sl = tick_round(r["entry"]), tick_round(r["sl"], rd)
    t1, t2 = tick_round(r["t1"], rd), tick_round(r["t2"], rd)
    t_sig = pd.Timestamp(r["time"])
    after = bars[bars.index > t_sig]
    if not len(after):
        return None
    fill = float(after["open"].iat[0])
    risk = abs(r["entry"] - r["sl"]) or 0.05
    n_close = n_ref = None
    if nifty is not None and len(nifty):
        n_close = nifty["close"].to_dict()
        upto = nifty[nifty.index <= t_sig]
        n_ref = float(upto["close"].iat[-1]) if len(upto) else None
    out = {"sym": r["sym"], "side": side, "action": "BUY" if side == 1 else "SELL",
           "session": r.get("session", "S1"), "setup": NAMES.get(r["strat"], r["strat"]), "grade": r["grade"],
           "points": r["points"], "bar": t_sig.strftime("%H:%M"), "entry": entry, "sl": sl, "t1": t1, "t2": t2,
           "risk": risk, "fill": round(fill, 2), "fill_at": after.index[0].strftime("%H:%M"),
           "reasons": r.get("reasons", [])}
    var = {}
    be = r.get("session", "S1") == "S1" and CORE.get("be_at_t1", False)
    for mode in VARIANTS:
        px, ts, status = _exit_path(after, side, fill, sl, t1, t2, mode, n_close, n_ref, be=be)
        var[mode] = round((px - fill) * side / risk, 2)
        if mode == "base":
            out.update({"exit": round(px, 2), "exit_at": pd.Timestamp(ts).strftime("%H:%M"), "status": status,
                        "bars": int((after.index <= ts).sum())})
    held = after.iloc[:out["bars"]]
    out["t1_hit"] = bool(((held["high"] >= t1) if side == 1 else (held["low"] <= t1)).any())
    out["r"] = var["base"]
    out["var"] = var
    out["quick_stop"] = out["status"] == "SL HIT" and out["bars"] <= 3
    out["t1_then_sl"] = out["status"] == "SL HIT" and out["t1_hit"]
    mfe = (after["high"].iloc[:out["bars"]].max() - fill) if side == 1 else (fill - after["low"].iloc[:out["bars"]].min())
    out["mfe_r"] = round(float(mfe) / risk, 2)
    return out


def _agg(tr):
    n = len(tr)
    w = sum(1 for t in tr if t["r"] > 0)
    return {"n": n, "wins": w, "losses": n - w, "win": round(100 * w / n, 1) if n else 0,
            "net_r": round(sum(t["r"] for t in tr), 2), "avg_r": round(sum(t["r"] for t in tr) / n, 3) if n else 0,
            "net_rs": round(sum(t.get("pnl_rs", 0) for t in tr))}


def _variants(tr):
    out = []
    for k, label in VARIANTS.items():
        rs = [t["var"][k] for t in tr]
        n = len(rs)
        out.append({"key": k, "label": label, "net_r": round(sum(rs), 2),
                    "avg_r": round(sum(rs) / n, 3) if n else 0,
                    "win": round(100 * sum(1 for x in rs if x > 0) / n, 1) if n else 0})
    return out


GROUP_KEYS = {"session": "Session", "action": "Side", "setup": "Setup", "bar": "Signal candle",
              "grade": "Grade", "dtype": "NIFTY day type", "with_day": "Vs NIFTY day (hindsight)",
              "bias": "Pre-open global bias", "day": "Day"}


def _groups(tr):
    out = {}
    for k, label in GROUP_KEYS.items():
        rows = collections.defaultdict(list)
        for t in tr:
            rows[str(t.get(k))].append(t)
        out[k] = {"label": label, "rows": sorted(({"key": key, **_agg(v)} for key, v in rows.items()),
                                                 key=lambda x: x["key"])}
    return out


def _lessons(tr, days):
    L = []
    if not tr:
        return [{"kind": "info", "text": "No signals in this period at your current grade filter."}]
    a = _agg(tr)
    L.append({"kind": "good" if a["net_r"] > 0 else "bad",
              "text": f"{a['n']} trades, {a['win']}% winners, {a['net_r']:+.2f}R ({a['avg_r']:+.2f}R per trade), "
                      f"Rs {a['net_rs']:+,} at your risk per trade. Backtest expectancy for Session 1 "
                      f"(Sep-Dec 2026) is about +0.31R per trade - one week is a small sample."})
    best = max(days, key=lambda d: d["net_r"])
    worst = min(days, key=lambda d: d["net_r"])
    L.append({"kind": "info", "text": f"Best day {best['dow']} {best['day']} ({best['dtype']}, NIFTY "
                                      f"{best['nifty_oc']:+.2f}% open-to-close): {best['net_r']:+.2f}R. Worst day "
                                      f"{worst['dow']} {worst['day']} ({worst['dtype']}, NIFTY {worst['nifty_oc']:+.2f}%): "
                                      f"{worst['net_r']:+.2f}R."})
    rng = [t for t in tr if t["dtype"] == "Range"]
    if len(rng) >= 3:
        ar = _agg(rng)
        L.append({"kind": "good" if ar["net_r"] > 0 else "bad",
                  "text": f"Range days (NIFTY moved less than 0.4% open-to-close): {ar['n']} trades, {ar['net_r']:+.2f}R. "
                          + ("Momentum signals struggle when the index has no direction - after two quick stop-outs "
                             "on a range day, stop trading for the day." if ar["net_r"] < 0 else
                             "Signals held up even on directionless days.")})
    ag = [t for t in tr if t["with_day"].startswith("against")]
    wd = [t for t in tr if t["with_day"].startswith("with")]
    if ag and wd:
        L.append({"kind": "info",
                  "text": f"Trades in the direction NIFTY finished the day: {_agg(wd)['net_r']:+.2f}R over {len(wd)}; "
                          f"against it: {_agg(ag)['net_r']:+.2f}R over {len(ag)}. Hindsight, but it shows why the "
                          f"NIFTY trend after entry matters - watch the index while a trade is open."})
    v = {x["key"]: x for x in _variants(tr)}
    base = v["base"]["net_r"]
    alts = sorted((x for k, x in v.items() if k != "base"), key=lambda x: -x["net_r"])
    top = alts[0]
    if top["net_r"] > base + max(1.0, 0.1 * abs(base)):
        L.append({"kind": "info",
                  "text": f"Exit management: '{top['label']}' would have made {top['net_r']:+.2f}R vs {base:+.2f}R as "
                          f"traded. Test it over 20 sessions before changing how you exit - exits tuned on one week "
                          f"rarely hold up."})
    else:
        alt_txt = ", ".join(x["label"] + " " + format(x["net_r"], "+.2f") + "R" for x in alts)
        L.append({"kind": "good", "text": f"Exit management: holding for T2 ({base:+.2f}R) was as good as or better "
                                          f"than the alternatives ({alt_txt})."})
    t1sl = [t for t in tr if t["t1_then_sl"]]
    if t1sl:
        L.append({"kind": "bad", "text": f"{len(t1sl)} trade(s) reached T1 and then hit the stop loss "
                                         f"({', '.join(t['sym'] for t in t1sl[:6])}). Booking part at T1 protects "
                                         f"these - compare the variants table."})
    qs = [t for t in tr if t["quick_stop"]]
    if len(qs) >= 2:
        L.append({"kind": "bad", "text": f"{len(qs)} stop-outs within 15 minutes of entry "
                                         f"({', '.join(t['sym'] + ' ' + t['bar'] for t in qs[:6])}): entries came "
                                         f"late in the move. Skip a signal if the price has already run past the "
                                         f"'chase' price on the card."})
    groups = _groups(tr)
    cands = []
    for k in ("setup", "bar", "action", "bias", "session"):
        for row in groups[k]["rows"]:
            if row["n"] >= 3:
                cands.append((GROUP_KEYS[k], row))
    if cands:
        lo = min(cands, key=lambda x: x[1]["avg_r"])
        hi = max(cands, key=lambda x: x[1]["avg_r"])
        if hi[1]["avg_r"] > 0:
            L.append({"kind": "good", "text": f"Strongest: {hi[0]} = {hi[1]['key']} ({hi[1]['n']} trades, "
                                              f"{hi[1]['avg_r']:+.2f}R each, {hi[1]['win']}% win)."})
        if lo[1]["avg_r"] < 0:
            L.append({"kind": "bad", "text": f"Weakest: {lo[0]} = {lo[1]['key']} ({lo[1]['n']} trades, "
                                             f"{lo[1]['avg_r']:+.2f}R each, {lo[1]['win']}% win). Watch it - do not "
                                             f"change the rules on one week; the 20-session review tells you if "
                                             f"it is persistent."})
    gb = {r["key"]: r for r in groups["bias"]["rows"]}
    w, ag2 = gb.get("with global bias"), gb.get("against global bias")
    if w and ag2:
        L.append({"kind": "info", "text": f"Global bias: with it {w['net_r']:+.2f}R ({w['n']}), against it "
                                          f"{ag2['net_r']:+.2f}R ({ag2['n']}). Over 3 years the pre-open global bias "
                                          f"did NOT reliably predict intraday results - treat it as context."})
    return L


# ---------------------------------------------------------------- engine
class Engine:
    def __init__(self):
        self.lock = threading.RLock()
        self.settings = self._load_settings()
        self.logs = collections.deque(maxlen=300)
        self.phase, self.mode, self.user = "starting", "DEMO", None
        self.angel = self.feed = None
        self.tokens, self.tok2sym = {}, {}
        self.hist, self.today, self.d1, self.pdc = {}, {}, {}, {}
        self.session = None
        self.signals = {}
        self.quotes = {}
        self.swing = {"signals": [], "leaders": [], "market_ok": None, "asof": None}
        self.last_eval = self.eval_ms = None
        self.last_boundary = None
        self.replay = None
        self.builders, self.cum = {}, {}
        self.feed_started = None
        self.ticks = 0
        self.need_refill = False
        self.daily_done = None
        self._dirty = False
        self.pool = None
        self.cfg, self.cfg_path = read_config()
        self.week = None
        self._wk_cache = None
        self.globe = Globe(self)
        threading.Thread(target=self._bootstrap, daemon=True).start()

    # ------------------------------------------------------------ utils
    def log(self, msg, level="info"):
        self.logs.append({"t": now_ist().strftime("%H:%M:%S"), "msg": msg, "level": level})
        print(f"[{now_ist():%H:%M:%S}] {msg}", flush=True)

    def clock(self):
        if self.replay:
            return self.replay["clock"]
        return now_ist()

    def _load_settings(self):
        s = dict(DEFAULT_SETTINGS)
        try:
            with open(os.path.join(DATA_DIR, "settings.json")) as f:
                s.update(json.load(f))
        except Exception:
            pass
        return s

    def update_settings(self, new):
        with self.lock:
            for k, v in new.items():
                if k not in DEFAULT_SETTINGS:
                    continue
                d = DEFAULT_SETTINGS[k]
                if isinstance(d, bool):
                    v = bool(v)
                elif isinstance(d, (int, float)):
                    v = float(v)
                    if v < 0:
                        raise ValueError(f"{k} must be positive")
                elif k == "min_grade" and v not in GRADE_PTS:
                    raise ValueError("min_grade must be A+, A or B")
                self.settings[k] = v
            with open(os.path.join(DATA_DIR, "settings.json"), "w") as f:
                json.dump(self.settings, f, indent=1)
        return self.settings

    # ------------------------------------------------------------ startup
    def _bootstrap(self):
        try:
            n = max(2, min(6, (os.cpu_count() or 4) - 1))
            self.pool = cf.ProcessPoolExecutor(max_workers=n)
            list(self.pool.map(_warm, range(n)))
            self.log("Loading daily history ...")
            self.d1 = cached("d1_10y", SYMBOLS + INDICES, "1d", "10y", 24 * 7)
            self._refresh_daily()
            self.log("Loading 5-minute history ...")
            self._load_intraday()
            self._swing_scan()
            self.phase = "ready"
            self._evaluate()
            self._track()
            self.log(f"Engine ready - {len(self.hist)} stocks loaded. Mode: {self.mode}")
            if self.cfg.get("mpin") and self.cfg.get("totp_secret"):
                try:
                    self.login("", "")
                except Exception as e:
                    self.log(f"Auto-login failed: {e}", "error")
        except Exception as e:
            self.phase = "error"
            self.log(f"Startup error: {e}", "error")
        threading.Thread(target=self._loop, daemon=True).start()

    def _refresh_daily(self):
        fresh = yahoo_many(SYMBOLS + INDICES, "1d", "1mo")
        for s, df in fresh.items():
            old = self.d1.get(s)
            d = df if old is None else pd.concat([old, df])
            self.d1[s] = d[~d.index.duplicated(keep="last")].sort_index()

    def _completed_d1(self, s, day):
        d = self.d1.get(s)
        if d is None:
            return None
        return d[d.index.date < day]

    def _load_intraday(self, day=None):
        day = day or now_ist().date()
        data = yahoo_many(SYMBOLS + INDICES, "5m", "1mo")
        if len(data) < 0.5 * len(SYMBOLS) and self.angel:
            self.log("Yahoo unavailable - loading history from Angel One (about 1 minute) ...")
            data = self._angel_history(days=20)
        now = now_ist()
        hist, today = {}, {}
        for s, df in data.items():
            df = clean5(df)
            dates = df.index.date
            prev = sorted({x for x in dates if x < day})[-HIST_SESSIONS:]
            h = df[dates >= prev[0]] if prev else df.iloc[:0]
            hist[s] = h[h.index.date < day]
            td = df[dates == day]
            today[s] = td[td.index + pd.Timedelta(minutes=5) <= now]
        pdc = {}
        for s in SYMBOLS + INDICES:
            d = self._completed_d1(s, day)
            if d is not None and len(d):
                pdc[s] = float(d["close"].iat[-1])
        quotes = {}
        signals = self._load_journal(day)
        with self.lock:
            if self.replay:
                # a replay started while we were loading: restore this state when it ends
                self._saved = (day, hist, today, signals, pdc, quotes)
                return
            self.session, self.hist, self.today, self.pdc = day, hist, today, pdc
            for s, td in today.items():
                if len(td):
                    self._quote(s, float(td["close"].iat[-1]), td.index[-1])
            self.signals = signals
            self.last_boundary = None

    def _angel_history(self, days=20):
        out = {}
        if not self.tokens:
            self.tokens = angel_tokens(SYMBOLS + INDICES)
        end = now_ist().replace(tzinfo=None)
        start = end - dt.timedelta(days=days + 10)
        for s in SYMBOLS + INDICES:
            tok = self.tokens.get(s)
            if tok:
                df = self.angel.candles(tok, "FIVE_MINUTE", start, end)
                if len(df):
                    out[s] = df
        return out

    def _quote(self, s, ltp, ts=None):
        q = self.quotes.setdefault(s, {})
        q["ltp"] = ltp
        pdc = self.pdc.get(s)
        q["chg"] = round((ltp / pdc - 1) * 100, 2) if pdc else 0.0
        q["ts"] = (ts or now_ist()).strftime("%H:%M:%S")

    # ------------------------------------------------------------ Angel One
    def login(self, mpin, totp):
        key, client = self.cfg.get("api_key"), self.cfg.get("client_code")
        if not key or not client:
            raise RuntimeError("config.ini [angel] needs api_key and client_code")
        mpin = (mpin or self.cfg.get("mpin") or "").strip()
        totp = (totp or "").strip()
        if not totp and self.cfg.get("totp_secret"):
            import pyotp
            totp = pyotp.TOTP(self.cfg["totp_secret"]).now()
        if not mpin or not totp:
            raise RuntimeError("Enter your MPIN and the 6-digit authenticator code")
        a = Angel(key, client)
        name = a.login(mpin, totp)
        self.angel, self.user = a, name
        self.tokens = angel_tokens(SYMBOLS + INDICES)
        self.tok2sym = {v: k for k, v in self.tokens.items()}
        self.mode = "LIVE"
        self.log(f"Logged in to Angel One as {name}. Live feed starting ...")
        self._start_feed()
        return name

    def logout(self):
        if self.feed:
            self.feed.stop()
        self.feed = self.angel = self.user = None
        self.mode = "DEMO"
        self.log("Logged out - back to DEMO (Yahoo) data")

    def _start_feed(self):
        if self.feed:
            self.feed.stop()
        self.builders, self.cum = {}, {}
        self.feed_started = now_ist()
        self.need_refill = OPEN_T < self.feed_started.time() < CLOSE_T
        self.feed = self.angel.feed(list(self.tokens.values()), self._on_tick, self.log)

    def _on_tick(self, token, ltp, cum, ts):
        s = self.tok2sym.get(token)
        if not s or self.replay:
            return
        self.ticks += 1
        t = ts.time()
        if not (OPEN_T <= t < CLOSE_T):
            self._quote(s, ltp, ts)
            return
        start = bar_floor(ts)
        with self.lock:
            b = self.builders.get(s)
            if b is None or b["start"] != start:
                if b is not None and b["start"] < start:
                    self._finalize(s, b)
                prev = self.cum.get(s, cum)
                b = {"start": start, "open": ltp, "high": ltp, "low": ltp, "close": ltp,
                     "v0": prev, "v1": cum}
                self.builders[s] = b
            b["high"], b["low"], b["close"], b["v1"] = max(b["high"], ltp), min(b["low"], ltp), ltp, cum
            self.cum[s] = cum
            self._quote(s, ltp, ts)

    def _finalize(self, s, b):
        row = pd.DataFrame({"open": [b["open"]], "high": [b["high"]], "low": [b["low"]],
                            "close": [b["close"]], "volume": [max(0.0, b["v1"] - b["v0"])]},
                           index=pd.DatetimeIndex([b["start"]]))
        td = self.today.get(s)
        td = row if td is None or not len(td) else pd.concat([td[td.index != b["start"]], row])
        self.today[s] = td.sort_index()

    def _close_bars(self, boundary):
        if self.mode == "LIVE" and self.feed and not self.need_refill:
            with self.lock:
                for s, b in list(self.builders.items()):
                    if b["start"] < boundary:
                        self._finalize(s, b)
                        del self.builders[s]
            return
        # DEMO mode, or the first candle after the live feed joined mid-session
        data = yahoo_many(SYMBOLS + INDICES, "5m", "1d")
        if len(data) < 0.5 * len(SYMBOLS):
            if self.mode == "LIVE":
                self.need_refill = False  # rely on ticks
            self.log("Candle download incomplete - retrying next candle", "warn")
            return
        with self.lock:
            for s, df in data.items():
                raw = df[df.index.date == self.session]
                if len(raw) and self.mode != "LIVE":
                    self._quote(s, float(raw["close"].iat[-1]))
                df = clean5(raw)
                self.today[s] = df[df.index < boundary]
                if self.mode == "LIVE":
                    b = self.builders.get(s)
                    if b and b["start"] < boundary:
                        del self.builders[s]
            self.need_refill = False

    # ------------------------------------------------------------ signals
    def _evaluate(self):
        day = self.session
        n_today = self.today.get("NIFTY")
        if day is None or n_today is None or not len(n_today) or self.pool is None:
            return
        t0 = time.time()
        nifty = pd.concat([self.hist.get("NIFTY", n_today.iloc[:0]), n_today])
        n_ret5 = None
        nd1 = self.d1.get("NIFTY")
        if nd1 is not None and len(nd1):
            # NIFTY change over the 5 completed sessions before today (same as nifty_ret5)
            last = nd1[nd1.index.date < day]["close"]
            n_ret5 = float((last.iat[-1] / last.iat[-6] - 1) * 100) if len(last) > 6 else None
        jobs = []
        for s in SYMBOLS:
            td, h = self.today.get(s), self.hist.get(s)
            d1 = self._completed_d1(s, day)
            if td is None or not len(td) or h is None or d1 is None or len(d1) < 60:
                continue
            jobs.append((s, pd.concat([h, td]), d1.iloc[-400:], nifty, day, n_ret5))
        last_bar = n_today.index[-1]
        new = []
        for sym, recs in self.pool.map(_eval, jobs, chunksize=3):
            for r in recs:
                if "error" in r:
                    continue
                sid = f"{day}|{sym}|{r['side']}" + ("|S2" if r.get("session") == "S2" else "")
                if sid in self.signals:
                    continue
                t = pd.Timestamp(r["time"])
                r.update({"id": sid, "sym": sym, "setup": NAMES.get(r["strat"], r["strat"]),
                          "bar": t.strftime("%H:%M"),
                          "at": (t + pd.Timedelta(minutes=5)).strftime("%H:%M"),
                          "late": bool(t < last_bar), "status": "ENTER", "created":
                          self.clock().strftime("%H:%M:%S"), "risk": abs(r["entry"] - r["sl"])})
                r["entry"] = tick_round(r["entry"])
                r["sl"] = tick_round(r["sl"], "down" if r["side"] == 1 else "up")
                r["t1"] = tick_round(r["t1"], "down" if r["side"] == 1 else "up")
                r["t2"] = tick_round(r["t2"], "down" if r["side"] == 1 else "up")
                r["chase"] = tick_round(r["entry"] + r["side"] * 0.25 * r["risk"])
                with self.lock:
                    self.signals[sid] = r
                new.append(r)
        self.eval_ms = int((time.time() - t0) * 1000)
        self.last_eval = self.clock().strftime("%H:%M:%S")
        fresh = [r for r in new if not r["late"]]
        for r in fresh:
            if r["points"] >= GRADE_PTS.get(self.settings["min_grade"], 4) or r.get("session") == "S2":
                self.log(f"{r.get('session', 'S1')} SIGNAL {'BUY' if r['side'] == 1 else 'SELL'} {r['sym']} @ {r['entry']} "
                         f"SL {r['sl']} T2 {r['t2']} [{r['grade']}]", "signal")
        if new:
            self._dirty = True

    def _track(self):
        sq = SQ_T
        now = self.clock()
        with self.lock:
            for r in self.signals.values():
                if r.get("final"):
                    continue
                bars = self.today.get(r["sym"])
                if bars is None:
                    continue
                t_sig = pd.Timestamp(r["time"])
                after = bars[bars.index > t_sig]
                side, sl, t1, t2 = r["side"], r["sl"], r["t1"], r["t2"]
                be = r.get("session", "S1") == "S1" and CORE.get("be_at_t1", False)
                status, exit_px, t1_hit, ex_t, t1_t = "ENTER", None, False, None, None
                if len(after):
                    entry = float(after["open"].iat[0])
                    r["fill"] = round(entry, 2)
                    r["fill_at"] = after.index[0].strftime("%H:%M")
                    status = "OPEN"
                    stop, moved = sl, False

                    def to_be():
                        nonlocal stop, moved
                        if be and not moved:
                            moved = True
                            stop = max(stop, entry) if side == 1 else min(stop, entry)
                    for ts, b in after.iterrows():
                        if ts.time() >= sq:
                            exit_px, status, ex_t = float(b["open"]), "SQUARED OFF", ts
                            break
                        lo, hi = float(b["low"]), float(b["high"])
                        if (side == 1 and lo <= stop) or (side == -1 and hi >= stop):
                            exit_px, status, ex_t = stop, "BE STOP" if moved else "SL HIT", ts
                            break
                        if (side == 1 and hi >= t2) or (side == -1 and lo <= t2):
                            exit_px, status, ex_t = t2, "TARGET HIT", ts
                            break
                        if (side == 1 and hi >= t1) or (side == -1 and lo <= t1):
                            t1_hit = True
                            t1_t = t1_t or ts
                            to_be()
                    if exit_px is None and not self.replay and self.mode == "LIVE":
                        ltp = self.quotes.get(r["sym"], {}).get("ltp")
                        if ltp is not None:
                            if (ltp - stop) * side <= 0:
                                exit_px, status, ex_t = stop, "BE STOP" if moved else "SL HIT", now
                            elif (ltp - t2) * side >= 0:
                                exit_px, status, ex_t = t2, "TARGET HIT", now
                            elif (ltp - t1) * side >= 0:
                                t1_hit = True
                                t1_t = t1_t or now
                                to_be()
                    r["sl_now"] = round(stop, 2)
                    r["be"] = moved
                    if exit_px is None and now.time() >= sq and len(after) and \
                            after.index[-1].time() >= dt.time(15, 10):
                        exit_px, status, ex_t = float(after["close"].iat[-1]), "SQUARED OFF", now
                    if exit_px is None and t1_hit:
                        status = "T1 HIT"
                    ref = exit_px if exit_px is not None else self.quotes.get(r["sym"], {}).get("ltp", entry)
                    r["pnl_r"] = round((ref - entry) * side / r["risk"], 2) if r["risk"] else 0
                    r["pnl_pct"] = round((ref / entry - 1) * 100 * side, 2)
                elif pd.Timestamp(now) >= t_sig + pd.Timedelta(minutes=35):
                    status = "EXPIRED"
                if exit_px is not None:
                    r["exit"] = round(exit_px, 2)
                    r["exit_at"] = pd.Timestamp(ex_t).strftime("%H:%M")
                    r["final"] = True
                if status != r.get("status"):
                    r["status"] = status
                    self._dirty = True
                r["t1_hit"] = t1_hit
                if t1_t is not None and not r.get("t1_at"):
                    r["t1_at"] = pd.Timestamp(t1_t).strftime("%H:%M")

    # ------------------------------------------------------------ sizing / views
    def sized(self, r):
        st = self.settings
        out = dict(r)
        risk = max(r["risk"], 0.05)
        qty = int(st["risk_per_trade"] // risk)
        cap_qty = int(st["capital"] * st["leverage"] // r["entry"]) if r["entry"] else 0
        qty = max(0, min(qty, cap_qty))
        out["qty"] = qty
        out["capital_needed"] = round(qty * r["entry"] / max(st["leverage"], 1))
        out["risk_rs"] = round(qty * risk)
        out["t1_rs"] = round(qty * abs(r["t1"] - r["entry"]))
        out["t2_rs"] = round(qty * abs(r["t2"] - r["entry"]))
        out["costs_rs"] = round(round_trip_cost(r["entry"], r["t2"], qty), 0) if qty else 0
        out["action"] = "BUY" if r["side"] == 1 else "SELL"
        q = self.quotes.get(r["sym"], {})
        out["ltp"] = q.get("ltp")
        out["ltp_chg"] = q.get("chg")
        out["ltp_ts"] = q.get("ts")
        out["ctx"] = self._context(r)
        if "pnl_r" in r and qty:
            fill = r.get("fill", r["entry"])
            ref = r.get("exit", out["ltp"] or fill)
            gross = (ref - fill) * r["side"] * qty
            out["pnl_rs"] = round(gross - (round_trip_cost(fill, ref, qty) if r.get("final") else 0))
        return out

    def _context(self, r):
        """Global bias / sector / news context for a signal (information only - not a filter)."""
        g = self.globe
        if self.replay or g is None:
            return None
        side = r["side"]
        b = (g.bias or {}).get("side", 0)
        sec = SECTOR_OF.get(r["sym"])
        sscore = next((x["score"] for x in g.sectors if x["sector"] == sec), 0) if sec else 0
        news = [{"title": n["title"], "dir": n["dir"], "time": n["time"]} for n in g.stock_news(r["sym"])[:3]]
        ndir = sum(n["dir"] for n in news)
        flags = []
        if b and b != side:
            flags.append("against global bias")
        if sscore * side <= -1:
            flags.append(f"{sec} sector headwind")
        if ndir * side < 0:
            flags.append("news against the trade")
        return {"bias": "with" if b == side else ("against" if b else "neutral"), "sector": sec,
                "sector_score": sscore, "news": news, "flags": flags}

    def stocks_in_play(self, n=15):
        """Rank the universe by what is moving today: gap, move, volume vs normal, news and sector cues."""
        g = self.globe
        news_by = collections.defaultdict(list)
        for it in (g.news if g else []):
            for s in it["syms"]:
                news_by[s].append(it)
        sect = {x["sector"]: x["score"] for x in (g.sectors if g else [])}
        rows = []
        for s in SYMBOLS:
            q = self.quotes.get(s, {})
            td, h = self.today.get(s), self.hist.get(s)
            pdc = self.pdc.get(s)
            gap = chg = rvol = from_open = None
            if td is not None and len(td) and pdc:
                o = float(td["open"].iat[0])
                gap = (o / pdc - 1) * 100
                ltp = q.get("ltp") or float(td["close"].iat[-1])
                chg = (ltp / pdc - 1) * 100
                from_open = (ltp / o - 1) * 100
                if h is not None and len(h):
                    k = len(td)
                    vols = [d["volume"].iloc[:k].sum() for _, d in h.groupby(h.index.date)]
                    avg = sum(vols) / len(vols) if vols else 0
                    rvol = float(td["volume"].sum() / avg) if avg else None
            elif q.get("chg") is not None:
                chg = q["chg"]
            ns = news_by.get(s, [])
            ndir = sum(x["dir"] for x in ns[:5])
            ss = sect.get(SECTOR_OF.get(s), 0)
            score = abs(chg or 0) + abs(gap or 0) * 0.5 + min(rvol or 0, 5) * 0.6 + min(len(ns), 4) * 0.7 + abs(ss) * 0.2
            if score < 0.8:
                continue
            why = []
            if gap is not None and abs(gap) >= 0.5:
                why.append(f"gap {gap:+.1f}%")
            if from_open is not None and abs(from_open) >= 0.7:
                why.append(f"{from_open:+.1f}% from open")
            if rvol and rvol >= 1.5:
                why.append(f"volume {rvol:.1f}x normal")
            if ns:
                why.append(f"{len(ns)} news ({'+' if ndir > 0 else '-' if ndir < 0 else '='})")
            if abs(ss) >= 1:
                why.append(f"{SECTOR_OF.get(s)} {'tailwind' if ss > 0 else 'headwind'}")
            d = (chg or 0) + ndir * 0.3 + ss * 0.1
            rows.append({"sym": s, "score": round(score, 2), "dir": 1 if d > 0 else (-1 if d < 0 else 0),
                         "gap": None if gap is None else round(gap, 2), "chg": None if chg is None else round(chg, 2),
                         "rvol": None if rvol is None else round(rvol, 2), "ltp": q.get("ltp"),
                         "news": [x["title"] for x in ns[:2]], "sector": SECTOR_OF.get(s), "why": why})
        rows.sort(key=lambda r: -r["score"])
        return rows[:n]

    def visible(self):
        minp = GRADE_PTS.get(self.settings["min_grade"], 4)
        cap = int(self.settings["max_signals"])
        sig = sorted(self.signals.values(), key=lambda r: (r["time"], -r["points"]))
        s1 = [r for r in sig if r.get("session", "S1") == "S1" and r["points"] >= minp][:cap]
        s2 = [r for r in sig if r.get("session") == "S2"][:cap]
        shown = sorted(s1 + s2, key=lambda r: r["time"])
        ids = {r["id"] for r in shown}
        others = [r for r in sig if r["id"] not in ids and r["points"] >= 3]
        return [self.sized(r) for r in shown], [self.sized(r) for r in others]

    def sessions(self, now):
        t = now.strftime("%H:%M")
        out = []
        for s in SESSIONS:
            st = "UPCOMING" if t < s["start"] else ("LIVE" if t < s["end"] else "CLOSED")
            if not self.replay and not is_trading_day(now.date()):
                st = "CLOSED"
            out.append({**s, "status": st})
        return out

    def state(self):
        now = self.clock()
        shown, others = self.visible()
        closed = [r for r in shown if r.get("final")]
        summary = {"signals": len(shown), "open": sum(1 for r in shown if r["status"] in ("OPEN", "T1 HIT")),
                   "wins": sum(1 for r in closed if r.get("pnl_r", 0) > 0),
                   "losses": sum(1 for r in closed if r.get("pnl_r", 0) <= 0),
                   "net_r": round(sum(r.get("pnl_r", 0) for r in shown if "pnl_r" in r), 2),
                   "net_rs": round(sum(r.get("pnl_rs", 0) for r in shown))}
        t = now.time()
        if self.replay:
            mkt = "REPLAY"
        elif not is_trading_day(now.date()):
            mkt = "CLOSED (weekend)"
        elif t < dt.time(9, 0):
            mkt = "PRE-MARKET"
        elif t < OPEN_T:
            mkt = "PRE-OPEN"
        elif t < CLOSE_T:
            mkt = "OPEN"
        else:
            mkt = "CLOSED"
        if mkt in ("OPEN", "REPLAY") and t < dt.time(9, 30):
            window = "SESSION 1 (09:15-11:00) - opening range forming, first signals at 09:40 (09:35 candle)."
        elif mkt in ("OPEN", "REPLAY") and t <= dt.time(10, 5):
            window = "SESSION 1 LIVE - Morning Momentum: alerts 09:40-10:00, scanning every 5-min candle"
        elif mkt in ("OPEN", "REPLAY") and t < dt.time(11, 0):
            window = "SESSION 1 (to 11:00) - entry window done, managing open trades. Session 2 opens 11:00."
        elif mkt in ("OPEN", "REPLAY") and t <= dt.time(14, 0):
            window = "SESSION 2 LIVE (11:00-14:00) - Midday Trend scan every 5-min candle"
        elif mkt in ("OPEN", "REPLAY"):
            window = "Sessions closed (after 14:00). Tracking open trades to the 15:15 square-off."
        else:
            window = ""
        stocks = [{"sym": s, **self.quotes.get(s, {})} for s in SYMBOLS if s in self.quotes]
        return {"phase": self.phase, "mode": self.mode, "user": self.user,
                "clock": now.strftime("%a %d %b %Y  %H:%M:%S IST"), "market": mkt, "window": window,
                "session": str(self.session) if self.session else None,
                "indices": {s: self.quotes.get(s, {}) for s in INDICES},
                "signals": shown, "others": others, "summary": summary,
                "stocks": stocks, "swing": self.swing, "settings": self.settings,
                "logs": list(self.logs)[-60:], "eval_ms": self.eval_ms, "last_eval": self.last_eval,
                "ticks": self.ticks, "feed": bool(self.feed),
                "has_config": bool(self.cfg.get("api_key")), "config_path": self.cfg_path,
                "auto_totp": bool(self.cfg.get("totp_secret")), "has_mpin": bool(self.cfg.get("mpin")),
                "replay": self._replay_info(),
                "rule": CORE, "midday": MIDDAY, "sessions": self.sessions(now),
                "globe": self.globe.mini() if self.globe else None,
                "week": self._week_status()}

    # ------------------------------------------------------------ swing
    def _swing_scan(self):
        try:
            day = now_ist().date()
            t = now_ist().time()
            d1 = {}
            for s, d in self.d1.items():
                if is_trading_day(day) and t < dt.time(15, 35):
                    d = d[d.index.date < day]  # only completed daily candles
                d1[s] = d
            res = swing.scan(d1, SYMBOLS)
            st = self.settings
            for r in res["signals"]:
                risk = max(r["entry"] - r["sl"], 0.05)
                q = int(min(st["swing_risk"] // risk, st["swing_capital"] // r["entry"]))
                r.update({"qty": q, "capital_needed": round(q * r["entry"]), "risk_rs": round(q * risk)})
            res["asof"] = str(d1["NIFTY"].index[-1].date())
            self.swing = res
            self.log(f"Swing scan ({res['asof']}): {len(res['signals'])} setups, "
                     f"market filter {'ON' if res['market_ok'] else 'OFF'}")
        except Exception as e:
            self.log(f"Swing scan failed: {e}", "error")

    def refresh_swing(self):
        self._refresh_daily()
        self._swing_scan()

    # ------------------------------------------------------------ journal
    def _journal_path(self, day):
        return os.path.join(JOURNAL_DIR, f"{day}.json")

    def shutdown(self):
        """Save the journal and stop the worker processes (called when the window closes)."""
        try:
            self._dirty = True
            self._save()
        except Exception:
            pass
        pool, self.pool = self.pool, None
        if pool is not None:
            for p in list(getattr(pool, "_processes", {}).values()):
                try:
                    p.terminate()
                except Exception:
                    pass
            pool.shutdown(wait=False, cancel_futures=True)

    def _load_journal(self, day):
        try:
            with open(self._journal_path(day)) as f:
                out = {}
                for r in json.load(f):
                    p = str(r["id"]).split("|")
                    sess = r.setdefault("session", "S2" if p[-1] == "S2" else "S1")
                    side = p[-2] if p[-1] == "S2" else p[-1]
                    r["id"] = f"{p[0]}|{p[1]}|{side}" + ("|S2" if sess == "S2" else "")
                    out.setdefault(r["id"], r)
                return out
        except Exception:
            return {}

    def _save(self):
        if self.replay or not self._dirty or not self.session:
            return
        self._dirty = False
        with self.lock:
            rows = [self.sized(r) for r in self.signals.values()]
        with open(self._journal_path(self.session), "w") as f:
            json.dump(rows, f, indent=1, default=str)

    def journal(self):
        out = []
        for fn in sorted(os.listdir(JOURNAL_DIR), reverse=True):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(JOURNAL_DIR, fn)) as f:
                    rows = json.load(f)
            except Exception:
                continue
            minp = GRADE_PTS.get(self.settings["min_grade"], 4)
            rows = [r for r in rows if r.get("points", 0) >= minp]
            out.append({"day": fn[:-5], "n": len(rows),
                        "wins": sum(1 for r in rows if r.get("final") and r.get("pnl_r", 0) > 0),
                        "losses": sum(1 for r in rows if r.get("final") and r.get("pnl_r", 0) <= 0),
                        "net_r": round(sum(r.get("pnl_r", 0) for r in rows), 2),
                        "net_rs": round(sum(r.get("pnl_rs", 0) for r in rows)), "rows": rows})
        return out

    # ------------------------------------------------------------ replay (one day or the last week)
    def _intraday_month(self):
        """~1 month of clean 5-minute candles for the universe (cached 15 minutes)."""
        c = self._wk_cache
        if c and time.time() - c[0] < 900:
            return c[1]
        data = {s: clean5(df) for s, df in yahoo_many(SYMBOLS + INDICES, "5m", "1mo").items()}
        if "NIFTY" not in data or len(data) < 0.5 * len(SYMBOLS):
            raise RuntimeError("Could not download 5-minute history (Yahoo) - try again in a minute")
        self._wk_cache = (time.time(), data)
        return data

    @staticmethod
    def completed_days(data, n):
        days = sorted(set(data["NIFTY"].index.date))
        now = now_ist()
        done = [d for d in days if d < now.date() or now.time() >= CLOSE_T]
        return done[-n:]

    @staticmethod
    def _day_frames(data, day):
        src, hist = {}, {}
        for s, df in data.items():
            dates = df.index.date
            prev = sorted({x for x in dates if x < day})[-HIST_SESSIONS:]
            if not prev:
                continue
            hist[s] = df[(dates >= prev[0]) & (dates < day)]
            src[s] = df[dates == day]
        return src, hist

    def start_replay(self, day=None, speed=2.0, week=False):
        """Re-run past sessions candle by candle exactly as the live engine would.
        week=True replays the last 5 completed sessions back to back and keeps a per-day scorecard."""
        if self.replay:
            self.stop_replay()
        data = self._intraday_month()
        days = sorted(set(data["NIFTY"].index.date))
        if week:
            queue = self.completed_days(data, 5)
        else:
            if day:
                day = dt.date.fromisoformat(day)
                if day not in days:
                    raise ValueError(f"No data for {day}")
            else:
                day = self.completed_days(data, 1)[-1]
            queue = [day]
        with self.lock:
            self._saved = (self.session, self.hist, self.today, self.signals, self.pdc, dict(self.quotes))
            self.replay = {"queue": queue, "qi": 0, "data": data, "speed": float(speed), "week": bool(week),
                           "results": [], "done": False, "next": 0, "pending": False,
                           "clock": now_ist(), "day": queue[0]}
            self._replay_day(queue[0])
        self.log(f"REPLAY started: {', '.join(str(d) for d in queue)}" if week else f"REPLAY of {queue[0]} started")

    def _replay_day(self, day):
        rp = self.replay
        src, hist = self._day_frames(rp["data"], day)
        times = sorted(src["NIFTY"].index)
        with self.lock:
            self.session, self.hist, self.signals = day, hist, {}
            self.today = {s: d.iloc[:0] for s, d in src.items()}
            self.pdc = {}
            for s in SYMBOLS + INDICES:
                d = self._completed_d1(s, day)
                if d is not None and len(d):
                    self.pdc[s] = float(d["close"].iat[-1])
            self.quotes = {}
            rp.update({"day": day, "src": src, "times": times, "i": 0,
                       "clock": pd.Timestamp(times[0]).to_pydatetime()})

    def stop_replay(self):
        if not self.replay:
            return
        with self.lock:
            (self.session, self.hist, self.today, self.signals, self.pdc, self.quotes) = self._saved
            self.replay = None
        self.log("Replay stopped - back to today's session")

    def _summary(self, shown):
        closed = [r for r in shown if r.get("final")]
        return {"signals": len(shown), "open": sum(1 for r in shown if r["status"] in ("OPEN", "T1 HIT")),
                "wins": sum(1 for r in closed if r.get("pnl_r", 0) > 0),
                "losses": sum(1 for r in closed if r.get("pnl_r", 0) <= 0),
                "net_r": round(sum(r.get("pnl_r", 0) for r in shown if "pnl_r" in r), 2),
                "net_rs": round(sum(r.get("pnl_rs", 0) for r in shown))}

    def _replay_step(self):
        rp = self.replay
        if not rp or "times" not in rp or rp["done"] or time.time() < rp["next"]:
            return  # start_replay() is still loading the first day
        if rp["pending"]:
            rp["pending"] = False
            rp["qi"] += 1
            self._replay_day(rp["queue"][rp["qi"]])
            self.log(f"REPLAY day {rp['qi'] + 1}/{len(rp['queue'])}: {rp['day']}")
            return
        if rp["i"] >= len(rp["times"]):
            rp["clock"] = rp["clock"].replace(hour=15, minute=30)
            self._track()
            shown, _ = self.visible()
            s = self._summary(shown)
            n = self.today.get("NIFTY")
            s["day"] = str(rp["day"])
            s["nifty"] = round((float(n["close"].iat[-1]) / self.pdc["NIFTY"] - 1) * 100, 2) \
                if n is not None and len(n) and self.pdc.get("NIFTY") else None
            rp["results"].append(s)
            self.log(f"REPLAY {rp['day']} done: {s['signals']} signals, {s['wins']}W/{s['losses']}L, "
                     f"{s['net_r']:+.2f}R, Rs {s['net_rs']:+,}")
            if rp["qi"] + 1 < len(rp["queue"]):
                rp["pending"] = True
                rp["next"] = time.time() + 4
            else:
                rp["done"] = True
                if rp["week"]:
                    tot = sum(x["net_r"] for x in rp["results"])
                    self.log(f"WEEK REPLAY finished: {tot:+.2f}R, Rs {sum(x['net_rs'] for x in rp['results']):+,}")
                else:
                    self.log("Replay finished")
            return
        t = rp["times"][rp["i"]]
        rp["i"] += 1
        boundary = t + pd.Timedelta(minutes=5)
        with self.lock:
            for s, df in rp["src"].items():
                part = df[df.index <= t]
                self.today[s] = part
                if len(part):
                    self._quote(s, float(part["close"].iat[-1]), part.index[-1])
        rp["clock"] = boundary.to_pydatetime()
        if boundary.time() <= EVAL_UNTIL:
            self._evaluate()
            pace = rp["speed"]
        else:
            pace = rp["speed"] / 4
        self._track()
        rp["next"] = time.time() + pace

    def _replay_info(self):
        rp = self.replay
        if not rp:
            return None
        return {"day": str(rp["day"]), "clock": str(rp["clock"]), "done": rp["done"], "speed": rp["speed"],
                "week": rp["week"], "qi": rp["qi"], "ndays": len(rp["queue"]), "results": rp["results"],
                "days": [str(d) for d in rp["queue"]],
                "pct": round(100 * (rp["qi"] + rp.get("i", 0) / max(len(rp.get("times") or ()), 1)) / len(rp["queue"]))}

    # ------------------------------------------------------------ week review (instant self-analysis)
    def _week_status(self):
        w = self.week
        if not w:
            return None
        return {"busy": w.get("busy"), "progress": w.get("progress"), "asof": w.get("asof"),
                "error": w.get("error")}

    def start_week_review(self, days=5):
        if self.pool is None:
            raise RuntimeError("Engine is still starting")
        if self.week and self.week.get("busy"):
            return
        self.week = {"busy": True, "progress": "Downloading 5-minute history ..."}
        threading.Thread(target=self._week_review, args=(int(days),), daemon=True).start()

    def week_result(self):
        return (self.week or {}).get("result")

    def _preopen_bias(self, days):
        """Global bias known before 09:15 on each day (prior US close, crude, rupee, VIX)."""
        try:
            from .research_global import bias_score, cue_table
            raw = yahoo_many(["^GSPC", "BZ=F", "INR=X", "^VIX"], "1d", "3mo")
            g = {k: raw[v] for k, v in (("SPX", "^GSPC"), ("CRUDE", "BZ=F"), ("USDINR", "INR=X"),
                                        ("VIX", "^VIX")) if v in raw}
            c = cue_table(g, pd.to_datetime([str(d) for d in days]))
            b = bias_score(c)
            return {d: float(b.iloc[i]) for i, d in enumerate(days)}
        except Exception:
            return {}

    def _week_review(self, ndays):
        try:
            data = self._intraday_month()
            dlist = self.completed_days(data, ndays)
            bias = self._preopen_bias(dlist)
            st = self.settings
            minp, cap = GRADE_PTS.get(st["min_grade"], 4), int(st["max_signals"])
            trades, days_out = [], []
            for di, day in enumerate(dlist):
                self.week["progress"] = f"Scanning {day} ({di + 1}/{len(dlist)}) ..."
                src, hist = self._day_frames(data, day)
                nifty = pd.concat([hist["NIFTY"], src["NIFTY"]])
                nd1 = self._completed_d1("NIFTY", day)
                n_ret5 = float((nd1["close"].iat[-1] / nd1["close"].iat[-6] - 1) * 100) \
                    if nd1 is not None and len(nd1) > 6 else None
                jobs = []
                for s in SYMBOLS:
                    td, h, d1 = src.get(s), hist.get(s), self._completed_d1(s, day)
                    if td is None or not len(td) or h is None or d1 is None or len(d1) < 60:
                        continue
                    jobs.append((s, pd.concat([h, td]), d1.iloc[-400:], nifty, day, n_ret5))
                first = {}
                for sym, recs in self.pool.map(_eval, jobs, chunksize=3):
                    for r in recs:
                        if "error" in r:
                            continue
                        key = (sym, r["side"], r.get("session", "S1"))
                        if key not in first or r["time"] < first[key]["time"]:
                            first[key] = {**r, "sym": sym}
                sig = sorted(first.values(), key=lambda r: (r["time"], -r["points"]))
                s1 = [r for r in sig if r.get("session", "S1") == "S1" and r["points"] >= minp][:cap]
                s2 = [r for r in sig if r.get("session") == "S2"][:cap]
                n = src["NIFTY"]
                n_pdc = float(nd1["close"].iat[-1]) if nd1 is not None and len(nd1) else float(n["open"].iat[0])
                n_oc = (float(n["close"].iat[-1]) / float(n["open"].iat[0]) - 1) * 100
                n_chg = (float(n["close"].iat[-1]) / n_pdc - 1) * 100
                n_rng = (float(n["high"].max()) / float(n["low"].min()) - 1) * 100
                dtype = "Trend up" if n_oc >= 0.4 else ("Trend down" if n_oc <= -0.4 else "Range")
                b = bias.get(day)
                bside = 0 if b is None else (1 if b >= 0.5 else (-1 if b <= -0.5 else 0))
                day_tr = []
                for r in sorted(s1 + s2, key=lambda r: r["time"]):
                    t = simulate_trade(r, src[r["sym"]], n)
                    if t is None:
                        continue
                    t.update({"day": str(day), "dtype": dtype,
                              "with_day": "with NIFTY day" if (n_oc * r["side"] > 0) else "against NIFTY day",
                              "bias": "with global bias" if bside == r["side"] else
                              ("against global bias" if bside else "neutral global bias")})
                    risk = max(t["risk"], 0.05)
                    qty = max(0, min(int(st["risk_per_trade"] // risk),
                                     int(st["capital"] * st["leverage"] // t["entry"]) if t["entry"] else 0))
                    t["qty"] = qty
                    t["pnl_rs"] = round((t["exit"] - t["fill"]) * t["side"] * qty -
                                        (round_trip_cost(t["fill"], t["exit"], qty) if qty else 0))
                    day_tr.append(t)
                trades += day_tr
                days_out.append({"day": str(day), "dow": day.strftime("%a"), "nifty_chg": round(n_chg, 2),
                                 "nifty_oc": round(n_oc, 2), "nifty_range": round(n_rng, 2), "dtype": dtype,
                                 "bias": None if b is None else round(b, 2), **_agg(day_tr)})
            res = {"days": days_out, "trades": trades, "total": _agg(trades),
                   "variants": _variants(trades), "groups": _groups(trades),
                   "lessons": _lessons(trades, days_out), "asof": now_ist().strftime("%d %b %H:%M"),
                   "settings": {"min_grade": st["min_grade"], "risk_per_trade": st["risk_per_trade"]}}
            self.week = {"busy": False, "result": res, "asof": res["asof"], "progress": "done"}
            tt = res["total"]
            self.log(f"Week review ({len(dlist)} sessions): {tt['n']} trades, {tt['wins']}W/{tt['losses']}L, "
                     f"{tt['net_r']:+.2f}R, Rs {tt['net_rs']:+,}")
        except Exception as e:
            self.week = {"busy": False, "error": str(e), "progress": "failed"}
            self.log(f"Week review failed: {e}", "error")

    # ------------------------------------------------------------ main loop
    def _loop(self):
        last_save = 0
        while True:
            try:
                if self.replay:
                    self._replay_step()
                    time.sleep(0.2)
                    continue
                now = now_ist()
                if self.session != now.date() and now.time() >= dt.time(8, 0) and is_trading_day(now.date()):
                    self.log("New trading day - reloading history")
                    self._refresh_daily()
                    self._load_intraday(now.date())
                    self._swing_scan()
                t = now.time()
                if is_trading_day(now.date()) and OPEN_T < t <= dt.time(15, 31):
                    boundary = bar_floor(now)
                    delay = 1.5 if (self.mode == "LIVE" and not self.need_refill) else 6
                    if boundary != self.last_boundary and (now - boundary).total_seconds() >= delay:
                        self.last_boundary = boundary
                        self._close_bars(boundary)
                        if boundary.time() <= EVAL_UNTIL:
                            self._evaluate()
                self._track()
                if self.mode == "DEMO" and is_trading_day(now.date()) and OPEN_T <= t <= CLOSE_T \
                        and int(time.time()) % 15 == 0:
                    self._poll_quotes()
                if t >= dt.time(15, 40) and self.daily_done != now.date() and is_trading_day(now.date()):
                    self.daily_done = now.date()
                    self.refresh_swing()
                if time.time() - last_save > 5:
                    self._save()
                    last_save = time.time()
            except Exception as e:
                self.log(f"Engine loop error: {e}", "error")
                time.sleep(2)
            time.sleep(0.5)

    def _poll_quotes(self):
        syms = INDICES + sorted({r["sym"] for r in self.signals.values() if not r.get("final")})
        data = yahoo_many(syms, "1m", "1d", workers=8)
        for s, df in data.items():
            if len(df):
                self._quote(s, float(df["close"].iat[-1]), df.index[-1])
