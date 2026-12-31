"""Paper V2 beside current paper variant (approved by Phani 2026-12-31).

v2 = current paper (S1 grade>=B, mild regime gate, allocator max3/day,
max3 concurrent, -Rs2,000 daily stop, no time-stop) PLUS, exactly as
backtested 31 Dec 2026 (59 sessions: 96 trades, 1.63/day, 61.5% win,
+0.446R, PF 2.16; workspace/tradeking-v2/strategy_v2.py):
- max 2 same-side S1 concurrent positions
- drop S2 ORB (dead setup)
- ranking WITHOUT gap-fade star penalty (star kept)
- cost/risk gate: reject estimated round-trip cost > 15% of Rs1,000
  risk, and stop distance < 0.30% of entry
Wrapper only: never modifies tk/*.py or main/current Telegram streams.
Accepted labelled PAPER V2. Decisions persist in
data/paper_v2_YYYY-MM-DD.json (restart-safe, no duplicates).
Shadow-logs 4 pre-registered hypotheses per signal (log only):
NIFTY gap-down day, POC distance, EMA alignment, 09:30 watchlist.
"""
import datetime as dt

from paper_variant import PaperVariant, _vwap

MAX_SAME_SIDE_S1 = 2
MAX_COST_PCT_RISK = 15.0
MIN_RISK_PCT = 0.30
RISK_RS = 1000.0


