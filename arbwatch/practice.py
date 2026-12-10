"""Practice mode: a fake Odds API for testing the board. No key, no credits, unlimited.

Replays the games and markets from your last real scan (data/oddsapi.json) with prices
that drift up and down every few seconds, so arbs, +EV bets, middles and steam come and
go. With no saved scan it makes up a few NBA games. Everything is written to
data/practice/, never mixed with real scans, and practice never sends phone alerts.
"""
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time

NUMBER = re.compile(r'-?\d+(?:\.\d+)?')
BET = ('kalshi', 'polymarket_us', 'novig', 'prophetx')


def _unit(*parts) -> float:
    h = hashlib.sha256('|'.join(map(str, parts)).encode()).hexdigest()
    return int(h[:12], 16) / float(16 ** 12)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def outcome_fields(market_key: str, line: str, label: str) -> dict | None:
    """Turn a board label back into an Odds API outcome (name/point/description)."""
    last = line.rsplit(' ', 1)[-1] if line else ''
    if not line:
        return {'name': label}
    if 'spreads' in market_key and NUMBER.fullmatch(line):
        name, _, point = label.rpartition(' ')
        return {'name': name, 'point': float(point)} if name and NUMBER.fullmatch(point.lstrip('+')) else None
    if NUMBER.fullmatch(line):
        name, _, point = label.rpartition(' ')
        return {'name': name, 'point': float(line)} if name else None
    who, point = (line.rsplit(' ', 1)[0], float(last)) if NUMBER.fullmatch(last) and ' ' in line else (line, None)
    if not label.startswith(who + ' '):
        return None
    name = label[len(who) + 1:]
    if point is not None:
        name = name.rsplit(' ', 1)[0]
    out = {'name': name, 'description': who}
    if point is not None:
        out['point'] = point
    return out


def synthetic_groups(now: float) -> list:
    """A small made-up NBA slate in the board's group format."""
    teams = [('Lakers', 'Celtics'), ('Knicks', 'Heat'), ('Nuggets', 'Suns'), ('Warriors', 'Kings'),
             ('Bucks', '76ers'), ('Mavericks', 'Thunder')]
    players = {'Lakers': 'LeBron James', 'Knicks': 'Jalen Brunson', 'Nuggets': 'Nikola Jokic',
               'Warriors': 'Stephen Curry', 'Bucks': 'Giannis Antetokounmpo', 'Mavericks': 'Luka Doncic'}
    out = []
    for i, (away, home) in enumerate(teams):
        eid, start = f'practice{i}', now + 1800 + i * 3600
        base = dict(event_id=eid, sport='basketball_nba', title=f'{away} @ {home}', commence_at=start)
        p = 0.35 + 0.3 * _unit('fav', i)
        books = (*BET, 'fanduel', 'draftkings')
        vig = {'novig': 0.005, 'fanduel': 0.045, 'draftkings': 0.045, 'prizepicks': 0.07, 'underdog': 0.07}

        def q(labels, probs, vb=books):
            out = []
            for v in vb:
                for lab, pr in zip(labels, probs):
                    off = (_unit('off', i, v, lab) - 0.5) * 0.02  # Each app is a bit off the true price.
                    out.append({'venue': v, 'outcome': lab,
                                'odds': str(round(1 / min(0.95, max(0.05, pr * (1 + vig.get(v, 0.01)) + off)), 3))})
            return out
        out.append({**base, 'market_key': 'h2h', 'line': '', 'quotes': q([away, home], [p, 1 - p])})
        spread = round((p - 0.5) * 20) + 0.5
        out.append({**base, 'market_key': 'spreads', 'line': str(-spread),
                    'quotes': q([f'{away} {"+" if spread > 0 else ""}{spread}', f'{home} {"+" if -spread > 0 else ""}{-spread}'], [0.5, 0.5])})
        total = 220.5 + round(10 * _unit('tot', i))
        out.append({**base, 'market_key': 'totals', 'line': str(total), 'quotes': q([f'Over {total}', f'Under {total}'], [0.5, 0.5])})
        who = players[away]
        for stat, pt in (('player_points', 25.5), ('player_rebounds', 7.5), ('player_assists', 6.5)):
            labels = [f'{who} Over {pt}', f'{who} Under {pt}']
            qs = q(labels, [0.5, 0.5], (*BET, 'fanduel', 'draftkings', 'prizepicks', 'underdog'))
            out.append({**base, 'market_key': stat, 'line': f'{who} {pt}', 'quotes': qs})
        # Pick'em Fantasy Score line (DFS apps only, like The Odds API's player_fantasy_points).
        fpt = 42.5 + round(4 * _unit('fpt', i))
        labels = [f'{who} Over {fpt}', f'{who} Under {fpt}']
        out.append({**base, 'market_key': 'player_fantasy_points', 'line': f'{who} {fpt}',
                    'quotes': q(labels, [0.5, 0.5], ('prizepicks', 'underdog'))})
    return out


