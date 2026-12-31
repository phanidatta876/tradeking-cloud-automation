"""Paper variant beside the old TradeKing logic (approved by Phani 2026-12-31).

Mild regime gate + ranking allocator, NO time-stop (backtest 31 Dec 2026:
59 sessions, 2.17 trades/day, 60% win, +0.341R/trade, PF 1.85).
Wrapper only: reads engine signals, never modifies tk/*.py or the main
Telegram stream. Accepted paper signals are labelled PAPER VARIANT.

Rules (exactly as backtested):
- S1 only grade >= B (points >= 3); S2 all.
- Regime gate (S1 only): NIFTY move from open in trade direction >= 0.15%,
  NIFTY on trade side of its VWAP, breadth >= 55% of universe above own
  VWAP (mirror for SELL), all measured at the signal bar.
- Allocator: max 3 accepted/day, max 3 concurrent open (Rs3,000 open risk),
  stop for the day after -Rs2,000 realised paper PnL. Same-bar signals
  ranked by points + RVOL + relative strength - gap-fade star.
Decisions persist in data/paper_variant_YYYY-MM-DD.json so restarts
never re-decide or duplicate.
"""
import datetime as dt
import json
import os

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HERE = os.path.dirname(os.path.abspath(__file__))
MAX_DAY = 3
MAX_CONC = 3
DAILY_STOP = -2000


def _vwap(bars):
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    v = bars["volume"].replace(0, float("nan")).fillna(1.0)
    return float((tp * v).sum() / v.sum())


