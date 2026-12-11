"""Auto-arb pilot: sizing, leg order, unwind, kill switch, and the Novig paper client."""
from decimal import Decimal as D
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
import urllib.parse

from arbwatch import arbscan, novig_paper as np, pilot, signing
from arbwatch.arbscan import MarketGroup, Quote

NOW = 1_800_000_000.0
START = NOW + 7200  # Pregame.
U = '00000000-0000-4000-8000-0000000000{:02d}'
BOS, LAL, MKT, EVT = U.format(1), U.format(2), U.format(3), U.format(4)


def make_arb(a='kalshi', b='novig', odds=('2.10', '2.10'), start=START, event='e1', market='h2h'):
    names = ('Boston Celtics', 'Los Angeles Lakers')
    quotes = (Quote(a, names[0], D(odds[0]), NOW), Quote(b, names[1], D(odds[1]), NOW))
    g = MarketGroup(event, 'basketball_nba', 'Lakers @ Celtics', start, market, '', names, quotes)
    arb = arbscan.find_arb(g, arbscan.Settings(include_live=True), D('100'), NOW)
    assert arb is not None
    return arb


class Seq:
    """rand(): returns the scripted values in order."""
    def __init__(self, *values):
        self.values = list(values)

    def __call__(self):
        return self.values.pop(0) if self.values else 0.0


def catalog_fetch(url):
    path = urllib.parse.urlsplit(url).path
    ms = int(START * 1000)
    if path.endswith('/catalog/events'):
        items = [{'eventId': EVT, 'league': 'NBA', 'status': 'OPEN_PREGAME', 'startsTs': ms}]
    else:
        items = [{'marketId': MKT, 'eventId': EVT, 'marketType': 'MONEY', 'status': 'OPEN', 'strike': '0',
                  'startsTs': ms, 'fee': {'preGame': {'coefficient': '0.03'}},
                  'outcomes': [{'name': 'BOS', 'outcomeId': BOS, 'status': 'TBD'},
                               {'name': 'LAL', 'outcomeId': LAL, 'status': 'TBD'}]}]
    return np._Resp({'items': items, 'next': None})


