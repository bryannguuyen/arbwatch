"""Public REST capture for adapter research. No credentials or trading methods.

These point-in-time captures are NOT streaming feeds. Rules and fees always
remain unverified, so their normalized books cannot produce scanner signals.
"""
from . import __version__

from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_FLOOR
import json
import math
from pathlib import Path
import re
import time
import urllib.request
from urllib.parse import urlsplit

from .models import Book, Level, money
from .links import nba_market_url
from .notify import NoRedirect
from .runtime import write_status

MAX_BYTES = 2_000_000
# Watch-only third venue. Deliberately NOT in BASES, which drives the
# Kalshi/Polymarket alert pipeline.
NOVIG_BASE = 'https://api.novig.com/v3/public'
BASES = {
    'kalshi': 'https://external-api.kalshi.com/trade-api/v2',
    'polymarket_us': 'https://gateway.polymarket.us/v1',
}


@dataclass(frozen=True)
class Response:
    url: str
    requested_at: float
    received_at: float
    body: str
    headers: dict[str, str] = field(default_factory=dict)
    elapsed_seconds: float | None = None

    def json(self):
        # Preserve decimal JSON numbers before they can become binary floats.
        value = json.loads(self.body, parse_float=str)
        if not isinstance(value, dict):
            raise ValueError('Expected an API object')
        return value


def get_public(url: str) -> Response:
    """One bounded GET, no retries, redirects, credentials, or cached fallback."""
    parsed = urlsplit(url)
    bases = (*BASES.values(), 'https://gateway.polymarket.us/v2', NOVIG_BASE,
             'https://api.gemini.com/v1/prediction-markets')
    if (not any(url.startswith(base + '/') for base in bases)
            or parsed.username or parsed.password or parsed.fragment
            or any(c.isspace() or ord(c) < 32 for c in url)):
        raise ValueError('Only documented public venue endpoints are allowed')
    request = urllib.request.Request(url, headers={
        'Accept': 'application/json', 'User-Agent': f'arbwatch/{__version__} public-research',
        'Cache-Control': 'no-cache',
    }, method='GET')
    started = time.time()
    monotonic_start = time.monotonic()
    with urllib.request.build_opener(NoRedirect).open(request, timeout=10) as response:
        if response.status != 200:
            raise ValueError('Unexpected market-data status')
        body = response.read(MAX_BYTES + 1)
        # Keep only public freshness evidence, never cookies or arbitrary headers.
        headers = {}
        for name in ('Date', 'Age', 'Cache-Control', 'CF-Cache-Status', 'X-Cache', 'Last-Modified'):
            value = getattr(response, 'headers', {}).get(name)
            if isinstance(value, str):
                headers[name.lower()] = value
    if len(body) > MAX_BYTES:
        raise ValueError('Market-data response exceeds 2 MB')
    result = Response(url, started, time.time(), body.decode('utf-8'), headers,
                      time.monotonic() - monotonic_start)
    result.json()
    return result


def timestamp(value: str) -> float:
    if not isinstance(value, str):
        raise ValueError('Missing exchange timestamp')
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('Exchange timestamp must include a timezone')
    seconds = result.timestamp()
    if not math.isfinite(seconds):
        raise ValueError('Invalid exchange timestamp')
    return seconds


def levels(rows, *, complement=False, polymarket=False) -> tuple[Level, ...]:
    if not isinstance(rows, list):
        raise ValueError('Missing complete depth array')
    depth = {}
    for row in rows:
        if polymarket:
            if (not isinstance(row, dict) or not isinstance(row.get('px'), dict)
                    or row['px'].get('currency') != 'USD'):
                raise ValueError('Expected a USD price level')
            price, quantity = money(row['px']['value']), money(row['qty'])
        else:
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError('Expected a price/quantity pair')
            price, quantity = money(row[0]), money(row[1])
        if not 0 < price < 1 or quantity <= 0:
            raise ValueError('Unsupported price or quantity')
        if not polymarket and (price % Decimal('.0001') or quantity % Decimal('.01')):
            raise ValueError('Unsupported Kalshi fixed-point precision')
        if complement:
            price = Decimal(1) - price
        if price in depth:
            raise ValueError('Duplicate aggregated depth level')
        depth[price] = quantity
    # Whole units only; round displayed fractional liquidity DOWN at each level.
    return tuple(Level(price, int(quantity.to_integral_value(rounding=ROUND_FLOOR)))
                 for price, quantity in sorted(depth.items()) if quantity >= 1)


