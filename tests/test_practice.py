"""Practice mode: fake Odds API with moving prices, isolated from real data."""
from pathlib import Path
import tempfile
import unittest

from arbwatch import oddsapi, practice
from arbwatch.oddsapi import OddsTracker, load_settings

NOW = 1_800_000_000.0


def settings(**kw):
    return load_settings({'api_key': 'x' * 32, 'extra_markets': 'all', **kw}, required=True)


class Practice(unittest.TestCase):
    def test_outcome_fields_round_trip(self):
        f = practice.outcome_fields
        self.assertEqual(f('h2h', '', 'Lakers'), {'name': 'Lakers'})
        self.assertEqual(f('spreads', '-4.5', 'Celtics -4.5'), {'name': 'Celtics', 'point': -4.5})
        self.assertEqual(f('totals', '220.5', 'Over 220.5'), {'name': 'Over', 'point': 220.5})
        self.assertEqual(f('player_points', 'LeBron James 25.5', 'LeBron James Over 25.5'),
                         {'name': 'Over', 'description': 'LeBron James', 'point': 25.5})
        self.assertEqual(f('player_anytime_td', 'Josh Allen', 'Josh Allen Yes'), {'name': 'Yes', 'description': 'Josh Allen'})

    def test_fake_feed_parses_like_the_real_one_and_moves(self):
        s = settings()
        world = practice.World(practice.synthetic_groups(NOW), NOW, s.bookmakers)
        client = practice.PracticeClient(world, clock=lambda: NOW)
        data, quota, _, _ = client.get('/v4/sports/basketball_nba/odds/', {'markets': 'h2h,spreads,totals'})
        groups, skipped = oddsapi.groups(data, s)
        self.assertEqual(skipped, 0)
        self.assertEqual({g.market for g in groups}, {'h2h', 'spreads', 'totals'})
        self.assertGreater(quota['remaining'], 1000)
        price = lambda t: practice.PracticeClient(world, clock=lambda: t).get(
            '/v4/sports/basketball_nba/odds/', {'markets': 'h2h'})[0][0]['bookmakers'][0]['markets'][0]['outcomes'][0]['price']
        self.assertNotEqual(price(NOW), price(NOW + 90))

    def test_full_scan_with_props_and_no_alerts(self):
        with tempfile.TemporaryDirectory() as d:
            from arbwatch.config import load
            cfg_path = Path(d) / 'config.toml'
            cfg_path.write_text('source = "oddsapi"\ndata_dir = "data"\npoll_seconds = 5\n[oddsapi]\n'
                                'api_key = "0123456789abcdef0123456789abcdef"\nextra_markets = "all"\nalerts = true\n')
            cfg = load(cfg_path)
            p = practice.practice_config(cfg)
            self.assertEqual(p.data_dir, cfg.data_dir / 'practice')
            self.assertFalse(p.oddsapi.alerts)
            self.assertEqual(p.ntfy_url, '')
            report = practice.run(cfg, once=True)
            self.assertTrue(report['practice'])
            self.assertGreater(report['markets_received'], 20)
            self.assertTrue((p.data_dir / 'oddsapi.json').exists())
            self.assertFalse((cfg.data_dir / 'oddsapi.json').exists())  # real scan file untouched