class FakeNovig:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def place(self, outcome_id, price, qty, tif='FOK'):
        self.calls.append((outcome_id, price, qty, tif))
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        if r == 'FILLED':
            return {'status': 'FILLED', 'filled': qty, 'orderId': U.format(9)}
        if r == 'HALF':
            return {'status': 'CANCELED', 'filled': qty // 2, 'orderId': U.format(9)}
        return {'status': r, 'filled': 0, 'orderId': U.format(9)}


class Base(unittest.TestCase):
    def make(self, rand=Seq(), novig=None, **settings):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = pilot.PilotSettings(enabled=True, **settings)
        venue = pilot.NovigPaper(novig, catalog_fetch, clock=lambda: NOW) if novig else None
        p = pilot.Pilot(Path(tmp.name) / 'pilot.db', s, venue, clock=lambda: NOW, rand=rand)
        self.addCleanup(p.close)
        return p


class Settings(unittest.TestCase):
    def test_defaults_are_off_and_small(self):
        s = pilot.load_settings({})
        self.assertFalse(s.enabled)
        self.assertEqual((s.bankroll, s.max_per_arb, s.daily_loss_stop), (D('200'), D('20'), D('25')))

    def test_bad_values_refused(self):
        for raw in ({'pilot': {'bogus': 1}}, {'pilot': {'enabled': 'yes'}},
                    {'pilot': {'max_per_arb': '0'}}, {'pilot': {'max_arbs_per_day': 0}}):
            with self.assertRaises(ValueError):
                pilot.load_settings(raw)


class Simulated(Base):
    def test_disabled_takes_nothing(self):
        p = self.make()
        p.settings = pilot.PilotSettings(enabled=False)
        self.assertEqual(p.take([make_arb()]), [])

    def test_both_legs_fill_and_stay_under_the_cap(self):
        p = self.make(Seq(0.1, 0.1, 0.1))
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'done')
        arb = p.db.execute('SELECT * FROM pilot_arbs').fetchone()
        self.assertLessEqual(D(arb['cost']), D('20'))
        self.assertGreater(D(arb['profit']), 0)
        cash = p.cash(NOW)
        self.assertLess(cash['kalshi'], D('50'))
        self.assertLess(cash['novig'], D('50'))
        later = sum(p.cash(float('inf')).values())
        self.assertGreaterEqual(later, D('200') + D(arb['profit']))  # The winner pays back at settle time.

    def test_first_leg_miss_costs_nothing(self):
        p = self.make(Seq(0.99))
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'missed')
        self.assertEqual(sum(p.cash(float('inf')).values()), D('200'))

    def test_second_leg_miss_unwinds_with_a_loss(self):
        p = self.make(Seq(0.1, 0.99))
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'unwound')
        self.assertLess(D(r['profit']), 0)
        self.assertEqual(sum(p.cash(float('inf')).values()), D('200') + D(r['profit']))

    def test_same_market_taken_once(self):
        p = self.make(Seq(0.1, 0.1, 0.1))
        p.take([make_arb()])
        self.assertEqual(p.take([make_arb()]), [])

    def test_gemini_and_stale_prices_are_left_alone(self):
        p = self.make()
        self.assertEqual(p.take([make_arb(b='gemini')]), [])
        self.assertEqual(p.take([make_arb(odds=('2.5', '2.5'), event='e2')]), [])

    def test_prophetx_leg_goes_first(self):
        p = self.make(Seq(0.99))
        p.take([make_arb(a='kalshi', b='prophetx')])
        order = p.db.execute('SELECT venue FROM pilot_orders').fetchone()
        self.assertEqual(order['venue'], 'prophetx')

    def test_runs_out_of_cash(self):
        p = self.make(Seq(*[0.1] * 30), bankroll=D('20'), max_per_arb=D('20'))
        results = p.take([make_arb(event=f'e{i}') for i in range(4)])
        self.assertEqual(results[-1]['status'], 'skipped')
        self.assertIn('not enough cash', results[-1]['reason'])


class KillSwitch(Base):
    def test_stop_and_resume(self):
        p = self.make(Seq(0.1, 0.1, 0.1))
        p.stop()
        self.assertEqual(p.take([make_arb()]), [])
        p.resume()
        self.assertEqual(len(p.take([make_arb()])), 1)

    def test_daily_loss_stop_trips(self):
        p = self.make(Seq(*[0.1, 0.99] * 10), daily_loss_stop=D('1'))
        p.take([make_arb(event=f'e{i}') for i in range(10)])
        self.assertIn('daily loss stop', p.killed())
        self.assertLess(p.db.execute('SELECT COUNT(*) FROM pilot_arbs').fetchone()[0], 10)

    def test_max_arbs_per_day(self):
        p = self.make(Seq(*[0.99] * 10), max_arbs_per_day=2)
        self.assertEqual(len(p.take([make_arb(event=f'e{i}') for i in range(5)])), 2)
        self.assertIsNone(p.killed())  # A cap, not a kill.


