"""The Odds API v4 client (https://the-odds-api.com/liveapi/guides/v4/).

Read-only odds snapshots. The API key travels in the x-api-key header, never in
the URL, and redirects are refused so the key is not forwarded elsewhere.
Prices are snapshots the provider refreshes every 10-60 seconds: they are
screening evidence, not order books, and carry no depth.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import urllib.error
import urllib.parse
import urllib.request

from .links import market_url
from .models import money

API = 'https://api.the-odds-api.com/v4'
MARKETS = ('h2h', 'spreads', 'totals')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_time(value) -> float:
    if not isinstance(value, str):
        raise ValueError('Missing timestamp')
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc).timestamp()


@dataclass(frozen=True)
class Quote:
    event_id: str
    sport: str
    sport_title: str
    home: str
    away: str
    commence: float
    market: str
    outcome: str
    point: Decimal | None
    venue: str
    venue_title: str
    decimal: Decimal
    updated_at: float
    link: str | None = None

    @property
    def title(self):
        return f'{self.away} @ {self.home}'


def _link(venue, raw):
    try:
        return market_url(venue, raw) if isinstance(raw, str) else None
    except ValueError:
        return None  # Only links to the venue's own official host are kept.


def parse_odds(events, sport_titles=None) -> list[Quote]:
    """Flatten an /odds response. Malformed entries are skipped one by one."""
    if not isinstance(events, list):
        raise ValueError('Expected a list of events')
    quotes = []
    for event in events:
        try:
            event_id, sport = str(event['id']), str(event['sport_key'])
            home, away = str(event['home_team']), str(event['away_team'])
            commence = parse_time(event['commence_time'])
        except (KeyError, TypeError, ValueError):
            continue
        title = (sport_titles or {}).get(sport) or event.get('sport_title') or sport
        for book in event.get('bookmakers') or []:
            if not isinstance(book, dict) or not isinstance(book.get('key'), str):
                continue
            venue = book['key']
            for market in book.get('markets') or []:
                if not isinstance(market, dict) or market.get('key') not in MARKETS:
                    continue
                try:
                    # Market-level last_update is the provider's freshness
                    # signal; it stops advancing when a market is suspended.
                    updated = parse_time(market.get('last_update') or book.get('last_update'))
                except (TypeError, ValueError):
                    continue
                for outcome in market.get('outcomes') or []:
                    try:
                        price = outcome['price']
                        if isinstance(price, bool) or not isinstance(price, (int, float, str)):
                            continue
                        decimal = money(str(price))
                        point = outcome.get('point')
                        point = None if point is None else money(str(point))
                        if not decimal.is_finite() or decimal <= 1:
                            continue
                        quotes.append(Quote(
                            event_id, sport, str(title), home, away, commence,
                            market['key'], str(outcome['name']), point, venue,
                            str(book.get('title') or venue), decimal, updated,
                            _link(venue, outcome.get('link') or market.get('link'))))
                    except (KeyError, TypeError, ValueError):
                        continue
    return quotes


class Client:
    def __init__(self, key: str, *, timeout=15, opener=None):
        if not isinstance(key, str) or not key.strip():
            raise ValueError('Missing Odds API key')
        self.key = key.strip()
        self.timeout = timeout
        self.opener = opener or urllib.request.build_opener(NoRedirect)
        self.remaining = None
        self.used = None
        self.last_cost = None

    def _get(self, path, params=None):
        query = urllib.parse.urlencode(params or {})
        url = f'{API}{path}' + (f'?{query}' if query else '')
        request = urllib.request.Request(url, headers={
            'x-api-key': self.key, 'Accept': 'application/json',
            'User-Agent': 'arbwatch-screen'})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                body = response.read(20_000_001)
                headers = response.headers
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            hint = {401: 'API key rejected', 422: 'invalid request parameters',
                    429: 'rate or quota limit reached'}.get(code, 'request failed')
            raise RuntimeError(f'Odds API: {hint} (HTTP {code})') from None
        if len(body) > 20_000_000:
            raise ValueError('Odds API response too large')
        for attr, header in (('remaining', 'x-requests-remaining'),
                             ('used', 'x-requests-used'), ('last_cost', 'x-requests-last')):
            value = headers.get(header)
            if value is not None:
                try:
                    setattr(self, attr, int(float(value)))
                except ValueError:
                    pass
        return json.loads(body)

    def sports(self):
        """In-season sports. Free: does not use quota."""
        data = self._get('/sports/')
        if not isinstance(data, list):
            raise ValueError('Unexpected /sports response')
        return [s for s in data if isinstance(s, dict) and s.get('active')
                and not s.get('has_outrights') and isinstance(s.get('key'), str)]

    def events(self, sport, start: float, end: float):
        """Event list without odds. Free: does not use quota."""
        data = self._get(f'/sports/{urllib.parse.quote(sport)}/events', {
            'commenceTimeFrom': _iso(start), 'commenceTimeTo': _iso(end)})
        if not isinstance(data, list):
            raise ValueError('Unexpected /events response')
        return data

    def odds(self, sport, bookmakers, markets, start: float, end: float):
        """Costs len(markets) credits per 10 bookmakers; nothing if no events."""
        return self._get(f'/sports/{urllib.parse.quote(sport)}/odds', {
            'bookmakers': ','.join(bookmakers), 'markets': ','.join(markets),
            'oddsFormat': 'decimal', 'includeLinks': 'true',
            'commenceTimeFrom': _iso(start), 'commenceTimeTo': _iso(end)})


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def credit_cost(markets, bookmakers) -> int:
    return len(markets) * max(1, -(-len(bookmakers) // 10))
