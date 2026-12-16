"""One-shot helper: send a sample Alert to each Watch's configured Channels.

Samples are derived from `watches.json`, so each message uses that watch's real site
wording ("sold out" vs "not bookable") and its real `notify_on` headline — the point is to
see what an actual alert will look like, not just to prove the bot token works.

Every message is prefixed with a TEST banner, because these land in a shared group.

Usage (PowerShell):
    $env:TELEGRAM_BOT_TOKEN = "..."
    $env:TELEGRAM_CHAT_ID   = "..."
    $env:DISCORD_WEBHOOK_URL = "..."
    python send_test_message.py                  # one message per watch
    python send_test_message.py odyssey-d5-friday  # only the named watch(es)

Exits 0 on success, 1 on any failure.
"""
from __future__ import annotations

import logging
import os
import sys
from datetime import date, datetime, timedelta

from check_showtimes import (
    SITES,
    CHANNELS,
    watch_defaults,
    Alert,
    MovieWatch,
    SeatWatch,
    seat_alert,
    Showtime,
    Watch,
    title_from_slug,
    build_alert,
    format_movie_message,
    load_config,
    load_watches,
    resolve_target_date,
    send_alert,
)

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

BANNER = "🧪 <b>TEST</b> — verifying the notifier. Not a real alert, please ignore."

log = logging.getLogger("send_test_message")


def sample_groups(watch: Watch) -> "dict[str, list[Showtime]]":
    """Fake showtimes shaped like the real thing: some bookable, some not."""
    if watch.site == "vox":
        booking = "https://egy.voxcinemas.com/booking/0047-sample"
        return {
            "Standard": [
                Showtime(time="1:45pm", href=f"{booking}1"),
                Showtime(time="5:00pm", href=f"{booking}2"),
            ],
            "GOLD": [
                Showtime(time="8:00pm", href="", soldout=True),
            ],
        }
    booking = "https://district5.scenecinemas.com/showtime-sample"
    return {
        "IMAX": [
            Showtime(time="04:00 PM", href=f"{booking}1"),
            Showtime(time="08:00 PM", href="", soldout=True),
        ],
        "Premiere": [
            Showtime(time="09:30 PM", href=f"{booking}2"),
        ],
    }


def sample_date(watch: Watch) -> date:
    """The watch's real target date, or a near-future stand-in if it's already passed."""
    target = resolve_target_date(watch)
    return target if target >= date.today() else date.today() + timedelta(days=3)



def _sample_movie_groups(watch: MovieWatch, today: date, bookable: bool) -> dict:
    """Four plausible showtimes on the Watch's own Cinemas and screen types."""
    booking = "https://egy.voxcinemas.com/booking/0047-sample"
    if watch.cinemas == "all":
        cinemas = ["City Centre Almaza", "Mall of Egypt"]
    else:
        names = {slug: name for site in SITES.values() for slug, name in site.cinema_names.items()}
        cinemas = [names[slug] for slug in watch.cinemas if slug in names][:2] or ["City Centre Almaza"]
    screens = watch.experiences or ["Standard", "GOLD", "IMAX"]
    pattern = [screens[0], screens[0], screens[1 % len(screens)], screens[2 % len(screens)]]
    groups: dict = {}
    for i, time in enumerate(["1:45pm", "5:00pm", "8:00pm", "7:30pm"]):
        cinema = cinemas[0] if i < 3 or len(cinemas) == 1 else cinemas[1]
        target = today + timedelta(days=3 if i < 3 else 4)
        st = (Showtime(time=time, href=f"{booking}{i + 1}") if bookable
              else Showtime(time=time, href="", soldout=True))
        groups.setdefault(cinema, {}).setdefault(target, {}).setdefault(pattern[i], []).append(st)
    return groups