class RealNovigPaper(Base):
    def test_novig_goes_first_as_a_real_fok_order(self):
        fake = FakeNovig('FILLED')
        p = self.make(Seq(0.1, 0.1), novig=fake)
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'done')
        outcome, price, qty, tif = fake.calls[0]
        self.assertEqual((outcome, tif), (LAL, 'FOK'))
        self.assertTrue(np.on_grid(int(price * 1000)))
        self.assertLessEqual(price, 1 / D('2.10') + D('0.0006'))
        orders = p.db.execute('SELECT venue, mode FROM pilot_orders ORDER BY id').fetchall()
        self.assertEqual([tuple(o) for o in orders], [('novig', 'novig_paper'), ('kalshi', 'sim')])

    def test_rejected_fok_is_a_free_miss(self):
        p = self.make(novig=FakeNovig('REJECTED'))
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'missed')

    def test_unwind_buys_the_other_side(self):
        fake = FakeNovig('FILLED', 'FILLED')
        p = self.make(Seq(0.99), novig=fake)
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'unwound')
        self.assertEqual((fake.calls[1][0], fake.calls[1][3]), (BOS, 'IOC'))
        self.assertLess(D(r['profit']), 0)
        self.assertGreater(D(r['profit']), D('-2'))

    def test_partial_unwind_trips_the_kill_switch(self):
        p = self.make(Seq(0.99), novig=FakeNovig('FILLED', 'HALF'))
        p.take([make_arb()])
        self.assertIn('open position', p.killed())
        self.assertEqual(p.db.execute('SELECT status FROM pilot_arbs').fetchone()[0], 'unhedged')

    def test_unknown_state_or_location_refusal_stops(self):
        for result, word in (('UNKNOWN', 'unknown'), (np.NovigPaperError('x', 451), 'location')):
            p = self.make(novig=FakeNovig(result))
            p.take([make_arb(), make_arb(event='e2')])
            self.assertIn(word, p.killed())
            self.assertEqual(p.db.execute('SELECT COUNT(*) FROM pilot_arbs').fetchone()[0], 1)

    def test_partial_fok_fill_is_unknown_and_stops(self):
        p = self.make(novig=FakeNovig('HALF'))
        p.take([make_arb(), make_arb(event='e2')])
        self.assertIn('part', p.killed())
        self.assertEqual(p.db.execute('SELECT status FROM pilot_arbs').fetchone()[0], 'stopped')

    def test_unexpected_error_after_a_real_fill_stops_and_keeps_the_record(self):
        class Broken(pilot.Simulated):
            def buy(self, leg, live):
                raise KeyError('boom')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        venue = pilot.NovigPaper(FakeNovig('FILLED'), catalog_fetch, clock=lambda: NOW)
        p = pilot.Pilot(Path(tmp.name) / 'p.db', pilot.PilotSettings(enabled=True), venue, sim=Broken(),
                        clock=lambda: NOW)
        self.addCleanup(p.close)
        p.take([make_arb(), make_arb(event='e2')])
        self.assertIn('unexpected', p.killed())
        row = p.db.execute('SELECT status, cost FROM pilot_arbs').fetchone()
        self.assertEqual(row[0], 'stopped')
        self.assertGreater(D(row[1]), 0)  # The filled Novig leg is on the books.

    def test_second_leg_without_cash_unwinds_instead_of_overspending(self):
        p = self.make(Seq(0.99), novig=FakeNovig('FILLED', 'FILLED'))
        with p.db:  # Kalshi cash gone after sizing (e.g. another arb settled first).
            p.db.execute("INSERT INTO pilot_cash (venue, amount, effective_at, note) VALUES ('kalshi', '-50', 0, 'test')")
        [r] = p.take([make_arb()])
        self.assertIn(r['status'], ('skipped', 'unwound'))
        self.assertGreaterEqual(p.cash()['kalshi'], 0)

    def test_live_and_unmatched_games_are_simulated(self):
        fake = FakeNovig()
        p = self.make(Seq(0.99, 0.99), novig=fake)
        p.take([make_arb(start=NOW - 600), make_arb(market='spreads', event='e2')])
        self.assertEqual(fake.calls, [])


class Grid(unittest.TestCase):
    def test_snap_down(self):
        self.assertEqual(np.snap_down(D('0.667')), D('0.665'))
        self.assertEqual(np.snap_down(D('0.0505')), D('0.050'))
        self.assertEqual(np.snap_down(D('0.9534')), D('0.953'))
        self.assertIsNone(np.snap_down(D('0.0004')))

    def test_order_price_allows_feed_rounding(self):
        self.assertEqual(np.order_price(D('1') / D('0.665') + D('0.0004')), D('0.665'))

    def test_fee_rounds_up(self):
        self.assertEqual(np.fee(D('0.06'), D('0.5'), 10000), D('1.50000'))
        self.assertEqual(np.fee(D('0.03'), D('0.5'), 1), D('0.00008'))


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Opener:
    def __init__(self, script):
        self.script, self.requests = list(script), []

    def open(self, req, timeout=None):
        self.requests.append((req.get_method(), urllib.parse.urlsplit(req.full_url)))
        code, body = self.script.pop(0)
        if code >= 400:
            raise urllib.error.HTTPError(req.full_url, code, 'x', {}, io.BytesIO(b'{"code":"X"}'))
        return Reply(json.dumps(body).encode())


