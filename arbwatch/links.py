"""Venue HTTPS navigation links; never submits orders or sets order amounts."""
import re
from urllib.parse import urlencode, urlsplit


HOSTS = {
    "kalshi": {"kalshi.com", "www.kalshi.com"},
    "polymarket_us": {"polymarket.us", "www.polymarket.us"},
    "polymarket us": {"polymarket.us", "www.polymarket.us"},
    "novig": {"novig.com", "www.novig.com"},
}


def market_url(venue: str, value: str | None) -> str | None:
    if value is None:
        return None
    if (not isinstance(venue, str) or not isinstance(value, str) or len(value) > 1500 or not value.isascii()
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("Market link must be an ASCII HTTPS URL")
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.hostname not in HOSTS.get(venue.lower(), set())
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not parsed.path.strip("/") or "\\" in value):
        raise ValueError("Market link must point to the matching supported venue")
    return value


def nba_market_url(venue: str, market: dict, outcome: str) -> str | None:
    """Narrow NBA winner routes observed on the official websites, Nov 2026.

    The mobile app decides whether it opens these HTTPS links and honors the
    selection parameters. Unsupported market formats deliberately have no link.
    """
    if outcome not in ('yes', 'no'):
        raise ValueError('Invalid outcome for market link')
    if venue == 'kalshi':
        from .leagues import by_series
        ticker, event = market.get('ticker', ''), market.get('event_ticker', '')
        league = by_series(event) if isinstance(event, str) else None
        if (league is None or not isinstance(ticker, str)
                or not re.fullmatch(re.escape(league.kalshi_series) + r'-[A-Z0-9]+', event)
                or not re.fullmatch(re.escape(event) + r'-[A-Z0-9]+', ticker)):
            return None
        query = urlencode({'op_market_ticker': ticker, 'op_order_side': outcome})
        return f'https://kalshi.com/markets/{league.kalshi_series.lower()}/x/{event.lower()}?{query}'
    if venue == 'polymarket_us':
        from .leagues import LEAGUES
        slug = market.get('slug', '')
        league = next((lg for lg in LEAGUES.values() if lg.poly_market_type == market.get('sportsMarketType')), None)
        if (league is None or not isinstance(slug, str)
                or not re.fullmatch(r'aec-' + league.key + r'-[a-z0-9]+-[a-z0-9]+-\d{4}-\d{2}-\d{2}', slug)):
            return None
        sides = market.get('marketSides', [])
        if not isinstance(sides, list):
            return None
        matching = [s for s in sides if isinstance(s, dict) and s.get('long') is (outcome == 'yes')]
        if len(matching) != 1 or not re.fullmatch(r'\d+', str(matching[0].get('id', ''))):
            return None
        query = urlencode({'marketSlug': slug, 'outcomeId': matching[0]['id']})
        return f'https://polymarket.us/sports/{league.key}/{slug.removeprefix("aec-")}?{query}'
    return None


def novig_outcome_url(outcome_id: str) -> str | None:
    """Novig web route observed Dec 7, 2026: /events/{outcomeId} redirects to
    /?orderslip_outcomes={outcomeId}, opening the order slip for that team.
    Navigation only: no amount is prefilled and nothing is submitted.
    """
    if not isinstance(outcome_id, str) or not re.fullmatch(
            r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', outcome_id):
        return None
    return f'https://novig.com/events/{outcome_id}'
