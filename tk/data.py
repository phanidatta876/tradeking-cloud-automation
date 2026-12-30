"""Market data: Yahoo (backtests, fallback) and Angel One SmartAPI (live)."""
import concurrent.futures as cf
import datetime as dt
import json
import os
import threading
import time
import urllib.parse
import urllib.request

import pandas as pd

from .core import DATA_DIR, IST, yahoo_symbol

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
COLS = ["open", "high", "low", "close", "volume"]


# ================================================================ Yahoo
def yahoo(sym, interval="5m", rng="60d", start=None, end=None):
    """OHLCV DataFrame indexed by IST timestamps (bar start)."""
    q = {"interval": interval, "includePrePost": "false"}
    if start is not None:
        q["period1"], q["period2"] = int(start.timestamp()), int(end.timestamp())
    else:
        q["range"] = rng
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/"
           f"{urllib.parse.quote(yahoo_symbol(sym))}?{urllib.parse.urlencode(q)}")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                res = json.load(r)["chart"]["result"][0]
            break
        except Exception:
            if attempt == 2:
                return pd.DataFrame(columns=COLS)
            time.sleep(1 + attempt)
    ts = res.get("timestamp")
    if not ts:
        return pd.DataFrame(columns=COLS)
    qd = res["indicators"]["quote"][0]
    df = pd.DataFrame({c: qd.get(c) for c in COLS},
                      index=pd.to_datetime(ts, unit="s", utc=True).tz_convert(IST))
    df = df.dropna(subset=["open", "high", "low", "close"])
    df["volume"] = df["volume"].fillna(0)
    if interval in ("1d", "1wk"):
        df.index = df.index.normalize()
        df = df[~df.index.duplicated(keep="last")]
    else:
        t = df.index.time
        df = df[(t >= dt.time(9, 15)) & (t < dt.time(15, 30))]
    return df.astype(float)


def yahoo_many(symbols, interval="5m", rng="60d", workers=8):
    out = {}
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(yahoo, s, interval, rng): s for s in symbols}
        for f in cf.as_completed(futs):
            df = f.result()
            if len(df):
                out[futs[f]] = df
    return out


def cached(name, symbols, interval, rng, max_age_h=12):
    """Pickle cache of a multi-symbol download in data/."""
    path = os.path.join(DATA_DIR, f"{name}.pkl")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age_h * 3600:
        d = pd.read_pickle(path)
        if set(symbols) <= set(d) | set(d.get("__missing__", [])):
            d.pop("__missing__", None)
            return d
    d = yahoo_many(symbols, interval, rng)
    store = dict(d)
    store["__missing__"] = [s for s in symbols if s not in d]
    pd.to_pickle(store, path)
    return d


# ================================================================ Angel One
SCRIP_MASTER = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
INDEX_TOKENS = {"NIFTY": "99926000", "BANKNIFTY": "99926009"}


def angel_tokens(symbols):
    """symbol -> NSE token from Angel's public scrip master (cached daily)."""
    path = os.path.join(DATA_DIR, "angel_tokens.json")
    today = dt.date.today().isoformat()
    if os.path.exists(path):
        with open(path) as f:
            c = json.load(f)
        if c.get("date") == today and set(symbols) <= set(c["map"]) | set(c.get("missing", [])):
            return c["map"]
    with urllib.request.urlopen(urllib.request.Request(SCRIP_MASTER, headers=UA), timeout=90) as r:
        rows = json.load(r)
    wanted = set(symbols)
    m = {row["name"]: row["token"] for row in rows
         if row.get("exch_seg") == "NSE" and row.get("name") in wanted
         and row.get("symbol") == f'{row.get("name")}-EQ'}
    m.update({k: v for k, v in INDEX_TOKENS.items() if k in wanted})
    with open(path, "w") as f:
        json.dump({"date": today, "map": m, "missing": sorted(wanted - set(m))}, f)
    return m


