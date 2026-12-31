"""Unit tests: paper v2 beside current. Fake engine, no network/orders.
Run: python3 test_paper_v2.py"""
import datetime as dt
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pandas as pd  # noqa: E402
import paper_variant  # noqa: E402
import paper_v2  # noqa: E402
from paper_variant import PaperVariant  # noqa: E402
from paper_v2 import PaperV2  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAY = dt.datetime.now(IST).date()
TMP = tempfile.mkdtemp()
paper_variant.HERE = TMP
os.makedirs(os.path.join(TMP, "data"), exist_ok=True)
sent = []


def bars(start_close, drift=0.001, n=6, vol=1000):
    idx = pd.date_range(dt.datetime.combine(DAY, dt.time(9, 15), tzinfo=IST),
                        periods=n, freq="5min")
    closes = [start_close * (1 + drift) ** i for i in range(n)]
    return pd.DataFrame({"open": closes, "high": [c * 1.001 for c in closes],
                         "low": [c * 0.999 for c in closes], "close": closes,
                         "volume": [vol] * n}, index=idx)


class Engine:
    def __init__(self, signals):
        self.signals = signals
        self.today = {"NIFTY": bars(25000, 0.0012)}
        for s in signals.values():
            self.today.setdefault(s["sym"], bars(1000, 0.001))
        self.d1 = {}

    def sized(self, r):
        out = dict(r)
        out["qty"] = 10
        out["costs_rs"] = r.get("_cost_rs", 80)
        return out


def sig(sym, side=1, session="S1", strat="ORB", points=4, star=False,
        entry=1000.0, sl=990.0, cost=80, time="09:40"):
    t = dt.datetime.combine(DAY, dt.time.fromisoformat(time), tzinfo=IST)
    return {"sym": sym, "side": side, "session": session, "strat": strat,
            "points": points, "grade": "A", "star": star, "rvol": 2.0,
            "chg": 1.0 * side, "entry": entry, "sl": sl,
            "t1": entry + 10 * side, "t2": entry + 15 * side,
            "_cost_rs": cost, "time": t.isoformat(), "final": False}


def run(cls, signals):
    sent.clear()
    v = cls(lambda text: sent.append(text) or True,
            lambda r: f"{r['sym']} fmt")
    # fresh state per test
    v.state = {"decisions": {}, "accepted": []}
    eng = Engine(signals)
    v.process(eng)
    return v, eng


fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# max2 same-side S1: 3 BUY S1 same bar -> 2 accepted
s = {f"s{i}": sig(f"AAA{i}") for i in range(3)}
v, _ = run(PaperV2, s)
check("max2 same-side S1", len(v.state["accepted"]) == 2)
check("v2 label sent", any("PAPER V2" in t for t in sent))
check("shadow logged", all(
    d.get("shadow") is not None and "poc_dist_pct" in d["shadow"]
    for d in v.state["decisions"].values()))

# current paper still allows 3 same-side + star penalty unchanged
v, _ = run(PaperVariant, {f"s{i}": sig(f"AAA{i}") for i in range(3)})
check("current allows 3", len(v.state["accepted"]) == 3)
check("current star penalty 0.5", PaperVariant.STAR_PENALTY == 0.5
      and PaperV2.STAR_PENALTY == 0.0)

# S2 ORB dropped, S2 PDB kept
v, _ = run(PaperV2, {"a": sig("BBB", session="S2", strat="ORB", time="11:05"),
                     "b": sig("CCC", session="S2", strat="PDB", time="11:10")})
check("S2 ORB dropped", not v.state["decisions"]["a"]["accepted"])
check("S2 PDB kept", v.state["decisions"]["b"]["accepted"])

# cost gate: cost 200 = 20% of risk rejected; tight stop 0.1% rejected
v, _ = run(PaperV2, {"a": sig("DDD", cost=200),
                     "b": sig("EEE", sl=999.0, time="09:45")})
check("cost>15% rejected", not v.state["decisions"]["a"]["accepted"])
check("stop<0.30% rejected", not v.state["decisions"]["b"]["accepted"])

# grade/regime inheritance: S1 points<3 rejected
v, _ = run(PaperV2, {"a": sig("FFF", points=2)})
check("S1 grade<B rejected", not v.state["decisions"]["a"]["accepted"])

# ranking no star penalty: star signal same points wins/ties score
s = {"a": sig("GGG", star=True), "b": sig("HHH", star=False)}
v, _ = run(PaperV2, s)
check("no star penalty score equal",
      v.state["decisions"]["a"]["score"] == v.state["decisions"]["b"]["score"])

# restart duplicate safety: reprocess same engine, no new decisions/sends
before = len(sent)
v.process(Engine(s))
check("restart no duplicates", len(sent) == before
      and len(v.state["accepted"]) == 2)

# isolation: v2 process raising does not touch current (runner try/except
# pattern) and broken sized() does not crash v2 decide
class Broken(Engine):
    def sized(self, r):
        raise RuntimeError("boom")


sent.clear()
v2 = PaperV2(lambda t: sent.append(t) or True, lambda r: "x")
v2.state = {"decisions": {}, "accepted": []}
try:
    v2.process(Broken({"a": sig("III")}))
    ok = True
except Exception:
    ok = False
check("broken sized isolated in cost gate", ok)

# summary comparison fields
summ = v2.summary(Broken({"a": sig("III")}))
check("summary has accepted/skipped", "accepted" in summ and "skipped" in summ)

print(f"\n{10 - len(fails)}/10 checks passed" if not fails else f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