def _sample_title(watch) -> str:
    slug = next((slug for slugs in watch.movie.values() for slug in slugs), "")
    title = title_from_slug(slug or " ".join(next(iter(watch.match.values()))))
    if title.endswith(" Infinity Vision"):
        title = title[:-len(" Infinity Vision")] + " (Infinity Vision)"
    return title


def sample_movie_alert(watch: MovieWatch, today: date, published: bool = False) -> Alert:
    """Build a plausible Movie watch Alert with the production formatter."""
    groups = _sample_movie_groups(watch, today, bookable=not published)
    texts = {channel: CHANNELS[channel].mention_prefix(watch.mention) +
             format_movie_message(channel, _sample_title(watch), groups, 4, published=published,
                                  more_to_come=published and watch.notify_on == "both")
             for channel in watch.channels}
    return Alert(texts=texts, mentions=list(watch.mention))


def sample_movie_alerts(watch: MovieWatch, today: date) -> "list[Alert]":
    """One sample per message the Watch can send: posted and/or bookable."""
    kinds = {"bookable": [False], "published": [True], "both": [True, False]}[watch.notify_on]
    return [sample_movie_alert(watch, today, published) for published in kinds]


def sample_seat_alert(watch: SeatWatch) -> Alert:
    """Use the real seat formatter with clearly synthetic seat labels/booking identity."""
    time = datetime.strptime(watch.earliest, "%H:%M").strftime("%I:%M%p").lstrip("0").lower()
    st = Showtime(time=time if watch.earliest >= "10:00" else "10:00pm",
                  href="https://egy.voxcinemas.com/booking/0047-sample",
                  cinema=SITES[watch.site].cinema_names[watch.cinema_slug],
                  experience=(watch.experiences or ["IMAX"])[0])
    labels = ["K-20", "K-19"] + [f"F-{i}" for i in range(10, 8 + max(watch.min_free, 14))]
    start = max(watch.start_date, date.today())
    return seat_alert(watch, _sample_title(watch), start, st, labels)


def main(argv: "list[str]") -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    path, timezone = watch_defaults(os.environ)
    watches = load_watches(path, timezone)
    wanted = set(argv)
    if wanted:
        unknown = wanted - {w.id for w in watches}
        if unknown:
            print(f"Unknown watch id(s): {', '.join(sorted(unknown))}", file=sys.stderr)
            return 1
        watches = [w for w in watches if w.id in wanted]

    cfg = load_config(watches, os.environ)
    failures = []
    for watch in watches:
        if isinstance(watch, SeatWatch):
            alerts = [sample_seat_alert(watch)]
        elif isinstance(watch, MovieWatch):
            alerts = sample_movie_alerts(watch, date.today())
        else:
            site = SITES[watch.site]
            headline = "is now bookable!" if watch.notify_on == "bookable" else "showtimes are live!"
            alerts = [build_alert(
                watch=watch,
                movie=title_from_slug(watch.movie_slug),
                cinema=(title_from_slug(watch.cinema_slug) if watch.cinema_slug
                        else site.default_cinema or watch.site.title()),
                target=sample_date(watch),
                groups=sample_groups(watch),
                soldout_label=site.soldout_label,
                headline=headline,
            )]
        for alert in alerts:
            texts = {}
            for channel, text in alert.texts.items():
                banner = BANNER.replace("<b>TEST</b>", CHANNELS[channel].bold("TEST"))
                texts[channel] = banner + "\n\n" + text
            log.info("[%s] sending sample to %s", watch.id, ", ".join(texts))
            try:
                send_alert(cfg, Alert(texts=texts, mentions=alert.mentions))
            except Exception as exc:  # noqa: BLE001 — keep trying the other Watches
                log.error("[%s] failed: %s", watch.id, exc)
                if watch.id not in failures:
                    failures.append(watch.id)

    log.info("%d sample Alert(s) sent — check the configured Channels", len(watches) - len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # noqa: BLE001
        logging.error("failed: %s", e)
        sys.exit(1)
