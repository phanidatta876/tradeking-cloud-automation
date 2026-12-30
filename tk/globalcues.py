"""Global cues, news impact and the live 1-gram gold price.

* Global markets (Yahoo, every 60 s): US index futures, Asia, Europe, crude, dollar, rupee,
  US 10-year yield, VIX and India VIX -> a pre-open "Global Bias" score with reasons and a
  sector impact board for the NSE universe.
* News (Google News RSS, India edition, every 4 min): headlines are de-duplicated, tagged
  (Fed, RBI, crude, tariffs, war, results, rating ...), scored bullish / bearish and mapped to
  the Indian sectors and stocks they affect.
* Gold (every 60 s): MCX GOLDPETAL (a 1-gram contract) via Angel One when logged in, otherwise
  an estimate from COMEX gold x USD/INR / 31.1035 plus Indian import duty.

Research note (python -m tk.research_global, 3 years): the overnight US move is mostly priced
into NIFTY's opening gap (corr 0.39) and NIFTY tends to fade it afterwards (after S&P > +1%,
NIFTY closed above its open on only 43% of days). No overnight cue improved the intraday rules
robustly across half-years, so global cues are shown as context and warnings, never as filters.
"""
import datetime as dt
import email.utils
import html
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .core import DATA_DIR, IST, UNIVERSE, now_ist

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
TROY_OZ_G = 31.1035
INDIA_DUTY = 1.06          # basic customs + AIDC on gold (approximate, 2024-26 budget rate)
GST = 1.03

# key, yahoo symbol, label, group, weight in the bias score, scale (% move = full weight), sign
CUES = [
    ("ES", "ES=F", "S&P 500 fut", "US", 1.6, 1.0, 1),
    ("NQ", "NQ=F", "Nasdaq fut", "US", 0.8, 1.3, 1),
    ("YM", "YM=F", "Dow fut", "US", 0.4, 1.0, 1),
    ("SPX", "^GSPC", "S&P 500", "US", 0.0, 1.0, 1),
    ("IXIC", "^IXIC", "Nasdaq", "US", 0.0, 1.3, 1),
    ("DJI", "^DJI", "Dow Jones", "US", 0.0, 1.0, 1),
    ("N225", "^N225", "Nikkei 225", "Asia", 0.6, 1.2, 1),
    ("HSI", "^HSI", "Hang Seng", "Asia", 0.5, 1.5, 1),
    ("SSE", "000001.SS", "Shanghai", "Asia", 0.2, 1.2, 1),
    ("KOSPI", "^KS11", "KOSPI", "Asia", 0.4, 1.2, 1),
    ("FTSE", "^FTSE", "FTSE 100", "Europe", 0.3, 1.0, 1),
    ("DAX", "^GDAXI", "DAX", "Europe", 0.3, 1.0, 1),
    ("BRENT", "BZ=F", "Brent crude", "Commodities", 0.8, 2.5, -1),
    ("WTI", "CL=F", "WTI crude", "Commodities", 0.0, 2.5, -1),
    ("GOLDUSD", "GC=F", "Gold $/oz", "Commodities", 0.0, 1.5, -1),
    ("SILVER", "SI=F", "Silver $/oz", "Commodities", 0.0, 2.0, -1),
    ("COPPER", "HG=F", "Copper", "Commodities", 0.0, 2.0, 1),
    ("USDINR", "INR=X", "USD/INR", "Currency", 0.8, 0.35, -1),
    ("DXY", "DX-Y.NYB", "Dollar index", "Currency", 0.5, 0.6, -1),
    ("US10Y", "^TNX", "US 10Y yield", "Rates", 0.5, 2.5, -1),
    ("VIX", "^VIX", "CBOE VIX", "Volatility", 0.8, 10.0, -1),
    ("INVIX", "^INDIAVIX", "India VIX", "Volatility", 0.6, 8.0, -1),
]

