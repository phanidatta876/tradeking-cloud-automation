"""TradeKing supervisor: keep cloud_runner.py alive during market hours.

Wrapper only — no strategy logic. Every 5s on Mon-Fri 09:00-15:15 IST
(NSE holidays skipped via cloud_runner.is_market_day), if the engine
process is not running: verify 17/17 strategy files byte-identical to
Phani's Drive originals, then restart the engine and alert on Telegram.
If integrity fails, do not start; alert urgently instead.
"""
import datetime as dt
import filecmp
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ORIG = ('/home/hatch/workspace/user/incoming/extracted/'
        'NSE TRADE KING/tk')
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
sys.path.insert(0, HERE)
from cloud_runner import is_market_day, send_telegram  # noqa: E402


def log(msg):
    print(f"[{dt.datetime.now(IST):%F %T} IST] supervisor: {msg}", flush=True)


def engine_alive():
    # Main engine PID only: multiprocessing pool workers share the same
    # command line and can outlive the main process as orphans.
    try:
        pid = int(open(os.path.join(HERE, 'data', 'engine.pid')).read())
        cmd = open(f'/proc/{pid}/cmdline', 'rb').read().decode(
            errors='ignore')
        return 'cloud_runner' in cmd
    except Exception:
        return False


def integrity_ok():
    files = [f for f in os.listdir(os.path.join(HERE, 'tk'))
             if f.endswith('.py')]
    if len(files) != 17:
        return False, f'{len(files)} files, expected 17'
    bad = [f for f in files
           if not filecmp.cmp(os.path.join(HERE, 'tk', f),
                              os.path.join(ORIG, f), shallow=False)]
    return (not bad), (','.join(bad) if bad else '17/17')


def start_engine():
    today = dt.datetime.now(IST).strftime('%F')
    logf = open(os.path.join(HERE, 'logs', f'{today}.log'), 'a')
    logf.write(f"[supervisor {dt.datetime.now(IST):%F %T} IST] "
               f"integrity 17/17 ok, restarting engine\n")
    logf.flush()
    subprocess.Popen(
        [os.path.join(HERE, '.venv/bin/python'),
         os.path.join(HERE, 'cloud_runner.py')],
        cwd=HERE, stdout=logf, stderr=subprocess.STDOUT,
        start_new_session=True)


def main():
    import fcntl
    lock = open(os.path.join(HERE, 'data', 'supervisor.lock'), 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log('another supervisor already running; exiting')
        return
    log('started')
    last_alert = 0
    while True:
        now = dt.datetime.now(IST)
        in_window = (is_market_day(now.date())
                     and dt.time(9, 0) <= now.time() <= dt.time(15, 15))
        if in_window and not engine_alive():
            ok, detail = integrity_ok()
            if ok:
                log('engine dead, integrity 17/17, restarting')
                start_engine()
                if time.time() - last_alert > 600:
                    send_telegram(
                        f"⚠️ TradeKing engine was found stopped at "
                        f"{now:%H:%M} IST — supervisor restarted it "
                        f"(integrity 17/17, your strategy unchanged). "
                        f"Angel LIVE start message will follow.")
                    last_alert = time.time()
                time.sleep(90)  # bootstrap; don't double-start
            else:
                log(f'INTEGRITY FAILED: {detail} — not starting')
                if time.time() - last_alert > 600:
                    send_telegram(
                        f"🚨 TradeKing integrity check FAILED ({detail}) "
                        f"at {now:%H:%M} IST — engine NOT started, "
                        f"no signals will be sent. Check urgently.")
                    last_alert = time.time()
                time.sleep(60)
        time.sleep(5)


if __name__ == '__main__':
    main()
