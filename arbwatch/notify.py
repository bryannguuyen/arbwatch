import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .links import market_url
from .models import money


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward a private topic token to a redirected destination.
        return None


def link_headers(payload: dict) -> tuple[dict, list[str]]:
    actions, links = [], []
    for side in ('yes', 'no'):
        url = market_url(payload[f'{side}_venue'], payload.get(f'{side}_market_url'))
        if url:
            label = f"Open {side.upper()} market"
            actions.append({'action': 'view', 'label': label, 'url': url, 'clear': False})
            links.append(f"{side.upper()} market: {url}")
    headers = {}
    if actions:
        # One tap opens the first leg; both actions remain available in ntfy.
        headers['Click'] = actions[0]['url']
        headers['Actions'] = json.dumps(actions, ensure_ascii=True)
    return headers, links


def message(payload: dict) -> tuple[str, dict]:
    headers, links = link_headers(payload)
    if payload.get('kind') == 'CONDITIONAL_OPPORTUNITY':
        if payload.get('rechecked_at') is None:
            raise ValueError('A live opportunity must be rechecked before delivery')
        checked = datetime.fromtimestamp(payload['rechecked_at'], timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
        expires = datetime.fromtimestamp(payload['expires_at'], timezone.utc).strftime('%H:%M:%S UTC')
        body = (
            f"CONDITIONAL OPPORTUNITY | {payload['title']}\n"
            f"YES {payload['yes_team']}: {payload['quantity']} on {payload['yes_venue']} "
            f"at or below ${money(payload['yes_limit_price']):.4f}\n"
            f"NO {payload['yes_team']} ({payload['no_team']} wins): {payload['quantity']} on {payload['no_venue']} "
            f"at or below ${money(payload['no_limit_price']):.4f}\n"
            f"Max cost including fee allowance: ${money(payload['total_cost']):.2f}\n"
            f"Profit if BOTH legs fill within limits and game settles normally: ${money(payload['conditional_profit']):.2f}\n"
            "One order per leg; standard direct-account fees assumed. Cancellation/postponement can settle differently.\n"
            f"Rechecked {checked}; quote window ends {expires}. Recheck in both apps. No orders submitted."
        )
        body += '\n' + '\n'.join(links)
        headers.update({'Title': 'Arbwatch CONDITIONAL opportunity', 'Priority': 'high'})
        return body, headers
    body = (
        f"SIMULATION ONLY | {payload['settlement_group']}\n"
        f"YES: {payload['quantity']} on {payload['yes_venue']} ({payload['yes_market']})\n"
        f"NO: {payload['quantity']} on {payload['no_venue']} ({payload['no_market']})\n"
        f"Cost including synthetic fees: ${money(payload['total_cost']):.2f}\n"
        f"Conditional paper profit: ${money(payload['conditional_profit']):.2f}\n"
        "No real orders submitted. Recheck price, side and size before acting."
    )
    if links:
        body += '\n' + '\n'.join(links)
    else:
        body += '\nNo market links: this demo has no real pick.'
    headers.update({'Title': 'Arbwatch PAPER candidate', 'Priority': 'default'})
    return body, headers


def publish(url: str, token_env: str, body: str, headers: dict, *, auth_mode='token'):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or not parsed.path.strip('/')
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or any(c.isspace() or ord(c) < 32 for c in url)):
        raise ValueError('Expected an HTTPS ntfy topic URL')
    headers = {**headers, 'Content-Type': 'text/plain; charset=utf-8'}
    if auth_mode == 'token':
        token = os.environ.get(token_env)
        if not token:
            raise ValueError('Configured ntfy token environment variable is missing')
        headers['Authorization'] = f'Bearer {token}'
    elif auth_mode != 'anonymous':
        raise ValueError('Unknown notification authentication mode')
    request = urllib.request.Request(url, data=body.encode(), headers=headers, method='POST')
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=5) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError('Notification rejected')
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        raise RuntimeError(f'Notification rejected (HTTP {code})') from None


def send(url: str, token_env: str, payload: dict, *, auth_mode='token'):
    body, headers = message(payload)
    publish(url, token_env, body, headers, auth_mode=auth_mode)


VENUE_NAMES = {'kalshi': 'Kalshi', 'polymarket_us': 'Polymarket US', 'novig': 'Novig'}


def send_test(url: str, token_env: str, *, auth_mode='token', yes_url=None, no_url=None, source='demo',
              yes_venue='kalshi', no_venue='polymarket_us'):
    if yes_venue not in VENUE_NAMES or no_venue not in VENUE_NAMES or yes_venue == no_venue:
        raise ValueError('Choose two different supported venues')
    headers, links = link_headers({
        'yes_venue': yes_venue, 'no_venue': no_venue,
        'yes_market_url': yes_url, 'no_market_url': no_url,
    })
    headers.update({'Title': 'Arbwatch delivery test', 'Priority': 'default'})
    description = ('Live public prices are being tracked; this test is not a pick.' if source == 'live'
                   else 'The scanner uses fictional demo prices, not live picks.' if source == 'demo'
                   else 'The scanner reads supplied snapshots; this test is not a pick.')
    body = ('TEST ONLY: Arbwatch notifications are connected.\n'
            + description + '\n'
            f'Example pair: YES on {VENUE_NAMES[yes_venue]}, NO on {VENUE_NAMES[no_venue]}.\n'
            'Any attached market links are navigation examples, not an arbitrage signal.\n'
            'No orders were submitted.')
    if links:
        body += '\n' + '\n'.join(links)
    publish(url, token_env, body, headers, auth_mode=auth_mode)
