"""Build the research dataset: every raw setup trigger with simulated outcomes."""
import time

import pandas as pd

from .backtest import simulate
from .core import DATA_DIR, UNIVERSE
from .data import cached
from .strategies import prepare, triggers


def build_frames(m5, d1, symbols):
    nifty = m5.get("NIFTY")
    frames = {}
    for s in symbols:
        if s in m5 and s in d1:
            try:
                frames[s] = prepare(m5[s], d1[s], nifty)
            except Exception as e:
                print("prepare failed", s, e)
    return frames


def build(save=True, max_age_h=12):
    t0 = time.time()
    syms = UNIVERSE + ["NIFTY", "BANKNIFTY"]
    m5 = cached("m5_60d", syms, "5m", "60d", max_age_h)
    d1 = cached("d1_3y", syms, "1d", "3y", max_age_h)
    frames = build_frames(m5, d1, [s for s in UNIVERSE if s in m5])
    parts = []
    for s, f in frames.items():
        t = triggers(f)
        if len(t):
            t["sym"] = s
            parts.append(t)
    cands = pd.concat(parts)
    cands = cands[cands["pdc"].notna()]
    cands.index = cands["sym"] + "|" + cands["strat"] + "|" + cands["side"].astype(str) \
        + "|" + cands["time"].astype(str)
    sim = simulate(cands, frames)
    print(f"{len(frames)} stocks, {len(cands)} triggers, {len(sim)} simulated in "
          f"{time.time() - t0:.0f}s")
    if save:
        sim.to_pickle(f"{DATA_DIR}/cands.pkl")
    return sim, frames


if __name__ == "__main__":
    build()