class PaperV2(PaperVariant):
    STATE_PREFIX = "paper_v2"
    LABEL = "🧪 PAPER V2"
    LOG_TAG = "paper-v2"
    STAR_PENALTY = 0.0

    def _extra_decide(self, engine, r):
        if r.get("session") == "S2" and r.get("strat") == "ORB":
            return False, "S2 ORB dropped (v2)"
        entry = float(r.get("entry") or 0)
        sl = float(r.get("sl") or 0)
        if entry > 0:
            risk_pct = abs(entry - sl) / entry * 100
            if risk_pct < MIN_RISK_PCT:
                return False, f"stop {risk_pct:.2f}% < 0.30% (v2 cost gate)"
        # Estimated round-trip cost as % of Rs1,000 risk (backtest def:
        # cost_rs/10). Live estimate from engine sizing (entry->T2);
        # if unavailable, do not block on missing data.
        try:
            sized = engine.sized(r) if hasattr(engine, "sized") else {}
            cost_rs = float(sized.get("costs_rs") or 0)
        except Exception:
            cost_rs = 0.0
        if cost_rs > 0:
            cost_pct = cost_rs / RISK_RS * 100
            if cost_pct > MAX_COST_PCT_RISK:
                return False, f"cost {cost_pct:.0f}% of risk > 15% (v2)"
        return None

    def _allocator_extra(self, engine, r):
        if r.get("session", "S1") != "S1":
            return None
        signals = getattr(engine, "signals", {}) or {}
        side = int(r.get("side", 1))
        same = 0
        for sid in self.state["accepted"]:
            s = signals.get(sid, {})
            if (not s.get("final") and s.get("session", "S1") == "S1"
                    and int(s.get("side", 1)) == side):
                same += 1
        if same >= MAX_SAME_SIDE_S1:
            return False, "max 2 same-side S1 concurrent (v2)"
        return None

    # ---- shadow-log hypotheses (never filter) ----
    def _shadow(self, engine, r, sig_time):
        out = {"nifty_gap_down_day": None, "poc_dist_pct": None,
               "ema_aligned": None, "watchlist_0930": None}
        for key, fn in (("nifty_gap_down_day", self._gap_down),
                        ("poc_dist_pct", self._poc_dist),
                        ("ema_aligned", self._ema_aligned),
                        ("watchlist_0930", self._watchlist)):
            try:
                out[key] = fn(engine, r, sig_time)
            except Exception:
                out[key] = None
        return out

    def _gap_down(self, engine, r, sig_time):
        today = getattr(engine, "today", {}) or {}
        n = today.get("NIFTY")
        d1 = (getattr(engine, "d1", {}) or {}).get("NIFTY")
        if n is None or not len(n) or d1 is None or not len(d1):
            return None
        prev = d1[d1.index.date < sig_time.date()]
        if not len(prev):
            return None
        gap = (float(n["open"].iat[0]) / float(prev["close"].iat[-1]) - 1) * 100
        return {"gap_pct": round(gap, 2), "gap_down_le_-0.5": bool(gap <= -0.5)}

    def _bars(self, engine, r, sig_time):
        today = getattr(engine, "today", {}) or {}
        bars = today.get(r.get("sym"))
        if bars is None or not len(bars):
            return None
        b = bars[bars.index <= sig_time]
        return b if len(b) else None

    def _poc_dist(self, engine, r, sig_time):
        b = self._bars(engine, r, sig_time)
        if b is None or len(b) < 3:
            return None
        tp = ((b["high"] + b["low"] + b["close"]) / 3).astype(float)
        vol = b["volume"].astype(float)
        if vol.sum() <= 0:
            return None
        bins = {}
        for price, v in zip(tp, vol):
            key = round(price / (price * 0.001)) if price else 0  # 0.1% bins
            bins.setdefault(key, [0.0, 0.0])
            bins[key][0] += price * v
            bins[key][1] += v
        poc = max(bins.values(), key=lambda x: x[1])
        poc_price = poc[0] / poc[1] if poc[1] else None
        if not poc_price:
            return None
        close = float(b["close"].iat[-1])
        return round((close / poc_price - 1) * 100 * int(r.get("side", 1)), 2)

    def _ema_aligned(self, engine, r, sig_time):
        b = self._bars(engine, r, sig_time)
        if b is None or len(b) < 21:
            return None
        close = b["close"].astype(float)
        ema9 = float(close.ewm(span=9, adjust=False).mean().iat[-1])
        ema21 = float(close.ewm(span=21, adjust=False).mean().iat[-1])
        c = float(close.iat[-1])
        side = int(r.get("side", 1))
        aligned = (c > ema9 > ema21) if side == 1 else (c < ema9 < ema21)
        return bool(aligned)

    def _watchlist(self, engine, r, sig_time):
        """09:30 RS+volume top-10 membership (approx: RS from open +
        volume share rank; cached per day). None if data unavailable."""
        cache = getattr(self, "_wl_cache", None)
        if cache is None:
            cache = self._wl_cache = {}
        day = sig_time.date()
        if day not in cache:
            today = getattr(engine, "today", {}) or {}
            n = today.get("NIFTY")
            if n is None or not len(n):
                return None
            cutoff = dt.datetime.combine(
                day, dt.time(9, 30), tzinfo=sig_time.tzinfo)
            nb = n[n.index <= cutoff]
            if not len(nb):
                return None
            n_chg = (float(nb["close"].iat[-1])
                     / float(nb["open"].iat[0]) - 1) * 100
            rows = []
            for sym, bars in today.items():
                if sym in ("NIFTY", "BANKNIFTY") or bars is None or not len(bars):
                    continue
                b = bars[bars.index <= cutoff]
                if len(b) < 2:
                    continue
                chg = (float(b["close"].iat[-1])
                       / float(b["open"].iat[0]) - 1) * 100
                rows.append((sym, abs(chg - n_chg), float(b["volume"].sum())))
            if len(rows) < 10:
                return None
            by_rs = {s: i for i, (s, _, _) in
                     enumerate(sorted(rows, key=lambda x: -x[1]))}
            by_vol = {s: i for i, (s, _, _) in
                      enumerate(sorted(rows, key=lambda x: -x[2]))}
            ranked = sorted(rows, key=lambda x: by_rs[x[0]] + by_vol[x[0]])
            cache[day] = {s for s, _, _ in ranked[:10]}
        return r.get("sym") in cache[day]
