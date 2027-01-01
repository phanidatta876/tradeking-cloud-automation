"""Cloud runner for EngineAutomation (TradeKing): headless, Telegram alerts.

Runs the existing Engine in DEMO (Yahoo) mode by default. If Angel
credentials are provided via environment variables, it logs in for LIVE
ticks. Sends Telegram messages for: engine start, each fresh signal,
status changes (T1/T2/SL/square-off), and an end-of-day summary.

Env vars (never hard-code secrets):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   - required for alerts
  ANGEL_API_KEY, ANGEL_CLIENT_CODE,
  ANGEL_MPIN, ANGEL_TOTP_SECRET           - optional, enables LIVE mode
  TRADEKING_DRY_RUN=1                     - print messages instead of sending

Usage: python3 cloud_runner.py [--once]
"""
import datetime as dt
import json
import os
import sys
import time

import requests

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

# NSE trading holidays 2026 (equity segment). Update yearly.
NSE_HOLIDAYS_2026 = {
    "2026-01-15", "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
    "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26",
    "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-08", "2026-11-10",
    "2026-11-24", "2026-12-25",
}
# Official NSE equity trading holidays 2027 (circular 22 Dec 2026):
# 10 weekday closures. NOTE: 1 Jan 2027 is a normal trading day.
NSE_HOLIDAYS_2027 = {
    "2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14",
    "2027-04-15", "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29",
}
HOLIDAYS = NSE_HOLIDAYS_2026 | NSE_HOLIDAYS_2027


def is_market_day(d: dt.date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def _load_private_env():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env.private")
    if os.path.exists(p):
        for line in open(p):
            if "=" in line:
                k, v = line.strip().split("=", 1)
                os.environ.setdefault(k, v)


_load_private_env()


def send_telegram(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if os.environ.get("TRADEKING_DRY_RUN") == "1" or not token or not chat:
        print("[telegram:dry] " + text.replace("\n", " | "), flush=True)
        return False
    for attempt in range(3):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat, "text": text}, timeout=15)
            print(f"[telegram] sent={r.ok} status={r.status_code} "
                  f"attempt={attempt + 1} {text.splitlines()[0][:80]}",
                  flush=True)
            if r.ok:
                return True
        except Exception as e:
            # Never print the raw exception: it can contain the bot token.
            print(f"[telegram:error] {type(e).__name__} "
                  f"attempt={attempt + 1}", flush=True)
        time.sleep(2 * (attempt + 1))
    return False


def fmt_signal(r: dict) -> str:
    # ALL grades are sent (A+/A/B/C, S1+S2) per Phani's instruction
    # 2026-12-29: he segregates by grade himself. Grade + session are
    # labelled prominently on the first line for that segregation.
    side = "BUY" if r.get("side") == 1 else "SELL"
    qty = r.get("qty") or r.get("quantity") or "-"
    return (f"{'🟢' if side == 'BUY' else '🔴'} {side} {r.get('sym')} "
            f"[Grade {r.get('grade')} · {r.get('session', 'S1')}]\n"
            f"Entry ₹{r.get('entry')}  SL ₹{r.get('sl')}\n"
            f"T1 ₹{r.get('t1')}  T2 ₹{r.get('t2')}\n"
            f"Qty {qty} · {r.get('setup', '')} · {r.get('at', '')} IST\n"
            f"Do not chase beyond ₹{r.get('chase')}")


def fmt_status(r: dict) -> str:
    return (f"📌 {r.get('sym')} {r.get('status')} — entry ₹{r.get('entry')}, "
            f"SL ₹{r.get('sl')}, T1 ₹{r.get('t1')}, T2 ₹{r.get('t2')}")


def write_angel_config():
    """Materialise config.ini from env vars (private file, mode 600)."""
    keys = {"api_key": "ANGEL_API_KEY", "client_code": "ANGEL_CLIENT_CODE",
            "mpin": "ANGEL_MPIN", "totp_secret": "ANGEL_TOTP_SECRET"}
    vals = {k: os.environ.get(v, "").strip() for k, v in keys.items()}
    if not vals["api_key"] or not vals["client_code"]:
        return False
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "config.ini")
    with open(path, "w") as f:
        f.write("[angel]\n" + "".join(f"{k} = {v}\n" for k, v in vals.items()))
    os.chmod(path, 0o600)
    return True


