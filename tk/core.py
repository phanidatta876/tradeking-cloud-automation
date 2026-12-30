"""Shared constants, NSE universe, India time and indicators."""
import datetime as dt
import os
import sys

import numpy as np
import pandas as pd

try:
    import truststore  # Windows certificate store, needed behind company TLS inspection
    truststore.inject_into_ssl()
except ImportError:
    pass

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OPEN = dt.time(9, 15)
CLOSE = dt.time(15, 30)
SQUARE_OFF = dt.time(15, 15)

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(APP_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

# Liquid NSE large/mid caps (F&O names: tight spreads, real intraday range).
UNIVERSE = [
    "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "SBIN", "AXISBANK", "KOTAKBANK",
    "LT", "ITC", "BHARTIARTL", "HINDUNILVR", "BAJFINANCE", "MARUTI", "TMPV", "TATASTEEL",
    "SUNPHARMA", "ADANIENT", "ADANIPORTS", "WIPRO", "HCLTECH", "TECHM", "ULTRACEMCO",
    "TITAN", "ASIANPAINT", "NTPC", "POWERGRID", "ONGC", "COALINDIA", "JSWSTEEL",
    "HINDALCO", "BPCL", "GRASIM", "INDUSINDBK", "BANKBARODA", "PNB", "CANBK", "DLF",
    "VEDL", "TATAPOWER", "BEL", "HAL", "TRENT", "ETERNAL", "JIOFIN", "BAJAJFINSV",
    "CIPLA", "DRREDDY", "EICHERMOT", "HEROMOTOCO", "M&M", "BAJAJ-AUTO", "NESTLEIND",
    "BRITANNIA", "APOLLOHOSP", "DIVISLAB", "SHRIRAMFIN", "SBILIFE", "HDFCLIFE",
    "TATACONSUM", "PIDILITIND", "SIEMENS", "GODREJCP", "DABUR", "HAVELLS",
    "AMBUJACEM", "INDIGO", "IRCTC", "IRFC", "RECLTD", "PFC", "GAIL", "IOC", "SAIL",
    "NMDC", "BHEL", "LUPIN", "AUROPHARMA", "TVSMOTOR", "CHOLAFIN", "MUTHOOTFIN",
    "FEDERALBNK", "IDFCFIRSTB", "AUBANK", "POLYCAB", "DIXON", "PERSISTENT", "COFORGE",
    "MPHASIS", "ABB", "CUMMINSIND", "BOSCHLTD", "ZYDUSLIFE", "TORNTPHARM", "MAXHEALTH",
    "JINDALSTEL", "ADANIGREEN", "LICI", "UPL",
]
INDEX = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK"}


def now_ist():
    return dt.datetime.now(IST)


def yahoo_symbol(sym):
    if sym in INDEX:
        return INDEX[sym]
    if any(ch in sym for ch in "^="):
        return sym                      # already a raw Yahoo symbol (global cues)
    return f"{sym}.NS"


# ---------------------------------------------------------------- indicators
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def atr(df, n=14):
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(),
                    (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def adx(df, n=14):
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus = np.where((up > dn) & (up > 0), up, 0.0)
    minus = np.where((dn > up) & (dn > 0), dn, 0.0)
    a = atr(df, n)
    pdi = 100 * pd.Series(plus, df.index).ewm(alpha=1 / n, adjust=False).mean() / a
    mdi = 100 * pd.Series(minus, df.index).ewm(alpha=1 / n, adjust=False).mean() / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean().fillna(0)


def supertrend(df, n=10, mult=3.0):
    """Returns +1 (up) / -1 (down) direction and the trailing line."""
    a = atr(df, n).values
    hl2 = ((df["high"] + df["low"]) / 2).values
    close = df["close"].values
    ub, lb = hl2 + mult * a, hl2 - mult * a
    fu, fl = ub.copy(), lb.copy()
    d = np.ones(len(df))
    line = np.zeros(len(df))
    for i in range(1, len(df)):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or close[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or close[i - 1] < fl[i - 1]) else fl[i - 1]
        if d[i - 1] == 1:
            d[i] = -1 if close[i] < fl[i] else 1
        else:
            d[i] = 1 if close[i] > fu[i] else -1
        line[i] = fl[i] if d[i] == 1 else fu[i]
    return pd.Series(d, df.index), pd.Series(line, df.index)


def vwap_day(day):
    """Session VWAP for one day's intraday bars."""
    tp = (day["high"] + day["low"] + day["close"]) / 3
    v = day["volume"].replace(0, np.nan).fillna(1.0)
    return (tp * v).cumsum() / v.cumsum()


def tick_round(x, side=None, tick=0.05):
    """Round to NSE tick (0.05). side='down'/'up' for conservative stops."""
    q = x / tick
    q = np.floor(q + 1e-9) if side == "down" else np.ceil(q - 1e-9) if side == "up" else np.round(q)
    return round(float(q * tick), 2)


# ---------------------------------------------------------------- costs
def round_trip_cost(entry, exit_, qty, intraday=True):
    """Approximate Angel One equity charges (Rs) for one buy+sell round trip."""
    buy, sell = entry * qty, exit_ * qty
    turnover = buy + sell
    brokerage = min(20.0, 0.001 * buy) + min(20.0, 0.001 * sell)
    if intraday:
        stt, stamp = 0.00025 * sell, 0.00003 * buy
    else:  # delivery
        stt, stamp = 0.001 * turnover, 0.00015 * buy
    exch = 0.0000297 * turnover
    sebi = 0.000001 * turnover
    gst = 0.18 * (brokerage + exch + sebi)
    return brokerage + stt + stamp + exch + sebi + gst
