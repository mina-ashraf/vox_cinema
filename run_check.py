"""Run check_showtimes.py, staying quiet about one-off failures.

VOX's firewall now and then refuses a single GitHub Actions machine (HTTP 403), and the
next check on a new machine works. So a failed check is only counted in health.json:

- Failures 1-2 in a row: logged, run stays green (no GitHub failure email).
- Failure 3 in a row (~30 minutes with a 10-minute timer): one Telegram/Discord warning,
  and the run is marked failed so GitHub emails too. While it keeps failing, the run is
  marked failed again every REMIND_EVERY failures (~3 hours) as a reminder.
- First working check after a warning: one "working again" message, counter reset.

A crash before any watch runs (bad watches.json, missing secrets) is not counted: it
fails the run straight away, because it won't fix itself.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import check_showtimes as cs

HEALTH_PATH = Path(__file__).resolve().parent / "health.json"
THRESHOLD = 3
REMIND_EVERY = 18

log = logging.getLogger("run_check")


class ErrorCollector(logging.Handler):
    """Keeps the checker's ERROR lines so a warning can say why checks fail."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def load_health(path: Path = HEALTH_PATH) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_health(health: dict, path: Path = HEALTH_PATH) -> None:
    """Write only when something changed, so normal runs don't commit anything."""
    if health == load_health(path) or (not health and not path.exists()):
        return
    path.write_text(json.dumps(health, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def reason(errors: list[str]) -> str:
    if any("HTTP 403" in message for message in errors):
        return "the VOX website refused the checks (HTTP 403, its firewall blocked them)."
    if errors:
        text = errors[-1]
        return text if len(text) <= 200 else text[:197] + "..."
    return "Unknown error; see GitHub → Actions."


def notify(text: str) -> bool:
    """Send one plain message to every Channel the Watches use. True if all got it."""
    path, timezone = cs.watch_defaults(os.environ)
    watches = cs.load_watches(path, timezone)
    cfg = cs.load_config(watches, os.environ)
    channels = list(dict.fromkeys(channel for watch in watches for channel in watch.channels))
    texts = {channel: cs.CHANNELS[channel].escape(text) for channel in channels}
    try:
        cs.send_alert(cfg, cs.Alert(texts=texts, mentions=[]))
        return True
    except Exception as exc:  # noqa: BLE001 — a failed warning must not crash the run
        log.error("could not send health message: %s", exc)
        return False


def local_time(now: datetime) -> str:
    _, timezone = cs.watch_defaults(os.environ)
    return now.astimezone(ZoneInfo(timezone)).strftime("%H:%M on %a %d %b")


def run(main=cs.main, send=notify, now: datetime | None = None,
        path: Path = HEALTH_PATH) -> int:
    now = now or datetime.now(ZoneInfo("UTC"))
    collector = ErrorCollector()
    logging.getLogger().addHandler(collector)
    try:
        code = main()
    except Exception as exc:  # noqa: BLE001 — config or code problem: fail loudly now
        log.error("fatal: %s", exc)
        return 1
    finally:
        logging.getLogger().removeHandler(collector)

    health = load_health(path)
    if code == 0:
        if health.get("warned"):
            sent = send("✅ VOX alerts are working again\n"
                        f"Checks have been reading VOX normally since {local_time(now)}. "
                        "Anything that changed while they were blocked was checked just now.")
            if not sent:
                return 0  # keep the warning on record and try again next run
        save_health({}, path)
        return 0

    failed = int(health.get("failed_runs", 0)) + 1
    health = {**health, "failed_runs": failed}
    health.setdefault("since", now.isoformat(timespec="seconds"))
    if failed < THRESHOLD:
        log.warning("check failed (%d in a row) - staying quiet until %d", failed, THRESHOLD)
        save_health(health, path)
        return 0
    if not health.get("warned"):
        since = datetime.fromisoformat(health["since"])
        health["warned"] = bool(send(
            "⚠️ VOX alerts: checks are failing\n"
            f"The last {failed} checks (since {local_time(since)}) could not read VOX, "
            "so new showtimes and seats may be delayed.\n"
            f"Reason: {reason(collector.messages)}\n"
            "It keeps trying every 10 minutes and will message you when it works again."))
    save_health(health, path)
    return 1 if (failed - THRESHOLD) % REMIND_EVERY == 0 else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.exit(run())