class PaperClient(unittest.TestCase):
    def client(self, script):
        seed = bytes(range(32))
        self.opener = Opener(script)
        self.t = [NOW]
        return np.Client(('ed25519', seed), U.format(7), self.opener, clock=lambda: self.t[0],
                         sleep=lambda s: self.t.__setitem__(0, self.t[0] + s))

    def test_only_paper_host_and_listed_routes(self):
        c = self.client([])
        with self.assertRaises(np.NovigPaperError):
            c.send('POST', '/v3/account/subaccounts/x/transfer', {})
        with self.assertRaises(np.NovigPaperError):
            c.send('DELETE', '/v3/orders')  # Cancel-all is not on the list.
        self.assertEqual(np.HOST, 'https://api.paper.novig.com')
        with self.assertRaises(np.NovigPaperError):
            np.public_fetch('https://api.novig.com/v3/public/catalog/events')

    def test_place_sends_once_and_waits_through_404(self):
        c = self.client([(201, {'orderId': U.format(9)}), (404, None),
                         (200, {'status': 'FILLED', 'remaining': 0})])
        r = c.place(LAL, D('0.475'), 100)
        self.assertEqual((r['status'], r['filled']), ('FILLED', 100))
        posts = [r for r in self.opener.requests if r[0] == 'POST']
        self.assertEqual(len(posts), 1)
        self.assertTrue(all(u.netloc == 'api.paper.novig.com' for _, u in self.opener.requests))

    def test_lost_answer_is_unknown_not_resent(self):
        c = self.client([(503, None)])
        r = c.place(LAL, D('0.475'), 100)
        self.assertEqual(r['status'], 'UNKNOWN')
        self.assertEqual(len(self.opener.requests), 1)

    def test_read_error_after_placing_is_unknown(self):
        c = self.client([(201, {'orderId': U.format(9)}), (429, None)])
        self.assertEqual(c.place(LAL, D('0.475'), 100)['status'], 'UNKNOWN')

    def test_still_pending_is_cancelled_then_unknown(self):
        pending = (200, {'status': 'PENDING', 'remaining': 100})
        c = self.client([(201, {'orderId': U.format(9)})] + [pending] * 30 + [(200, {}), pending])
        r = c.place(LAL, D('0.475'), 100)
        self.assertEqual(r['status'], 'UNKNOWN')
        self.assertIn('DELETE', [m for m, _ in self.opener.requests])

    def test_refusal_raises_with_code(self):
        c = self.client([(451, None)])
        with self.assertRaises(np.NovigPaperError) as ctx:
            c.place(LAL, D('0.475'), 100)
        self.assertEqual(ctx.exception.code, 451)

    def test_setup_opens_subaccount_and_funds_it(self):
        c = self.client([(201, {'keyId': U.format(5)}), (202, {'transferId': U.format(6), 'status': 'Applied'}),
                         (200, {'balance': '50.00000'})])
        with tempfile.TemporaryDirectory() as tmp:
            out = np.setup(c, Path(tmp), D('50'))
            self.assertEqual((out['keyId'], out['transfer'], out['balance']), (U.format(5), 'Applied', '50.00000'))
            pem = Path(tmp) / np.TRADING_PEM
            self.assertEqual(pem.stat().st_mode & 0o777, 0o600)
            self.assertEqual(signing.load_private_key(pem.read_text())[0], 'ed25519')
            self.assertIsNotNone(np.trading_client(Path(tmp)))


if __name__ == '__main__':
    unittest.main()