SECTORS = {
    "Banks": ["HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "INDUSINDBK", "BANKBARODA", "PNB",
              "CANBK", "FEDERALBNK", "IDFCFIRSTB", "AUBANK"],
    "NBFC/Insurance": ["BAJFINANCE", "BAJAJFINSV", "SHRIRAMFIN", "CHOLAFIN", "MUTHOOTFIN", "JIOFIN", "SBILIFE",
                       "HDFCLIFE", "LICI", "RECLTD", "PFC", "IRFC"],
    "IT": ["INFY", "TCS", "WIPRO", "HCLTECH", "TECHM", "PERSISTENT", "COFORGE", "MPHASIS"],
    "Oil & Gas": ["RELIANCE", "ONGC", "BPCL", "IOC", "GAIL"],
    "Metals": ["TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "SAIL", "NMDC", "JINDALSTEL", "COALINDIA"],
    "Auto": ["MARUTI", "TMPV", "M&M", "BAJAJ-AUTO", "EICHERMOT", "HEROMOTOCO", "TVSMOTOR", "BOSCHLTD"],
    "Pharma/Health": ["SUNPHARMA", "CIPLA", "DRREDDY", "DIVISLAB", "LUPIN", "AUROPHARMA", "ZYDUSLIFE",
                      "TORNTPHARM", "APOLLOHOSP", "MAXHEALTH"],
    "FMCG": ["ITC", "HINDUNILVR", "NESTLEIND", "BRITANNIA", "TATACONSUM", "GODREJCP", "DABUR"],
    "Consumer": ["TITAN", "ASIANPAINT", "PIDILITIND", "TRENT", "ETERNAL", "HAVELLS", "POLYCAB", "DIXON",
                 "IRCTC", "INDIGO"],
    "Infra/Capital goods": ["LT", "SIEMENS", "ABB", "CUMMINSIND", "BHEL", "BEL", "HAL", "ULTRACEMCO",
                            "AMBUJACEM", "GRASIM", "DLF", "ADANIPORTS", "ADANIENT"],
    "Power/Utilities": ["NTPC", "POWERGRID", "TATAPOWER", "ADANIGREEN"],
    "Telecom": ["BHARTIARTL"],
    "Agro chem": ["UPL"],
}
SECTOR_OF = {s: k for k, v in SECTORS.items() for s in v}

# how each global cue moves each sector: cue -> {sector or SYMBOL: +1 / -1 per unit of the cue's sign}
CUE_SECTOR = {
    "BRENT": {"ONGC": 1, "BPCL": -1, "IOC": -1, "ASIANPAINT": -1, "INDIGO": -1, "PIDILITIND": -1, "UPL": -1},
    "USDINR": {"IT": 1, "Pharma/Health": 0.5, "INDIGO": -1, "Oil & Gas": -0.3},
    "NQ": {"IT": 1},
    "COPPER": {"Metals": 1, "HINDALCO": 0.5, "VEDL": 0.5},
    "HSI": {"Metals": 0.7},
    "US10Y": {"Banks": -0.4, "NBFC/Insurance": -0.6, "IT": -0.3},
    "GOLDUSD": {"MUTHOOTFIN": 1, "TITAN": -0.3},
}

# names used in headlines -> symbol (lower case, matched on word boundaries)
ALIASES = {
    "reliance": "RELIANCE", "ril": "RELIANCE", "hdfc bank": "HDFCBANK", "icici bank": "ICICIBANK",
    "infosys": "INFY", "tcs": "TCS", "tata consultancy": "TCS", "sbi": "SBIN", "state bank": "SBIN",
    "axis bank": "AXISBANK", "kotak": "KOTAKBANK", "larsen": "LT", "l&t": "LT", "itc": "ITC",
    "airtel": "BHARTIARTL", "bharti": "BHARTIARTL", "hindustan unilever": "HINDUNILVR", "hul": "HINDUNILVR",
    "bajaj finance": "BAJFINANCE", "maruti": "MARUTI", "tata motors": "TMPV", "tata steel": "TATASTEEL",
    "sun pharma": "SUNPHARMA", "adani enterprises": "ADANIENT", "adani ports": "ADANIPORTS",
    "adani green": "ADANIGREEN", "wipro": "WIPRO", "hcl tech": "HCLTECH", "hcltech": "HCLTECH",
    "tech mahindra": "TECHM", "ultratech": "ULTRACEMCO", "titan": "TITAN", "asian paints": "ASIANPAINT",
    "ntpc": "NTPC", "power grid": "POWERGRID", "ongc": "ONGC", "coal india": "COALINDIA",
    "jsw steel": "JSWSTEEL", "hindalco": "HINDALCO", "bpcl": "BPCL", "grasim": "GRASIM",
    "indusind": "INDUSINDBK", "bank of baroda": "BANKBARODA", "punjab national": "PNB", "pnb": "PNB",
    "canara bank": "CANBK", "dlf": "DLF", "vedanta": "VEDL", "tata power": "TATAPOWER", "bel": "BEL",
    "bharat electronics": "BEL", "hal": "HAL", "hindustan aeronautics": "HAL", "trent": "TRENT",
    "zomato": "ETERNAL", "eternal": "ETERNAL", "blinkit": "ETERNAL", "jio financial": "JIOFIN",
    "bajaj finserv": "BAJAJFINSV", "cipla": "CIPLA", "dr reddy": "DRREDDY", "dr. reddy": "DRREDDY",
    "eicher": "EICHERMOT", "royal enfield": "EICHERMOT", "hero motocorp": "HEROMOTOCO",
    "mahindra": "M&M", "m&m": "M&M", "bajaj auto": "BAJAJ-AUTO", "nestle": "NESTLEIND",
    "britannia": "BRITANNIA", "apollo hospitals": "APOLLOHOSP", "divi": "DIVISLAB",
    "shriram finance": "SHRIRAMFIN", "sbi life": "SBILIFE", "hdfc life": "HDFCLIFE",
    "tata consumer": "TATACONSUM", "pidilite": "PIDILITIND", "siemens": "SIEMENS", "godrej consumer": "GODREJCP",
    "dabur": "DABUR", "havells": "HAVELLS", "ambuja": "AMBUJACEM", "indigo": "INDIGO",
    "interglobe": "INDIGO", "irctc": "IRCTC", "irfc": "IRFC", "rec ltd": "RECLTD", "power finance": "PFC",
    "gail": "GAIL", "indian oil": "IOC", "ioc": "IOC", "sail": "SAIL", "steel authority": "SAIL",
    "nmdc": "NMDC", "bhel": "BHEL", "lupin": "LUPIN", "aurobindo": "AUROPHARMA", "tvs motor": "TVSMOTOR",
    "cholamandalam": "CHOLAFIN", "muthoot": "MUTHOOTFIN", "federal bank": "FEDERALBNK",
    "idfc first": "IDFCFIRSTB", "au small finance": "AUBANK", "au bank": "AUBANK", "polycab": "POLYCAB",
    "dixon": "DIXON", "persistent": "PERSISTENT", "coforge": "COFORGE", "mphasis": "MPHASIS", "abb india": "ABB",
    "cummins": "CUMMINSIND", "bosch": "BOSCHLTD", "zydus": "ZYDUSLIFE", "torrent pharma": "TORNTPHARM",
    "max healthcare": "MAXHEALTH", "jindal steel": "JINDALSTEL", "lic": "LICI", "life insurance corp": "LICI",
    "upl": "UPL",
}
_ALIAS_RE = re.compile(r"(?<![a-z0-9])(" + "|".join(sorted(map(re.escape, ALIASES), key=len, reverse=True)) + r")(?![a-z0-9])")

# topic rules: regex -> (tag, market direction, {sector/symbol: effect}, weight)
TOPICS = [
    (r"\bfed\b.*\b(cut|cuts|lower)|rate cut|dovish|easing", ("Rates", 1, {"Banks": 1, "NBFC/Insurance": 1, "DLF": 1}, 2)),
    (r"\bfed\b.*\b(hike|hikes|raise)|rate hike|hawkish|sticky inflation", ("Rates", -1, {"Banks": -1, "NBFC/Insurance": -1, "IT": -0.5}, 2)),
    (r"\brbi\b.*\b(cut|cuts|reduce)|repo rate cut", ("RBI", 1, {"Banks": 1, "NBFC/Insurance": 1, "Auto": 0.5, "DLF": 1}, 2)),
    (r"\brbi\b.*\b(hike|raise)|repo rate hike", ("RBI", -1, {"Banks": -1, "NBFC/Insurance": -1}, 2)),
    (r"\brbi\b|monetary policy|\bmpc\b", ("RBI", 0, {"Banks": 0, "NBFC/Insurance": 0}, 1)),
    (r"crude|brent|\bopec\b|oil price", ("Crude", 0, {}, 1)),
    (r"tariff|trade war|sanction|export curb|duty hike", ("Tariffs", -1, {"IT": -0.5, "Pharma/Health": -0.5, "Metals": -0.5}, 2)),
    (r"\bwar\b|missile|attack|airstrike|conflict|geopolitic|ceasefire collapse", ("Geopolitics", -1, {"Oil & Gas": 0.3, "HAL": 1, "BEL": 1}, 2)),
    (r"ceasefire|peace deal|truce", ("Geopolitics", 1, {}, 1)),
    (r"china.*(stimulus|support)|stimulus.*china", ("China", 1, {"Metals": 1}, 1)),
    (r"\bfii\b|\bfpi\b|foreign (investors|inflows|outflows)|\bdii\b", ("Flows", 0, {}, 1)),
    (r"\bq[1-4]\b|quarter|results|earnings|profit|net income|revenue", ("Results", 0, {}, 1)),
    (r"upgrade|target price raised|overweight|outperform|buy rating", ("Rating", 1, {}, 1)),
    (r"downgrade|underweight|underperform|sell rating|cut target", ("Rating", -1, {}, 1)),
    (r"order win|bags order|wins order|bags contract|wins contract|order worth|order book", ("Orders", 1, {}, 1)),
    (r"block deal|bulk deal|stake sale|offer for sale|\bofs\b", ("Block deal", -1, {}, 1)),
    (r"\bsebi\b|\bprobes?\b|\braid(s|ed)?\b|\bfraud\b|\bpenalt(y|ies)\b|\bfined?\b|\bbans?\b|\bbanned\b|"
     r"\blawsuits?\b|\binvestigation\b|usfda.*(warning|observation)",
     ("Regulatory", -1, {}, 2)),
    (r"usfda.*approv|approval from usfda", ("Regulatory", 1, {"Pharma/Health": 0.3}, 1)),
    (r"\bgdp\b|\biip\b|\bpmi\b|inflation|\bcpi\b|\bwpi\b|jobs report|payroll|nonfarm", ("Macro", 0, {}, 1)),
    (r"rupee", ("Rupee", 0, {}, 1)),
    (r"\bgold\b", ("Gold", 0, {}, 1)),
    (r"monsoon|rainfall", ("Monsoon", 0, {"FMCG": 0.5, "Auto": 0.5}, 1)),
    (r"budget|gst council|tax cut", ("Policy", 0, {}, 1)),
]
TOPICS = [(re.compile(p, re.I), v) for p, v in TOPICS]

POS = ["surge", "surges", "soar", "soars", "rally", "rallies", "rallied", "jump", "jumps", "gain", "gains", "rise",
       "rises", "climb", "climbs", "record high", "all-time high", "beats", "beat estimates", "upbeat",
       "strong", "boost", "boosts", "rebound", "rebounds", "recover", "higher", "up ", "bullish",
       "upgrade", "outperform", "wins", "bags", "approval", "cut rates", "cuts rates", "eases", "cools",
       "positive", "optimism", "inflows", "buy"]
NEG = ["fall", "falls", "slump", "slumps", "plunge", "plunges", "crash", "crashes", "tumble", "tumbles",
       "drop", "drops", "decline", "declines", "slide", "slides", "sink", "sinks", "lower", "weak",
       "misses", "miss estimates", "loss", "losses", "loser", "bearish", "downgrade", "underperform", "selloff",
       "sell-off", "fear", "fears", "worry", "worries", "concern", "slowdown", "recession", "outflows",
       "probe", "fraud", "penalty", "war", "tariff", "hike", "hot inflation", "sticky", "risk-off", "cut target",
       "slips", "dips", "down "]
CRUDE_UP = re.compile(r"\b(crude|oil|brent)\b.{0,40}\b(surge|soar|jump|rise|rall|climb|spike|higher|gain)", re.I)
CRUDE_DN = re.compile(r"\b(crude|oil|brent)\b.{0,40}\b(fall|slump|plunge|drop|declin|slide|sink|lower|tumble|"
                      r"eas(e|es|ed|ing)\b)", re.I)
RUPEE_DN = re.compile(r"rupee.{0,40}\b(fall|slump|weak|record low|declin|slide|drop|depreciat)", re.I)
RUPEE_UP = re.compile(r"rupee.{0,40}\b(rise|gain|strong|appreciat|jump|rebound)", re.I)

FEEDS = [
    ("India markets", "search", "Sensex Nifty stock market when:1d"),
    ("India stocks", "search", "NSE shares stocks to watch when:1d"),
    ("Global markets", "search", "Wall Street stocks Fed Treasury yields when:1d"),
    ("Asia", "search", "Asian markets Nikkei Hang Seng China when:1d"),
    ("Crude & rupee", "search", "crude oil price rupee dollar when:1d"),
    ("RBI & macro", "search", "RBI inflation GDP India economy when:1d"),
    ("Results & deals", "search", "India company quarterly results order win block deal when:1d"),
    ("Business", "topic", "BUSINESS"),
]


def _get(url, timeout=12):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def yahoo_quote(sym):
    """(price, previous close, market time) from Yahoo's chart meta, or None."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}"
           f"?interval=1d&range=5d")
    try:
        res = json.loads(_get(url))["chart"]["result"][0]
        m = res["meta"]
        px = m.get("regularMarketPrice")
        closes = [c for c in (res.get("indicators", {}).get("quote", [{}])[0].get("close") or []) if c]
        prev = m.get("chartPreviousClose") or m.get("previousClose")
        ts = res.get("timestamp") or []
        # chartPreviousClose is the close before the 5-day range; use the prior daily close instead
        if len(closes) >= 2 and ts:
            last_day = dt.datetime.fromtimestamp(ts[-1], dt.timezone.utc).date()
            mt = dt.datetime.fromtimestamp(m.get("regularMarketTime", ts[-1]), dt.timezone.utc).date()
            prev = closes[-2] if mt == last_day else closes[-1]
        if not px or not prev:
            return None
        return float(px), float(prev), int(m.get("regularMarketTime") or 0)
    except Exception:
        return None


BULLIONS_URL = "https://bullions.co.in/location/guntur/"


def _num(s):
    return float(s.replace(",", "").replace("\u2212", "-").replace("−", "-"))


def bullions_rate(url=BULLIONS_URL):
    """Gold 24K / 22K and silver 999 from bullions.co.in (Guntur), the rate the user follows."""
    try:
        h = _get(url, timeout=15).decode("utf8", "replace")
    except Exception:
        return None
    out = {}
    for key, name in (("gold", r"Gold 24 Karat"), ("silver", r"Silver 999")):
        m = re.search(name + r'<small>.*?class="cp"><span class="cur">.</span>([\d,]+)(?:<span class="dec">(\.\d+))?'
                      r'.*?Yesterday <b>.([\d,]+)</b>.*?<time datetime="([^"]+)"', h, re.S)
        if m:
            px = _num(m.group(1)) + (float(m.group(2)) if m.group(2) else 0)
            out[key] = {"px": px, "prev": _num(m.group(3)), "updated": m.group(4)}
    g = out.get("gold")
    if not g or g["px"] < 1000:
        return None
    m22 = re.search(r'Gold 22 Karat, 91\.67% pure, .([\d,]+) per 10 grams', h)
    try:
        upd = dt.datetime.fromisoformat(g["updated"]).astimezone(IST).strftime("%d %b %H:%M IST")
    except Exception:
        upd = g["updated"]
    res = {"inr_g": round(g["px"] / 10, 2), "inr_10g": g["px"], "prev_10g": g["prev"],
           "chg_rs": round(g["px"] - g["prev"], 2), "chg": round((g["px"] / g["prev"] - 1) * 100, 2),
           "updated": upd, "live": True, "src": "bullions.co.in - Guntur 24K (999)", "url": url}
    if m22:
        res["k22_g"] = round(_num(m22.group(1)) / 10, 2)
    s = out.get("silver")
    if s:
        res["silver_kg"] = s["px"]
        res["silver_chg"] = round((s["px"] / s["prev"] - 1) * 100, 2)
    return res


SECTOR_WORDS = [(re.compile(p, re.I), s) for p, s in [
    (r"\bIT (stocks|shares|index|sector|majors)|tech stocks|nifty it\b", "IT"),
    (r"\bbank(ing)? (stocks|shares|index)|bank nifty|psu banks?|private banks?", "Banks"),
    (r"\bauto (stocks|shares|sector|index)|automobile|car sales|two-wheeler", "Auto"),
    (r"\bmetal (stocks|shares|index)|steel (stocks|prices)|nifty metal", "Metals"),
    (r"\bpharma (stocks|shares|index)|drugmakers|healthcare stocks", "Pharma/Health"),
    (r"\bfmcg (stocks|shares|index)|consumer staples", "FMCG"),
    (r"\b(oil|energy|omc) (stocks|shares)|oil marketing", "Oil & Gas"),
    (r"\b(realty|real estate) (stocks|shares|index)", "Infra/Capital goods"),
    (r"\b(defence|defense) (stocks|shares)", "Infra/Capital goods"),
    (r"\bpower (stocks|shares)|power demand", "Power/Utilities"),
    (r"\bnbfc|insurance (stocks|shares)", "NBFC/Insurance"),
]]


def _words(words):
    """Whole-word matcher (plus common endings: recover-y, fall-ing, weak-ness), so 'gain' does not fire
    inside 'against' or 'war' inside 'software'."""
    alt = "|".join(sorted({re.escape(w.strip()) for w in words}, key=len, reverse=True))
    return re.compile(r"(?<![a-z])(" + alt + r")(?:s|es|ed|d|ing|ness|y|er|ers|ped|ping)?(?![a-z])")


_POS_RE, _NEG_RE = _words(POS), _words(NEG)


def _sentiment(title):
    t = title.lower()
    s = len(_POS_RE.findall(t)) - len(_NEG_RE.findall(t))
    return max(-2, min(2, s))


def analyse_headline(title):
    """Tags, market direction (-1/0/1), sector/stock effects and impact strength for one headline."""
    low = title.lower()
    tags, eff, weight, mdir = [], {}, 1, 0
    sent = _sentiment(title)
    for rx, (tag, d, sect, w) in TOPICS:
        if rx.search(title):
            if tag not in tags:
                tags.append(tag)
            weight = max(weight, w)
            mdir += d
            for k, v in sect.items():
                eff[k] = eff.get(k, 0) + v
    if CRUDE_UP.search(title):
        mdir -= 1
        for k, v in CUE_SECTOR["BRENT"].items():
            eff[k] = eff.get(k, 0) + v
    elif CRUDE_DN.search(title):
        mdir += 1
        for k, v in CUE_SECTOR["BRENT"].items():
            eff[k] = eff.get(k, 0) - v
    if RUPEE_DN.search(title):
        mdir -= 1
        eff["IT"] = eff.get("IT", 0) + 1
    elif RUPEE_UP.search(title):
        mdir += 1
        eff["IT"] = eff.get("IT", 0) - 0.5
    syms = []
    for rx, sec in SECTOR_WORDS:
        if rx.search(title):
            seg = title[rx.search(title).start():][:60]
            d = _sentiment(seg) or sent
            if d:
                eff[sec] = eff.get(sec, 0) + (1 if d > 0 else -1)
    for m in _ALIAS_RE.finditer(low):
        s = ALIASES[m.group(1)]
        if s not in syms:
            syms.append(s)
    direction = mdir if mdir else sent
    if syms and sent:
        direction = sent
    direction = (direction > 0) - (direction < 0)
    # sector effects without a fixed sign follow the headline's tone
    eff = {k: (v if v else direction) for k, v in eff.items()}
    for s in syms:
        eff[s] = eff.get(s, 0) + (sent or direction)
    impact = "HIGH" if weight >= 2 and (direction or eff) else ("MEDIUM" if (syms or eff or weight >= 2) else "LOW")
    return {"tags": tags, "dir": direction, "effects": {k: round(v, 2) for k, v in eff.items() if v},
            "syms": syms, "impact": impact}


def _parse_rss(raw, feed):
    out = []
    root = ET.fromstring(raw)
    for it in root.iter("item"):
        title = html.unescape(it.findtext("title") or "").strip()
        src = (it.find("source").text if it.find("source") is not None else "") or ""
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            ts = email.utils.parsedate_to_datetime(it.findtext("pubDate")).astimezone(IST)
        except Exception:
            continue
        out.append({"title": title, "src": src.strip(), "link": it.findtext("link") or "", "ts": ts,
                    "feed": feed})
    return out


def _norm(t):
    return re.sub(r"[^a-z0-9 ]", "", t.lower())[:70]


class Globe:
    """Background refresher for global cues, news and gold. Read via snapshot()."""

    def __init__(self, engine=None):
        self.engine = engine
        self.cues, self.news, self.gold = {}, [], None
        self.bias, self.sectors = None, []
        self.updated = {"cues": None, "news": None, "gold": None}
        self._seen = set()
        self._gold_tok = None
        self._lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    # ---------------------------------------------------------------- loops
    def _run(self):
        last_news = 0
        while True:
            try:
                self.refresh_cues()
            except Exception:
                pass
            try:
                self.refresh_gold()
            except Exception:
                pass
            if time.time() - last_news > 240:
                last_news = time.time()
                try:
                    self.refresh_news()
                except Exception:
                    pass
            time.sleep(60)

    def refresh_cues(self):
        import concurrent.futures as cf
        with cf.ThreadPoolExecutor(8) as ex:
            res = dict(zip([c[0] for c in CUES], ex.map(lambda c: yahoo_quote(c[1]), CUES)))
        cues = {}
        for key, sym, label, group, w, scale, sign in CUES:
            q = res.get(key)
            if not q:
                continue
            px, prev, ts = q
            chg = (px / prev - 1) * 100
            cues[key] = {"key": key, "label": label, "group": group, "px": round(px, 4 if key == "USDINR" else 2),
                         "chg": round(chg, 2), "pts": round(px - prev, 2),
                         "time": dt.datetime.fromtimestamp(ts, IST).strftime("%d %b %H:%M") if ts else ""}
        with self._lock:
            self.cues = cues
            self.bias = self._bias(cues)
            self.sectors = self._sector_board(cues, self.news)
            self.updated["cues"] = now_ist().strftime("%H:%M:%S")

    def _bias(self, cues):
        score, wsum, reasons = 0.0, 0.0, []
        for key, sym, label, group, w, scale, sign in CUES:
            c = cues.get(key)
            if not c or not w:
                continue
            v = max(-1.0, min(1.0, c["chg"] / scale)) * sign
            score += w * v
            wsum += w
            if abs(c["chg"]) >= scale * 0.35:
                good = v > 0
                reasons.append({"txt": f"{label} {c['chg']:+.2f}%", "good": good, "w": abs(w * v)})
        reasons.sort(key=lambda r: -r["w"])
        val = round(100 * score / wsum) if wsum else 0
        label = ("STRONG POSITIVE" if val >= 45 else "POSITIVE" if val >= 15 else
                 "STRONG NEGATIVE" if val <= -45 else "NEGATIVE" if val <= -15 else "NEUTRAL")
        notes = []
        es = (cues.get("ES") or {}).get("chg", 0)
        if abs(es) >= 1:
            notes.append(f"US futures {es:+.1f}%: expect a {'gap-up' if es > 0 else 'gap-down'} open. History (3y): NIFTY "
                         f"tends to fade big overnight US moves after the open - don't chase the first candle.")
        vix = cues.get("INVIX")
        if vix and vix["px"] >= 18:
            notes.append(f"India VIX {vix['px']:.1f} is elevated: wider ranges, size down, expect whipsaws.")
        elif vix and vix["px"] < 12:
            notes.append(f"India VIX {vix['px']:.1f} is very low: narrow ranges, breakouts follow through less.")
        b = cues.get("BRENT")
        if b and abs(b["chg"]) >= 2:
            notes.append(f"Brent {b['chg']:+.1f}%: {'negative' if b['chg'] > 0 else 'positive'} for OMCs (BPCL, IOC), "
                         f"paints, aviation; {'positive' if b['chg'] > 0 else 'negative'} for ONGC.")
        r = cues.get("USDINR")
        if r and abs(r["chg"]) >= 0.25:
            notes.append(f"Rupee {'weaker' if r['chg'] > 0 else 'stronger'} ({r['px']:.2f}/$): "
                         f"{'tailwind' if r['chg'] > 0 else 'headwind'} for IT exporters.")
        return {"score": val, "label": label, "reasons": reasons[:6], "notes": notes,
                "side": 1 if val >= 15 else (-1 if val <= -15 else 0)}

    def _sector_board(self, cues, news):
        score = {k: 0.0 for k in SECTORS}
        why = {k: [] for k in SECTORS}
        stock = {}
        for key, eff in CUE_SECTOR.items():
            c = cues.get(key)
            if not c:
                continue
            scale = next(x[5] for x in CUES if x[0] == key)
            v = max(-1.0, min(1.0, c["chg"] / scale))
            if abs(v) < 0.25:
                continue
            for k, e in eff.items():
                if k in score:
                    score[k] += v * e
                    why[k].append(f"{next(x[2] for x in CUES if x[0] == key)} {c['chg']:+.1f}%")
                else:
                    stock[k] = stock.get(k, 0) + v * e
        for n in news[:60]:
            wt = {"HIGH": 0.6, "MEDIUM": 0.3, "LOW": 0.1}[n["impact"]]
            for k, e in n["effects"].items():
                if k in score:
                    score[k] += wt * (1 if e > 0 else -1)
                    if len(why[k]) < 4:
                        why[k].append(n["title"][:60])
                else:
                    stock[k] = stock.get(k, 0) + wt * (1 if e > 0 else -1)
        out = []
        for k, v in score.items():
            out.append({"sector": k, "score": round(v, 2), "why": why[k][:3],
                        "stocks": SECTORS[k]})
        out.sort(key=lambda r: -abs(r["score"]))
        self.stock_effect = stock
        return out

    def refresh_news(self):
        items = []
        for name, kind, q in FEEDS:
            if kind == "topic":
                url = f"https://news.google.com/rss/headlines/section/topic/{q}?hl=en-IN&gl=IN&ceid=IN:en"
            else:
                url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=en-IN&gl=IN&ceid=IN:en"
            try:
                items += _parse_rss(_get(url), name)
            except Exception:
                continue
        if not items:
            return
        cutoff = now_ist() - dt.timedelta(hours=30)
        seen, out = set(), []
        for it in sorted(items, key=lambda x: x["ts"], reverse=True):
            k = _norm(it["title"])
            if k in seen or it["ts"] < cutoff:
                continue
            seen.add(k)
            a = analyse_headline(it["title"])
            new = k not in self._seen and bool(self._seen)
            out.append({"title": it["title"], "src": it["src"], "link": it["link"], "feed": it["feed"],
                        "time": it["ts"].strftime("%d %b %H:%M"), "epoch": it["ts"].timestamp(),
                        "new": new, **a})
        # most relevant first within recency: keep newest 80, flag high impact
        out = out[:80]
        with self._lock:
            self._seen |= {_norm(n["title"]) for n in out}
            self.news = out
            self.sectors = self._sector_board(self.cues, out)
            self.updated["news"] = now_ist().strftime("%H:%M:%S")

    # ---------------------------------------------------------------- gold
    def _mcx_gold_token(self):
        """Nearest-expiry MCX GOLDPETAL (1 gram) future token from Angel's scrip master, cached daily."""
        path = os.path.join(DATA_DIR, "mcx_gold.json")
        today = dt.date.today().isoformat()
        try:
            with open(path) as f:
                c = json.load(f)
            if c.get("date") == today:
                return c
        except Exception:
            pass
        from .data import SCRIP_MASTER
        rows = json.loads(_get(SCRIP_MASTER, timeout=180))
        best = {}
        now = dt.date.today()
        for r in rows:
            if r.get("exch_seg") != "MCX" or r.get("instrumenttype") != "FUTCOM":
                continue
            name = r.get("name")
            if name not in ("GOLDPETAL", "GOLDM", "GOLD"):
                continue
            try:
                exp = dt.datetime.strptime(r["expiry"], "%d%b%Y").date()
            except Exception:
                continue
            if exp < now + dt.timedelta(days=2):
                continue
            if name not in best or exp < best[name]["exp"]:
                best[name] = {"token": r["token"], "symbol": r["symbol"], "exp": exp}
        c = {"date": today, **{k: {"token": v["token"], "symbol": v["symbol"], "expiry": str(v["exp"])}
                               for k, v in best.items()}}
        with open(path, "w") as f:
            json.dump(c, f)
        return c

    def refresh_gold(self):
        g = bullions_rate()
        a = getattr(self.engine, "angel", None) if self.engine else None
        if g is None and a is not None and getattr(a, "api", None) is not None:
            try:
                if self._gold_tok is None:
                    self._gold_tok = self._mcx_gold_token()
                for name, per in (("GOLDPETAL", 1), ("GOLDM", 10), ("GOLD", 10)):
                    info = self._gold_tok.get(name)
                    if not info:
                        continue
                    r = a.api.getMarketData("LTP", {"MCX": [info["token"]]})
                    rows = ((r or {}).get("data") or {}).get("fetched") or []
                    if rows and float(rows[0].get("ltp") or 0) > 0:
                        ltp, close = float(rows[0]["ltp"]), float(rows[0].get("close") or 0)
                        g = {"inr_g": round(ltp / per, 2), "chg": round((ltp / close - 1) * 100, 2) if close else None,
                             "src": f"MCX {info['symbol']} (live, Angel One)", "live": True}
                        break
            except Exception:
                g = None
        gc, fx = self.cues.get("GOLDUSD"), self.cues.get("USDINR")
        if gc and fx:
            intl = gc["px"] * fx["px"] / TROY_OZ_G
            prev = (gc["px"] - gc["pts"]) * (fx["px"] - fx["pts"]) / TROY_OZ_G
            est = {"intl_g": round(intl, 2), "india_g": round(intl * INDIA_DUTY, 2),
                   "retail_g": round(intl * INDIA_DUTY * GST, 2), "usd_oz": gc["px"], "usdinr": fx["px"],
                   "est_chg": round((intl / prev - 1) * 100, 2) if prev else None}
            if g is None:
                g = {"inr_g": est["india_g"], "chg": est["est_chg"], "live": False,
                     "src": "Estimate: COMEX gold x USD/INR / 31.1035 + 6% import duty (log in for live MCX)"}
            g.update(est)
        if g:
            g["time"] = now_ist().strftime("%H:%M:%S")
            g.setdefault("k22_g", round(g["inr_g"] * 0.9167, 2))
            with self._lock:
                self.gold = g
                self.updated["gold"] = g["time"]

    # ---------------------------------------------------------------- views
    def stock_news(self, sym):
        return [n for n in self.news if sym in n["syms"]][:5]

    def snapshot(self):
        with self._lock:
            groups = {}
            for key, *_ in CUES:
                c = self.cues.get(key)
                if c:
                    groups.setdefault(c["group"], []).append(c)
            return {"bias": self.bias, "groups": groups, "news": self.news[:60], "sectors": self.sectors,
                    "gold": self.gold, "updated": self.updated}

    def mini(self):
        """Small part sent every second with /api/state."""
        with self._lock:
            b = self.bias or {}
            hi = sum(1 for n in self.news if n.get("new") and n["impact"] == "HIGH")
            return {"gold": self.gold, "bias": {"score": b.get("score"), "label": b.get("label"),
                                                "side": b.get("side")},
                    "es": (self.cues.get("ES") or {}).get("chg"),
                    "brent": (self.cues.get("BRENT") or {}).get("chg"),
                    "usdinr": (self.cues.get("USDINR") or {}).get("px"),
                    "invix": (self.cues.get("INVIX") or {}).get("px"), "new_high": hi}


if __name__ == "__main__":
    g = Globe.__new__(Globe)
    g.engine, g.cues, g.news, g.gold, g.bias, g.sectors = None, {}, [], None, None, []
    g.updated, g._seen, g._gold_tok, g._lock = {}, set(), None, threading.Lock()
    g.refresh_cues()
    g.refresh_gold()
    g.refresh_news()
    s = g.snapshot()
    print("BIAS", s["bias"])
    print("GOLD", s["gold"])
    for grp, cs in s["groups"].items():
        print(grp, [(c["label"], c["px"], c["chg"]) for c in cs])
    print("SECTORS", [(x["sector"], x["score"]) for x in s["sectors"][:6]])
    for n in s["news"][:15]:
        print(n["time"], n["impact"], n["dir"], n["tags"], n["syms"], n["title"][:90])
