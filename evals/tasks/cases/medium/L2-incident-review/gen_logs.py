"""Write L2's two generated logs into a directory: ``gen_logs.py DIR``.

``DIR/logs/api.log`` (one line per request, UTC) and ``DIR/logs/worker.log``
(one line per minute, Berlin local time). The output depends on nothing but
this file: a fixed linear congruential generator, no ``random``, no clock.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DAY = datetime(2026, 2, 17, tzinfo=timezone.utc)
START = DAY.replace(hour=13)
END = DAY.replace(hour=16)
FIRST_5XX = DAY.replace(hour=14, minute=7, second=33)
LAST_5XX = DAY.replace(hour=14, minute=52, second=10)
#: Berlin in February is UTC+01:00; the worker logs local time.
WORKER_OFFSET = timedelta(hours=1)
HOSTS = ("api-1", "api-2", "api-3")
ROUTES = (
    ("GET", "/products"),
    ("GET", "/cart"),
    ("POST", "/cart/items"),
    ("POST", "/checkout"),
    ("GET", "/orders"),
)
ERRORS = (500, 502, 503, 504)


class Lcg:
    def __init__(self, seed):
        self.state = seed

    def next(self, bound):
        self.state = (self.state * 1103515245 + 12345) % 2**31
        return (self.state >> 8) % bound


def api_lines():
    rng = Lcg(20260217)
    now = START
    lines = []
    while now < END:
        host = HOSTS[rng.next(3)]
        method, path = ROUTES[rng.next(len(ROUTES))]
        roll = rng.next(100)
        if FIRST_5XX < now < LAST_5XX:
            # api-2 runs the release that breaks: it fails more often.
            failing = roll < (55 if host == "api-2" else 25)
        else:
            failing = False
        if failing:
            status, ms = ERRORS[rng.next(len(ERRORS))], 2000 + rng.next(3000)
        elif roll >= 96:
            status, ms = 404, 20 + rng.next(40)
        elif roll >= 94:
            status, ms = 499, 5000 + rng.next(900)
        else:
            status, ms = 200, 40 + rng.next(260)
        lines.append((now, f"{host} {method} {path} {status} {ms}ms"))
        now += timedelta(seconds=3 + rng.next(9))
    lines.append((FIRST_5XX, "api-2 POST /checkout 503 2411ms"))
    lines.append((LAST_5XX, "api-2 POST /checkout 500 2307ms"))
    lines.sort(key=lambda pair: pair[0])
    return [f"{when:%Y-%m-%dT%H:%M:%SZ} {rest}" for when, rest in lines]


def worker_lines():
    rng = Lcg(424242)
    lines = [
        "# worker-1 queue metrics, one line per minute.",
        "# Times are local: Europe/Berlin (UTC+01:00).",
    ]
    peak = 0
    for minute in range(0, 181):
        when = START + timedelta(minutes=minute)
        calm = 20 + rng.next(40)
        if minute <= 55:
            depth = calm
        elif minute <= 110:
            depth = min(4000, 40 + (minute - 55) * 125)
            peak = depth
        else:
            depth = max(calm, peak - (minute - 110) * 400)
        done = 90 + rng.next(60) if depth < 200 else 10 + rng.next(20)
        local = when + WORKER_OFFSET
        lines.append(f"{local:%Y-%m-%d %H:%M} queue_depth={depth} processed={done}")
    return lines


def main(dest):
    logs = Path(dest) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "api.log").write_text("\n".join(api_lines()) + "\n", encoding="utf-8")
    (logs / "worker.log").write_text("\n".join(worker_lines()) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