class PaperVariant:
    STATE_PREFIX = "paper_variant"
    LABEL = "🧪 PAPER VARIANT (mild regime + allocator)"
    LOG_TAG = "paper"
    STAR_PENALTY = 0.5

    def __init__(self, send_telegram, fmt_signal):
        self.send = send_telegram
        self.fmt = fmt_signal
        self.date = dt.datetime.now(IST).date()
        self.path = os.path.join(
            HERE, "data", f"{self.STATE_PREFIX}_{self.date:%F}.json")
        try:
            self.state = json.load(open(self.path))
        except Exception:
            self.state = {"decisions": {}, "accepted": []}

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f, indent=1, default=str)
        os.replace(tmp, self.path)

    def _regime(self, engine, sig_time):
        """(nifty_from_open %, nifty_vs_vwap %, breadth % above VWAP) at sig bar."""
        today = getattr(engine, "today", {}) or {}
        n = today.get("NIFTY")
        if n is None or not len(n):
            return None
        nb = n[n.index <= sig_time]
        if not len(nb):
            return None
        n_open = float(nb["open"].iat[0])
        n_close = float(nb["close"].iat[-1])
        n_from_open = (n_close / n_open - 1) * 100
        n_vs_vwap = (n_close / _vwap(nb) - 1) * 100
        above = total = 0
        for sym, bars in today.items():
            if sym in ("NIFTY", "BANKNIFTY") or bars is None or not len(bars):
                continue
            b = bars[bars.index <= sig_time]
            if len(b):
                total += 1
                above += 1 if float(b["close"].iat[-1]) > _vwap(b) else 0
        breadth = above / total * 100 if total else 50.0
        return n_from_open, n_vs_vwap, breadth

    def process(self, engine):
        """Decide any not-yet-decided engine signals. Returns list of
        (signal_id, accepted, reason) decided in this call."""
        signals = getattr(engine, "signals", {}) or {}
        pending = [(sid, r) for sid, r in signals.items()
                   if sid not in self.state["decisions"]]
        if not pending:
            return []
        # group by signal bar so same-bar cluster is ranked together
        pending.sort(key=lambda x: x[1].get("time", ""))
        decided = []
        i = 0
        while i < len(pending):
            bar_time = pending[i][1].get("time")
            group = []
            while i < len(pending) and pending[i][1].get("time") == bar_time:
                group.append(pending[i])
                i += 1
            try:
                sig_time = dt.datetime.fromisoformat(str(bar_time))
            except Exception:
                sig_time = dt.datetime.now(IST)
            regime = self._regime(engine, sig_time)
            scored = []
            for sid, r in group:
                side = int(r.get("side", 1))
                n_chg = regime[0] if regime else 0.0
                rs = (float(r.get("chg", 0) or 0) - n_chg) * side
                score = (float(r.get("points", 0))
                         + min(float(r.get("rvol", 0) or 0), 3) * 0.5
                         + max(min(rs, 2), -1) * 0.25
                         - (self.STAR_PENALTY if r.get("star") else 0))
                scored.append((score, sid, r))
            scored.sort(key=lambda x: -x[0])
            for score, sid, r in scored:
                ok, reason = self._decide(engine, r, regime)
                self.state["decisions"][sid] = {
                    "accepted": ok, "reason": reason, "score": round(score, 2),
                    "sym": r.get("sym"), "session": r.get("session"),
                    "grade": r.get("grade"), "time": str(bar_time),
                    "regime": [round(x, 2) for x in regime] if regime else None,
                    "shadow": self._shadow(engine, r, sig_time),
                    "sent": False}
                if ok:
                    self.state["accepted"].append(sid)
                decided.append((sid, ok, reason))
                print(f"[{self.LOG_TAG}] {r.get('sym')} {r.get('session')} grade "
                      f"{r.get('grade')} score={score:.2f} -> "
                      f"{'ACCEPT' if ok else 'skip'} ({reason})", flush=True)
            self._save()
        # send accepted paper signals not yet confirmed sent
        for sid in self.state["accepted"]:
            rec = self.state["decisions"].get(sid, {})
            if rec.get("sent"):
                continue
            r = signals.get(sid)
            if r is None:
                continue
            try:
                sized = engine.sized(r) if hasattr(engine, "sized") else r
            except Exception:
                sized = r
            text = (f"{self.LABEL} — "
                    "paper only, beside main signals\n" + self.fmt(sized))
            if self.send(text):
                rec["sent"] = True
                self._save()
        return decided

    def _shadow(self, engine, r, sig_time):
        """Shadow-log hypotheses (log only, never filters). Base: none."""
        return None

    def _extra_decide(self, engine, r):
        """Subclass gates after grade/regime, before allocator.
        Return (ok, reason) or None to continue."""
        return None

    def _allocator_extra(self, engine, r):
        """Subclass allocator caps. Return (ok, reason) or None."""
        return None

    def _decide(self, engine, r, regime):
        session = r.get("session", "S1")
        side = int(r.get("side", 1))
        if session == "S1" and int(r.get("points", 0)) < 3:
            return False, "S1 grade below B"
        if session == "S1":
            if regime is None:
                return False, "regime data unavailable"
            n_from_open, n_vs_vwap, breadth = regime
            if n_from_open * side < 0.15:
                return False, f"NIFTY move {n_from_open:+.2f}% < 0.15% gate"
            if n_vs_vwap * side <= 0:
                return False, "NIFTY wrong side of VWAP"
            if side == 1 and breadth < 55:
                return False, f"breadth {breadth:.0f}% < 55%"
            if side == -1 and breadth > 45:
                return False, f"breadth {breadth:.0f}% > 45% for SELL"
        extra = self._extra_decide(engine, r)
        if extra is not None:
            return extra
        if len(self.state["accepted"]) >= MAX_DAY:
            return False, f"allocator: already {MAX_DAY} paper trades today"
        signals = getattr(engine, "signals", {}) or {}
        open_now = realized = 0
        for sid in self.state["accepted"]:
            s = signals.get(sid, {})
            if s.get("final"):
                realized += float(s.get("pnl_rs", 0) or 0)
            else:
                open_now += 1
        if realized <= DAILY_STOP:
            return False, f"daily paper stop ({realized:+.0f})"
        if open_now >= MAX_CONC:
            return False, f"allocator: {MAX_CONC} paper trades already open"
        alloc = self._allocator_extra(engine, r)
        if alloc is not None:
            return alloc
        return True, "regime+allocator pass"

    def summary(self, engine):
        signals = getattr(engine, "signals", {}) or {}
        rows = [signals[sid] for sid in self.state["accepted"] if sid in signals]
        final = [r for r in rows if r.get("final")]
        pnl = sum(float(r.get("pnl_rs", 0) or 0) for r in final)
        wins = sum(1 for r in final if float(r.get("pnl_rs", 0) or 0) > 0)
        skipped = sum(1 for d in self.state["decisions"].values()
                      if not d["accepted"])
        return (f"{self.LABEL} today: {len(rows)} accepted "
                f"({wins}W/{len(final) - wins}L closed, Rs{pnl:+,.0f}), "
                f"{skipped} skipped by regime/allocator.")