class VenueSim:
    """Simulated fills decided per venue, so threads can't swap the outcomes."""
    def __init__(self, fills, boom=()):
        self.fills, self.boom, self.unwound = fills, boom, []

    def buy(self, leg, live):
        if leg['venue'] in self.boom:
            raise RuntimeError('network fell over')
        ok = self.fills[leg['venue']]
        payout = pilot._cents(leg['stake'] * leg['odds'])
        return {'ok': ok, 'cost': leg['stake'] if ok else D(0), 'payout': payout if ok else D(0),
                'mode': 'sim', 'status': 'FILLED' if ok else 'MISSED', 'price': None, 'qty': None}

    def unwind(self, leg, fill, live):
        self.unwound.append(leg['venue'])
        loss = pilot._cents(fill['cost'] * D('0.03'))
        return {'ok': True, 'hedged': True, 'loss': loss, 'refund_now': fill['cost'] - loss,
                'refund_later': D(0), 'mode': 'sim', 'status': 'UNWOUND', 'price': None, 'qty': None}


class Together(Base):
    def make_together(self, fills, boom=(), clock=NOW):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sim = VenueSim(fills, boom)
        p = pilot.Pilot(Path(tmp.name) / 'pilot.db', pilot.PilotSettings(enabled=True, order_mode='together'),
                        sim=sim, clock=lambda: clock, rand=Seq(0.1))
        self.addCleanup(p.close)
        return p, sim

    def test_setting(self):
        self.assertEqual(pilot.load_settings({'pilot': {'order_mode': 'together'}}).order_mode, 'together')
        self.assertEqual(pilot.load_settings({}).order_mode, 'risky_first')
        with self.assertRaises(ValueError):
            pilot.load_settings({'pilot': {'order_mode': 'yolo'}})

    def test_both_fill(self):
        p, _ = self.make_together({'kalshi': True, 'novig': True}, clock=NOW + 2)
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'done')
        arb = p.db.execute('SELECT * FROM pilot_arbs').fetchone()
        self.assertEqual((arb['mode'], arb['quote_age_ms']), ('together', 2000))
        self.assertIsNotNone(arb['took_ms'])
        self.assertEqual(len([o for o in p.db.execute('SELECT ms FROM pilot_orders') if o['ms'] is not None]), 2)
        s = pilot.summary(p)
        self.assertEqual(s['timing']['quote_age_ms'], 2000)
        self.assertIn('Speed (median): prices 2.0 s old', pilot.describe(s))

    def test_one_miss_unwinds_the_filled_leg(self):
        p, sim = self.make_together({'kalshi': False, 'novig': True})
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'unwound')
        self.assertEqual(sim.unwound, ['novig'])
        self.assertEqual(sum(p.cash(float('inf')).values()), D('200') + D(r['profit']))

    def test_both_miss_costs_nothing(self):
        p, sim = self.make_together({'kalshi': False, 'novig': False})
        [r] = p.take([make_arb()])
        self.assertEqual(r['status'], 'missed')
        self.assertEqual(sum(p.cash(float('inf')).values()), D('200'))

    def test_error_on_one_leg_after_the_other_filled_stops(self):
        p, _ = self.make_together({'kalshi': True, 'novig': True}, boom=('novig',))
        self.assertEqual(p.take([make_arb()]), [])
        self.assertTrue(p.killed())
        arb = p.db.execute('SELECT * FROM pilot_arbs').fetchone()
        self.assertEqual(arb['status'], 'stopped')
        self.assertGreater(D(arb['cost']), 0)  # The Kalshi leg that filled is on the record.

    def test_old_database_gets_the_new_columns(self):
        import sqlite3
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'pilot.db'
        old = pilot.SCHEMA
        db = sqlite3.connect(path)
        db.executescript(old)
        db.close()
        p = pilot.Pilot(path, pilot.PilotSettings(enabled=True), clock=lambda: NOW)
        self.addCleanup(p.close)
        cols = {r['name'] for r in p.db.execute('PRAGMA table_info(pilot_arbs)')}
        self.assertTrue({'mode', 'quote_age_ms', 'took_ms'} <= cols)
