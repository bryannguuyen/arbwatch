"""Age evidence for complete REST responses, separate from exchange change time.

A successful HTTP request does not imply a fresh book: CDN Age counts too.
This policy accepts the documented current-snapshot endpoints only. It provides
bounded REST evidence, not streaming continuity or guaranteed execution.
"""
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import math

from .marketdata import Response


@dataclass(frozen=True)
class Freshness:
    snapshot_at: float | None
    age_seconds: float | None
    cache_age_seconds: int | None
    blockers: tuple[str, ...]

    @property
    def usable(self):
        return not self.blockers


def assess(response: Response, now: float, max_age: float,
           *, source_at: float | None = None) -> Freshness:
    blockers = []
    start, end = response.requested_at, response.received_at
    if not all(type(t) in (int, float) and math.isfinite(t) for t in (start, end, now)):
        return Freshness(None, None, None, ('invalid_response_clock',))
    duration = end - start
    if duration < 0 or now < end:
        blockers.append('response_clock_reversed')
    if duration > max_age:
        blockers.append('response_too_slow')
    if response.elapsed_seconds is None:
        blockers.append('monotonic_timing_missing')
    elif (type(response.elapsed_seconds) not in (int, float)
          or not math.isfinite(response.elapsed_seconds) or response.elapsed_seconds < 0
          or abs(response.elapsed_seconds - duration) > 1):
        blockers.append('response_clock_changed')
    h = response.headers
    cache_age = None
    try:
        value = h.get('age', '0')
        if not isinstance(value, str) or not value.isascii() or not value.isdigit():
            raise ValueError('Invalid Age')
        cache_age = int(value)
        date = parsedate_to_datetime(h['date'])
        if date.tzinfo is None:
            raise ValueError('Missing HTTP timezone')
        # Date can be the original response time, or rewritten by the CDN.
        # Age independently bounds cache residence in either case.
        date_at = date.timestamp()
        if date_at > end + 1:
            blockers.append('http_date_in_future')
        cache_status = (h.get('cf-cache-status', '') + ' ' + h.get('x-cache', '')).upper()
        missing_cached_age = ('HIT' in cache_status or 'STALE' in cache_status) and 'age' not in h
        if missing_cached_age and (source_at is None or not 0 <= now - source_at <= max_age):
            blockers.append('cache_age_missing')
        if any(s in cache_status for s in ('STALE', 'UPDATING', 'REVALIDATED')):
            # No origin quote proof is available for an old object revalidated
            # without a body. Require a fresh full snapshot instead.
            blockers.append('cached_response_not_fresh')
        # One extra second covers integer Age/Date precision. Retain the more
        # conservative bound; do not relabel transactTime as a new quote time.
        snapshot_at = min(start - cache_age - 1, date_at)
        if missing_cached_age and source_at is not None:
            # A recent producer timestamp is independent evidence for an
            # object's age. An old one must never be refreshed by HTTP receipt.
            snapshot_at = min(snapshot_at, source_at)
            cache_age = None
        age = now - snapshot_at
        if not 0 <= age <= max_age:
            blockers.append('snapshot_stale')
    except (KeyError, TypeError, ValueError, OverflowError):
        snapshot_at = age = None
        blockers.append('http_freshness_unknown')
    if source_at is not None and (not math.isfinite(source_at) or source_at > end + 1):
        blockers.append('exchange_timestamp_in_future')
    return Freshness(snapshot_at, age, cache_age, tuple(sorted(set(blockers))))