class Angel:
    """Thin SmartAPI wrapper: login, historical candles (rate limited), live quote feed."""

    def __init__(self, api_key, client_code):
        self.api_key, self.client_code = api_key, client_code
        self.api = None
        self.jwt = self.feed_token = None
        self._lock = threading.Lock()
        self._last = 0.0

    def login(self, mpin, totp):
        from SmartApi import SmartConnect
        import logging
        import logzero
        logzero.loglevel(logging.WARNING)
        api = SmartConnect(api_key=self.api_key)
        resp = api.generateSession(self.client_code, mpin, totp)
        if not resp or not resp.get("status"):
            raise RuntimeError((resp or {}).get("message") or "Angel One login failed")
        self.api = api
        self.jwt = resp["data"]["jwtToken"]
        self.feed_token = api.getfeedToken()
        try:
            prof = api.getProfile(resp["data"]["refreshToken"])
            return (prof.get("data") or {}).get("name") or self.client_code
        except Exception:
            return self.client_code

    @property
    def ok(self):
        return self.api is not None

    def candles(self, token, interval, start, end, exchange="NSE"):
        """interval: ONE_MINUTE, FIVE_MINUTE, FIFTEEN_MINUTE, ONE_DAY ..."""
        for attempt in range(4):
            with self._lock:  # SmartAPI allows ~3 historical calls / second
                wait = 0.36 - (time.time() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.time()
            try:
                r = self.api.getCandleData({
                    "exchange": exchange, "symboltoken": str(token), "interval": interval,
                    "fromdate": start.strftime("%Y-%m-%d %H:%M"),
                    "todate": end.strftime("%Y-%m-%d %H:%M")})
                rows = (r or {}).get("data") or []
                if not rows and r and not r.get("status"):
                    raise RuntimeError(r.get("message"))
                break
            except Exception:
                if attempt == 3:
                    return pd.DataFrame(columns=COLS)
                time.sleep(1.0 + attempt)
        if not rows:
            return pd.DataFrame(columns=COLS)
        df = pd.DataFrame(rows, columns=["ts"] + COLS)
        df.index = pd.to_datetime(df.pop("ts")).dt.tz_convert(IST)
        if interval == "ONE_DAY":
            df.index = df.index.normalize()
        return df.astype(float)

    def ltp_many(self, tokens):
        """{token: ltp} via market-data quote API (up to 50 per call)."""
        out = {}
        toks = list(tokens)
        for i in range(0, len(toks), 50):
            try:
                r = self.api.getMarketData("LTP", {"NSE": toks[i:i + 50]})
                for row in ((r or {}).get("data") or {}).get("fetched", []):
                    out[row["symbolToken"]] = float(row["ltp"])
            except Exception:
                pass
        return out

    def feed(self, tokens, on_tick, on_status=print):
        """Start a QUOTE-mode websocket. on_tick(token, ltp, cum_volume, ts_ist)."""
        return AngelFeed(self, tokens, on_tick, on_status)


class AngelFeed:
    """SmartWebSocketV2 with a watchdog that reconnects when ticks stop."""
    STALE = 30

    def __init__(self, angel, tokens, on_tick, on_status):
        self.a, self.tokens, self.on_tick, self.on_status = angel, list(tokens), on_tick, on_status
        self.ticks = 0
        self._last_tick = time.monotonic()
        self._ws = None
        self._stop = False
        self._start()
        threading.Thread(target=self._watchdog, daemon=True).start()

    def _start(self):
        from SmartApi.smartWebSocketV2 import SmartWebSocketV2
        import logging
        import logzero
        ws = SmartWebSocketV2(self.a.jwt, self.a.api_key, self.a.client_code, self.a.feed_token,
                              max_retry_attempt=5, retry_delay=2)
        logzero.loglevel(logging.WARNING)
        ws.input_request_dict = {}
        nse = [t for t in self.tokens if not t.startswith("999")]
        idx = [t for t in self.tokens if t.startswith("999")]

        def on_open(_):
            req = [{"exchangeType": ws.NSE_CM, "tokens": nse + idx}]
            ws.subscribe("tradeking", 2, req)  # 2 = QUOTE (ltp + cumulative volume)
            self.on_status(f"Live feed connected: {len(self.tokens)} instruments")

        def on_data(_, m):
            p, ts = m.get("last_traded_price"), m.get("exchange_timestamp")
            if p is None or not ts:
                return
            self.ticks += 1
            self._last_tick = time.monotonic()
            self.on_tick(str(m.get("token")), p / 100.0, float(m.get("volume_trade_for_the_day") or 0),
                         dt.datetime.fromtimestamp(ts / 1000, IST))

        def run():
            try:
                ws.connect()
            except Exception as e:
                self.on_status(f"Feed error: {e}")

        ws.on_open, ws.on_data = on_open, on_data
        ws.on_error = lambda *a: None
        ws.on_close = lambda *a: None
        self._ws = ws
        threading.Thread(target=run, daemon=True).start()

    def _kill(self, ws):
        ws.MAX_RETRY_ATTEMPT = 0
        ws.connect = lambda: None
        ws.on_data = ws.on_open = ws.on_error = ws.on_close = lambda *a: None
        threading.Thread(target=lambda: _quiet(ws.close_connection), daemon=True).start()

    def _watchdog(self):
        while not self._stop:
            time.sleep(2)
            t = dt.datetime.now(IST).time()
            market = dt.time(9, 15) <= t <= dt.time(15, 30)
            if market and time.monotonic() - self._last_tick > self.STALE:
                self.on_status("No live ticks for 30 s - reconnecting feed...")
                self._kill(self._ws)
                self._last_tick = time.monotonic()
                self._start()

    def stop(self):
        self._stop = True
        if self._ws:
            self._kill(self._ws)


def _quiet(fn):
    try:
        fn()
    except Exception:
        pass
