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
        return "the VOX firewall blocked the checks (HTTP 403)"
    if errors:
        text = errors[-1]
        return text if len(text) <= 200 else text[:197] + "..."
    return "Unknown error; see GitHub → Actions."


def notify(build) -> bool:
    """Send one message to every Channel the Watches use. `build(adapter)` renders it for a
    Channel (so headings can be bold). True if every Channel got it."""
    path, timezone = cs.watch_defaults(os.environ)
    watches = cs.load_watches(path, timezone)
    cfg = cs.load_config(watches, os.environ)
    channels = list(dict.fromkeys(channel for watch in watches for channel in watch.channels))
    texts = {channel: build(cs.CHANNELS[channel]) for channel in channels}
    try:
        cs.send_alert(cfg, cs.Alert(texts=texts, mentions=[]))
        return True
    except Exception as exc:  # noqa: BLE001 — a failed warning must not crash the run
        log.error("could not send health message: %s", exc)
        return False


def local_time(moment: datetime, now: datetime) -> str:
    """'19:00', or '19:00 on Wed 16 Dec' when it isn't today."""
    _, timezone = cs.watch_defaults(os.environ)
    zone = ZoneInfo(timezone)
    local = moment.astimezone(zone)
    text = local.strftime("%H:%M")
    if local.date() != now.astimezone(zone).date():
        text += f" on {local:%a} {local.day} {local:%b}"
    return text


def problem_message(failed: int, since: str, why: str):
    def build(adapter):
        return "\n".join([
            f"⚠️ {adapter.bold('BOT PROBLEM')} · alerts delayed",
            f"Checks failing since {since} ({failed} in a row)",
            "Reason: " + adapter.escape(why),
            "Retrying every 10 min. You'll get ✅ when it's fixed."])
    return build


def recovered_message(since: str):
    def build(adapter):
        return "\n".join([
            f"✅ {adapter.bold('BOT BACK TO NORMAL')}",
            f"Working again since {since}. Anything missed was checked just now."])
    return build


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
            sent = send(recovered_message(local_time(now, now)))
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
        health["warned"] = bool(send(problem_message(failed, local_time(since, now),
                                                     reason(collector.messages))))
    save_health(health, path)
    return 1 if (failed - THRESHOLD) % REMIND_EVERY == 0 else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.exit(run())