class World:
    """Games and markets with prices that move over time."""

    def __init__(self, groups: list, now: float, bookmakers=None):
        starts = [g['commence_at'] for g in groups if isinstance(g.get('commence_at'), (int, float))]
        # Keep replayed games upcoming: slide the slate so the first game starts in 30 min.
        self.shift = max(0.0, now + 1800 - min(starts)) if starts else 0.0
        self.events = {}
        wanted = set(bookmakers or ())
        for g in groups:
            try:
                eid, sport, key, line = g['event_id'], g['sport'], g['market_key'], g.get('line') or ''
                away, _, home = g['title'].partition(' @ ')
            except (KeyError, TypeError, AttributeError):
                continue
            ev = self.events.setdefault(eid, {'id': eid, 'sport_key': sport, 'sport_title': sport,
                                              'commence': float(g['commence_at']) + self.shift,
                                              'home_team': home or None, 'away_team': away or None,
                                              'books': {}})
            for q in g.get('quotes') or []:
                venue = q.get('venue')
                if wanted and venue not in wanted:
                    continue
                try:
                    price = float(q['odds'])
                except (KeyError, TypeError, ValueError):
                    continue
                fields = outcome_fields(key, line, q.get('outcome') or '')
                if not fields or price <= 1:
                    continue
                out = {**fields, 'base': price}
                if q.get('url'):
                    out['link'] = q['url']
                if q.get('bet_limit'):
                    out['bet_limit'] = q['bet_limit']
                ev['books'].setdefault(venue, {}).setdefault(key, []).append(out)

    def price(self, eid, venue, key, o, now) -> float:
        """Base price nudged by a slow wave plus a little noise; bet venues move more."""
        tag = (eid, venue, key, o['name'], o.get('description'), o.get('point'))
        amp = (0.025 if venue in BET else 0.01) * (0.3 + _unit('amp', *tag))
        period = 120 + 480 * _unit('period', *tag)
        wave = math.sin(2 * math.pi * now / period + 6.283 * _unit('phase', *tag))
        noise = (_unit('noise', *tag, int(now // 15)) - 0.5) * 0.01
        p = min(0.97, max(0.03, 1 / o['base'] + amp * wave / 2 + noise))
        return round(1 / p, 3)

    def event(self, ev, now, markets=None):
        books = []
        for venue, mk in ev['books'].items():
            ms = [{'key': key, 'last_update': _iso(now - 2),
                   'outcomes': [{**{k: v for k, v in o.items() if k != 'base'},
                                 'price': self.price(ev['id'], venue, key, o, now)} for o in outs]}
                  for key, outs in mk.items() if markets is None or key in markets]
            if ms:
                books.append({'key': venue, 'title': venue, 'last_update': _iso(now - 2), 'markets': ms})
        return {'id': ev['id'], 'sport_key': ev['sport_key'], 'sport_title': ev['sport_title'],
                'commence_time': _iso(ev['commence']), 'home_team': ev['home_team'],
                'away_team': ev['away_team'], 'bookmakers': books}


class PracticeClient:
    """Stands in for oddsapi.Client: same get() shape, answers from the World."""

    def __init__(self, world: World, clock=None):
        self.world, self.clock = world, clock or time.time
        self.calls = 0

    def __repr__(self):
        return 'PracticeClient()'

    def _sport(self, sport):
        return [e for e in self.world.events.values() if sport == 'upcoming' or e['sport_key'] == sport]

    def get(self, path: str, params: dict):
        now, self.calls = self.clock(), self.calls + 1
        quota = {'remaining': 1_000_000, 'used': self.calls, 'last': 0}
        parts = path.strip('/').split('/')  # v4/sports/{sport}/...
        markets = set((params.get('markets') or '').split(',')) - {''} or None
        if parts == ['v4', 'sports']:
            data = [{'key': s, 'active': True} for s in sorted({e['sport_key'] for e in self.world.events.values()})]
        elif len(parts) == 4 and parts[3] == 'odds':
            data = [self.world.event(e, now, markets) for e in self._sport(parts[2])]
        elif len(parts) == 4 and parts[3] == 'events':
            data = [{k: e[k] for k in ('id', 'sport_key', 'home_team', 'away_team')} | {'commence_time': _iso(e['commence'])}
                    for e in self._sport(parts[2])]
        elif len(parts) == 6 and parts[5] in ('markets', 'odds'):
            ev = self.world.events.get(parts[4])
            if ev is None:
                from .oddsapi import OddsApiError
                raise OddsApiError('Odds API HTTP 404: request failed')
            if parts[5] == 'markets':
                data = {'id': ev['id'], 'bookmakers': [{'key': v, 'markets': [{'key': k} for k in mk]}
                                                       for v, mk in ev['books'].items()]}
            else:
                data = self.world.event(ev, now, markets)
        else:
            data = []
        # Same shape as the real client: parse floats as text.
        data = json.loads(json.dumps(data), parse_float=str, parse_int=str)
        return data, quota, now, now


def load_world(real_data_dir: Path, settings, now: float) -> tuple[World, str]:
    try:
        saved = json.loads((Path(real_data_dir) / 'oddsapi.json').read_text(encoding='utf-8'))
        groups = saved.get('groups') or []
    except (OSError, ValueError, AttributeError):
        groups = []
    real = World(groups, now, settings.bookmakers) if groups else None
    if real is None or not real.events:
        return World(synthetic_groups(now), now, settings.bookmakers), 'made-up NBA games'
    if len(real.events) >= 6:
        return real, f'your last real scan ({len(real.events)} games)'
    # A thin last scan: add made-up games so there is enough to click through.
    extra = World(synthetic_groups(now), now, settings.bookmakers)
    real.events.update(extra.events)
    return real, f'your last real scan plus {len(extra.events)} made-up games'


def practice_config(cfg):
    """Same settings, but fake feed: own data folder, no alerts, no credit limits."""
    o = replace(cfg.oddsapi, api_key='practice-mode', auto_scan=True, alerts=False, ev_alerts=False,
                momentum_alerts=False, middle_alerts=False, min_minutes_between_calls=0.25,
                max_credits_per_day=10_000_000, min_credits_left=0,
                max_events_per_scan=max(cfg.oddsapi.max_events_per_scan, 12))
    return replace(cfg, data_dir=Path(cfg.data_dir) / 'practice', source='oddsapi', oddsapi=o,
                   ntfy_url='')


def run(cfg, port=8766, seconds=20, once=False):
    """Scan the fake feed every `seconds` and serve the board on `port`."""
    from .dashboard import make_server
    from .oddsapi import OddsTracker
    from .paper import Paper
    pcfg = practice_config(cfg)
    pcfg.data_dir.mkdir(parents=True, exist_ok=True)
    world, origin = load_world(cfg.data_dir, pcfg.oddsapi, time.time())
    factory = lambda o, limits, data_dir: OddsTracker(o, limits, data_dir, client=PracticeClient(world))
    tracker = factory(pcfg.oddsapi, pcfg.limits, pcfg.data_dir)
    stop = threading.Event()

    def scan():
        tracker.poll()
        if tracker.fresh:
            tracker.report['practice'] = True
            from .runtime import write_status
            write_status(pcfg.data_dir / 'oddsapi.json', tracker.report)
            paper = Paper(pcfg.data_dir / 'paper.db', pcfg.paper)  # One per thread (SQLite).
            try:
                paper.record(getattr(tracker, 'paper_candidates', []))
            finally:
                paper.close()
        return tracker.report

    def loop():
        while not stop.is_set():
            try:
                scan()
            except Exception as exc:  # Practice must never crash the board.
                print(f'Practice scan failed ({type(exc).__name__})', flush=True)
            stop.wait(seconds)

    if once:
        return scan()
    server = make_server(pcfg, port, tracker_factory=factory)
    threading.Thread(target=loop, daemon=True).start()
    print(f'PRACTICE MODE (fake prices from {origin}; no credits, no alerts, nothing is bet)\n'
          f'Board: http://127.0.0.1:{server.server_port}  |  new prices every {seconds}s  |  Ctrl+C to stop',
          flush=True)
    try:
        server.serve_forever(poll_interval=.25)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
    return 0