def normalize(venue: str, market_id: str, metadata: Response, orderbook: Response) -> list[Book]:
    meta, data = metadata.json(), orderbook.json()
    if venue == 'kalshi':
        market = meta['market']
        if (not isinstance(market, dict) or market.get('ticker') != market_id
                or market.get('market_type') != 'binary'
                or money(market.get('notional_value_dollars')) != 1):
            raise ValueError('Expected matching binary market with $1 payout')
        depth = data['orderbook_fp']
        yes = levels(depth['no_dollars'], complement=True)
        no = levels(depth['yes_dollars'], complement=True)
        # REST has no exchange observation timestamp. A request time is useful
        # for research provenance, but MUST NOT assert source freshness.
        observed = orderbook.requested_at
        healthy = False
        tradable = market.get('status') == 'active'
    elif venue == 'polymarket_us':
        market = meta['market']
        depth = data['marketData']
        if (not isinstance(market, dict) or market.get('slug') != market_id
                or not isinstance(depth, dict) or depth.get('marketSlug') != market_id):
            raise ValueError('Market identity mismatch')
        yes = levels(depth['offers'], polymarket=True)
        no = levels(depth['bids'], complement=True, polymarket=True)
        observed = timestamp(depth['transactTime'])
        healthy = observed <= orderbook.received_at
        tradable = (depth.get('state') == 'MARKET_STATE_OPEN'
                    and market.get('active') is True and market.get('closed') is False
                    and market.get('archived') is False)
    else:
        raise ValueError('Unsupported venue')
    return [Book(venue, venue, market_id, f'unreviewed:{venue}:{market_id}', side,
                 observed, asks, None, rules_verified=False, tradable=tradable,
                 healthy=healthy, market_url=nba_market_url(venue, market, side))
            for side, asks in (('yes', yes), ('no', no))]


def book_dict(book: Book) -> dict:
    return {
        'venue': book.venue, 'liquidity_pool': book.liquidity_pool,
        'market_id': book.market_id, 'settlement_group': book.settlement_group,
        'outcome': book.outcome, 'observed_at': book.observed_at,
        'asks': [[str(level.price), level.quantity] for level in book.levels],
        'fee_per_contract': None, 'rules_verified': False,
        'tradable': book.tradable, 'healthy': book.healthy,
        'market_url': book.market_url,
    }


def capture(venue: str, market_id: str, output: Path) -> dict:
    if venue not in BASES or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', market_id):
        raise ValueError('Invalid venue or market identifier')
    base = BASES[venue]
    metadata_path = f'/markets/{market_id}' if venue == 'kalshi' else f'/market/slug/{market_id}'
    book_path = f'/markets/{market_id}/' + ('orderbook' if venue == 'kalshi' else 'book')
    # Each capture is a complete independent snapshot, never merged with an old
    # book. On failure no new file is published and existing timestamps age out.
    metadata = get_public(base + metadata_path)
    orderbook = get_public(base + book_path)
    try:
        books = normalize(venue, market_id, metadata, orderbook)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError('Malformed venue response') from exc
    result = {
        'schema_version': 1,
        'kind': 'UNVERIFIED_REST_CAPTURE',
        'venue': venue, 'market_id': market_id,
        'captured_at': orderbook.received_at,
        'timestamp_basis': 'request_start_unverified' if venue == 'kalshi' else 'exchange_transactTime',
        'limitations': 'No verified fees/rules, no streaming continuity, no actionable signals.',
        'responses': {'metadata': asdict(metadata), 'orderbook': asdict(orderbook)},
        'books': [book_dict(book) for book in books],
    }
    if len(json.dumps(result, indent=2).encode('utf-8')) > MAX_BYTES:
        raise ValueError('Combined capture exceeds snapshot size limit')
    output.parent.mkdir(parents=True, exist_ok=True)
    write_status(output, result)
    return result
