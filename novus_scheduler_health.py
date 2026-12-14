"""Local scheduler health and bounded restart of explicitly approved loops."""
import logging
import time

log = logging.getLogger("novus.health")
RECOVERY_INTERVAL = 3600

def check_schedulers(cog, names, recoverable, last_attempt, *, now=None):
    """Observe every named loop; restart only unexpectedly failed allowlisted loops.

    Never restart a cancelled/disabled loop or a running loop. A recovered
    loop must itself have durable idempotency and receipt checks.
    """
    now = time.monotonic() if now is None else now
    states = {}
    for name in names:
        loop = getattr(cog, name, None)
        if loop is None:
            states[name] = "missing"
            continue
        if loop.is_running():
            states[name] = "running"
            continue
        if not loop.failed():
            states[name] = "stopped"
            continue
        states[name] = "failed"
        if name not in recoverable or now - last_attempt.get(name, -float("inf")) < RECOVERY_INTERVAL:
            continue
        last_attempt[name] = now
        try:
            loop.start()
        except Exception:
            log.exception("Scheduler recovery failed loop=%s", name)
        else:
            states[name] = "restart_requested"
            log.warning("Scheduler recovery requested loop=%s", name)
    return states
