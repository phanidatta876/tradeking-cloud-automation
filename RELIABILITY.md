# TradeKing cloud reliability — one-time setup (30 Dec 2026)

Goal: engine online all trading time, signals to Telegram at the same
5-minute candle close as Phani's laptop, no silent misses, Phani never
has to report a miss.

## Layers
1. **Engine** (`cloud_runner.py` + untouched `tk/*.py`, integrity 17/17
   vs Drive originals): Angel LIVE ticks, evaluates at candle close,
   forwards ALL grades A+/A/B/C, S1+S2, grade+session labelled.
   Persistent delivery outbox `data/sent_YYYY-MM-DD.json`: marked sent
   only after Telegram confirms; otherwise retried every 2s loop.
   Telegram send retries 3x. Late signals labelled LATE. All statuses
   forwarded (T1/T2/TARGET/SL/BE STOP/SQUARED OFF/EXPIRED).
   Heartbeats 11:00 + 14:00 IST; start/stop messages daily.
2. **Supervisor** (`supervisor.py`, every 20s, Mon-Fri 09:00-15:15 IST):
   if engine main PID dead -> integrity check -> restart -> Telegram
   alert. Runs as nohup from agent shell (needs authenticated proxy;
   systemd tested 30 Dec and fails Angel login — do not use).
3. **Watchdog hook** (`tradeking-engine-watchdog`, every 1 min):
   if engine or supervisor dead in market window, wakes agent to
   reinstall supervisor, verify LIVE, alert Telegram + TradeKing chat.
   This is the layer that recovers after a cloud VM replacement.
4. **Weekday 09:00 cron** (`tradeking-cloud-weekday`): integrity check,
   ensure supervisor running, verify LIVE, report in TradeKing chat.

## Honest limit
During a VM replacement itself nothing can run. Recovery is automatic
within ~1-2 min of the cloud returning; signals found afterwards are
forwarded LATE-labelled; a tick exit inside the gap can be delayed.
Everything else — crash, feed drop, Telegram failure, restart — is
retried/alerted automatically.

## Never change without Phani
Strategy code, settings (grade B / ₹1L / ₹1,000 / cap 12), all-grades
forwarding, signals-only. Secrets never printed; log quotes scrubbed.

## 30 Dec 2026 ~11:57 IST upgrade (Phani: improve in-cloud, no alternatives)
- Watchdog hook polls every 15s (was 60s) and now restarts the supervisor
  DIRECTLY from the hook script (same proxy env as shell), then wakes an
  agent to verify/report. Wake cooldown 600s -> 180s. Live-tested: killed
  supervisor 11:56:52, hook restarted it 11:57:04 (~12s), engine untouched.
- Supervisor checks engine every 5s (was 20s), singleton flock prevents
  duplicate supervisors.
- Wrapper signal-forward loop 2s -> 0.5s.
- Remaining irreducible gap: while the VM itself is being replaced, no
  process on it runs; recovery now begins within ~15s of the VM returning,
  engine bootstrap ~60-70s (history load), missed signals forwarded LATE.