class _ScrubbedStdout:
    """Wrapper-only log scrubber: the Angel library can print request
    headers/body (credentials) on errors. Redact known secret values and
    credential fields before anything reaches the log file."""

    def __init__(self, real):
        self._real = real
        self._secrets = [os.environ.get(k, "") for k in
                         ("TELEGRAM_BOT_TOKEN", "ANGEL_API_KEY",
                          "ANGEL_CLIENT_CODE", "ANGEL_MPIN",
                          "ANGEL_TOTP_SECRET")]
        self._secrets = [s for s in self._secrets if len(s) >= 4]

    def write(self, text):
        import re
        for s in self._secrets:
            text = text.replace(s, "<redacted>")
        text = re.sub(r"('(password|totp|clientcode|X-PrivateKey)'\s*:\s*')"
                      r"[^']*(')", r"\1<redacted>\3", text)
        return self._real.write(text)

    def flush(self):
        self._real.flush()

    def __getattr__(self, name):
        return getattr(self._real, name)


def main():
    sys.stdout = _ScrubbedStdout(sys.stdout)
    sys.stderr = _ScrubbedStdout(sys.stderr)
    now = dt.datetime.now(IST)
    if not is_market_day(now.date()):
        print(f"{now.date()} is not an NSE trading day - exiting.", flush=True)
        return 0
    live = write_angel_config()
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "data", "engine.pid"), "w") as f:
        f.write(str(os.getpid()))
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from tk.live import Engine
    engine = Engine()

    def announce_start():
        # Wait for bootstrap + Angel auto-login so the start message states
        # the ACTUAL mode, not just that credentials exist.
        deadline = time.time() + 240
        while time.time() < deadline:
            if getattr(engine, "mode", None) == "LIVE" or \
                    getattr(engine, "phase", None) == "error":
                break
            time.sleep(2)
        mode = "LIVE (Angel One)" if getattr(engine, "mode", None) == "LIVE" \
            else "DEMO (Yahoo delayed) — Angel login not confirmed, check logs"
        send_telegram(f"▶️ TradeKing cloud engine started {now:%d %b %H:%M} IST — {mode}. "
                      f"All grades (A+/A/B/C), S1+S2. Signals 09:15-14:00, tracked to 15:15 square-off. "
                      f"🧪 Paper variant (mild regime + allocator, max 3/day) and 🧪 PAPER V2 running beside main signals, labelled PAPER / PAPER V2.")

    import threading
    threading.Thread(target=announce_start, daemon=True).start()

    def login_retry():
        # Wrapper-only recovery: if the engine's one-shot Angel auto-login
        # times out (seen 1 Jan 2027 after cloud restarts), it otherwise
        # stays in DEMO all day. Retry the engine's own login in-process
        # every 90s until LIVE; strategy files untouched.
        time.sleep(150)  # let bootstrap + first auto-login finish
        attempts = 0
        while getattr(engine, "mode", None) != "LIVE" and attempts < 40:
            if dt.datetime.now(IST).time() > dt.time(15, 15):
                return
            attempts += 1
            try:
                engine.login("", "")
                print(f"[login-retry] Angel LIVE recovered on attempt "
                      f"{attempts}", flush=True)
                send_telegram(
                    f"✅ TradeKing Angel login recovered "
                    f"{dt.datetime.now(IST):%H:%M} IST — LIVE feed "
                    f"connected after DEMO gap. Signals before this were "
                    f"on delayed Yahoo data; treat any in that window "
                    f"with caution.")
                return
            except Exception as e:
                print(f"[login-retry] attempt {attempts} failed: "
                      f"{type(e).__name__}", flush=True)
            time.sleep(90)

    threading.Thread(target=login_retry, daemon=True).start()
    # Persistent delivery outbox: what Telegram has confirmed receiving
    # survives restarts, so nothing is silently dropped or duplicated.
    # A signal/status is marked sent ONLY after Telegram confirms; until
    # then every loop retries it (labelled LATE if found after the fact).
    state_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "data", f"sent_{now:%F}.json")
    try:
        sent = json.load(open(state_path))
    except Exception:
        sent = {}

    def save_sent():
        tmp = state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(sent, f)
        os.replace(tmp, state_path)

    # Paper variant beside old logic (Phani approved 2026-12-31): wrapper
    # only, main signals/strategy unchanged. Failure here must never
    # affect the main stream.
    paper = None
    try:
        from paper_variant import PaperVariant
        paper = PaperVariant(send_telegram, fmt_signal)
        print("[paper] variant active: mild regime + allocator max3/day", flush=True)
    except Exception as e:
        print(f"[paper] variant failed to start: {type(e).__name__}", flush=True)
    # Paper V2 beside current paper (Phani approved 2026-12-31): wrapper
    # only, isolated so failure cannot affect main/current streams.
    paper_v2 = None
    try:
        from paper_v2 import PaperV2
        paper_v2 = PaperV2(send_telegram, fmt_signal)
        print("[paper-v2] variant active: current + max2 same-side S1, "
              "drop S2 ORB, cost gate, no star penalty", flush=True)
    except Exception as e:
        print(f"[paper-v2] variant failed to start: {type(e).__name__}",
              flush=True)
    heartbeats = {(11, 0): "S2 midday scan starting",
                  (14, 0): "signal scan window closed, tracking open "
                           "trades to 15:15 square-off"}
    done_hb = set()
    stop_at = now.replace(hour=15, minute=20, second=0, microsecond=0)
    once = "--once" in sys.argv
    try:
        while True:
            for sid, r in list(engine.signals.items()):
                sized = engine.sized(r) if hasattr(engine, "sized") else r
                rec = sent.setdefault(sid, {"signal": False, "status": None})
                if not rec["signal"]:
                    prefix = ("⚠️ LATE (found after interruption, paper "
                              "record only — do not chase)\n"
                              if r.get("late") else "")
                    if send_telegram(prefix + fmt_signal(sized)):
                        rec["signal"] = True
                        save_sent()
                st = r.get("status")
                if rec["signal"] and rec["status"] != st and st in (
                        "T1 HIT", "T2 HIT", "TARGET HIT", "SL HIT",
                        "BE STOP", "SQUARED OFF", "EXPIRED"):
                    if send_telegram(fmt_status(sized)):
                        rec["status"] = st
                        save_sent()
                elif rec["status"] is None and st in ("OPEN", "ENTER"):
                    rec["status"] = st
                    save_sent()
            if paper is not None:
                try:
                    paper.process(engine)
                except Exception as e:
                    print(f"[paper] process error: {type(e).__name__}", flush=True)
            if paper_v2 is not None:
                try:
                    paper_v2.process(engine)
                except Exception as e:
                    print(f"[paper-v2] process error: {type(e).__name__}",
                          flush=True)
            cur = dt.datetime.now(IST)
            key = (cur.hour, cur.minute)
            if key in heartbeats and key not in done_hb:
                done_hb.add(key)
                n_sig = sum(1 for v in sent.values() if v["signal"])
                send_telegram(f"💓 TradeKing alive {cur:%H:%M} IST — "
                              f"{heartbeats[key]}. Mode: "
                              f"{getattr(engine, 'mode', '?')}. "
                              f"Signals sent today: {n_sig}.")
            if once or cur >= stop_at:
                break
            time.sleep(0.5)
    finally:
        n = sum(1 for v in sent.values() if v["signal"])
        send_telegram(f"⏹️ TradeKing cloud engine stopped — {n} signal(s) sent today.")
        summaries = []
        for variant in (paper, paper_v2):
            if variant is not None:
                try:
                    summaries.append(variant.summary(engine))
                except Exception:
                    pass
        if summaries:
            send_telegram("\n".join(summaries))
        try:
            engine.shutdown()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
