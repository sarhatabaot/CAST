"""Counters for /health/metrics: page requests and TNS reports.

Gunicorn runs several processes and the worker is another container, so the counts are kept in
Redis, in one hash. Without Redis as the cache (development, tests) they are kept in this process.
Redis starts empty after a restart; Prometheus expects counters to do that.
"""
import logging
import threading
import time
from collections import Counter, defaultdict
from functools import lru_cache

import redis
from django.conf import settings

logger = logging.getLogger(__name__)

REDIS_KEY = "cast:metrics"
BUCKETS = ("0.1", "0.3", "1", "3", "10", "30", "+Inf")  # seconds
TNS_OUTCOMES = (
    "sent",  # TNS accepted it
    "refused",  # CAST would not send it, and told the user why
    "rejected",  # TNS answered that the report is wrong
    "failed",  # an error on the way, e.g. TNS not answering
)
# Not counted: the monitoring's own requests.
SKIPPED_VIEWS = {"health", "health-metrics"}

_local = Counter()
_local_lock = threading.Lock()


@lru_cache(maxsize=1)
def _redis():
    """The Redis the cache uses, or None."""
    cache = settings.CACHES["default"]
    if not cache["BACKEND"].endswith("RedisCache"):
        return None
    return redis.Redis.from_url(cache["LOCATION"], socket_timeout=0.5, socket_connect_timeout=0.5)


def _add(amounts):
    """Add to the counters. Counting must never break what is being counted."""
    try:
        client = _redis()
        if client is None:
            with _local_lock:
                _local.update(amounts)
            return
        with client.pipeline(transaction=False) as pipe:
            for field, amount in amounts.items():
                pipe.hincrbyfloat(REDIS_KEY, field, amount)
            pipe.execute()
    except Exception as e:
        logger.warning("Could not count %s: %s", next(iter(amounts)), e)


def _read():
    client = _redis()
    if client is None:
        with _local_lock:
            return dict(_local)
    return {field.decode(): float(value) for field, value in client.hgetall(REDIS_KEY).items()}


def count_request(view, status, seconds):
    bucket = next(b for b in BUCKETS if seconds <= float(b))
    _add({
        f"requests|{view}|{status // 100}xx": 1,
        f"seconds|{view}": round(seconds, 4),
        f"bucket|{view}|{bucket}": 1,
    })


def count_tns_report(outcome):
    _add({f"tns|{outcome}": 1})


def to_prometheus():
    requests, buckets, seconds, tns = defaultdict(dict), defaultdict(dict), {}, {}
    for field, value in _read().items():
        kind, *labels = field.split("|")
        if kind == "requests":
            requests[labels[0]][labels[1]] = value
        elif kind == "bucket":
            buckets[labels[0]][labels[1]] = value
        elif kind == "seconds":
            seconds[labels[0]] = value
        elif kind == "tns":
            tns[labels[0]] = value

    # Prometheus only sees a counter rise if it has seen it before the rise, so the ones that
    # alerts watch are there from the start, at 0.
    errors = sum(by_status.get("5xx", 0) for by_status in requests.values())
    lines = [
        "# HELP cast_http_errors_total Requests answered with a server error (5xx), all views.",
        "# TYPE cast_http_errors_total counter",
        f"cast_http_errors_total {errors:.0f}",
        "# HELP cast_tns_reports_total TNS reports, by how they ended.",
        "# TYPE cast_tns_reports_total counter",
    ]
    lines += [f'cast_tns_reports_total{{outcome="{o}"}} {tns.get(o, 0):.0f}' for o in TNS_OUTCOMES]
    lines += [
        "# HELP cast_http_requests_total Requests, by Django view and class of status code.",
        "# TYPE cast_http_requests_total counter",
    ]
    for view, by_status in sorted(requests.items()):
        for status, count in sorted({"5xx": 0, **by_status}.items()):
            lines.append(f'cast_http_requests_total{{view="{view}",status="{status}"}} {count:.0f}')
    lines += [
        "# HELP cast_http_request_duration_seconds Time to answer, by Django view.",
        "# TYPE cast_http_request_duration_seconds histogram",
    ]
    for view, by_bucket in sorted(buckets.items()):
        total = 0
        for bucket in BUCKETS:
            total += by_bucket.get(bucket, 0)
            lines.append(
                f'cast_http_request_duration_seconds_bucket{{view="{view}",le="{bucket}"}} {total:.0f}'
            )
        lines.append(f'cast_http_request_duration_seconds_sum{{view="{view}"}} {seconds.get(view, 0):.4f}')
        lines.append(f'cast_http_request_duration_seconds_count{{view="{view}"}} {total:.0f}')
    return "\n".join(lines) + "\n"


class MetricsMiddleware:
    """Counts every request by view. An exception in a view arrives here as its 500 response."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.monotonic()
        response = self.get_response(request)
        match = request.resolver_match
        # No view: an unknown address, or a redirect made before one was looked up.
        view = match.view_name if match else "none"
        if view not in SKIPPED_VIEWS:
            count_request(view, response.status_code, time.monotonic() - start)
        return response
