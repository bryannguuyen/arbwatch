"""Leagues the free direct feed (Kalshi, Polymarket US, Novig) can match exactly.

Each league lists every team with the code each venue uses. Unknown teams fail
closed. Team codes were read from the venues' public catalogs on 2026-12-08.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class League:
    key: str                 # 'nba', also the match-key prefix
    name: str                # Shown in reports
    kalshi_series: str       # Kalshi game-winner series ticker
    poly_market_type: str    # Polymarket US sportsMarketType
    poly_rules_sport: str    # Words before "game" in the Polymarket rules text
    teams: dict              # Polymarket abbreviation -> (Kalshi code, Kalshi city label)
    poly_labels: dict        # Polymarket abbreviation -> prefix in Polymarket rules text
    poly_name_field: str     # Team field after that prefix in the rules text
    novig_league: str        # Novig catalog league
    novig_codes: dict        # Novig outcome name -> Kalshi code (only where they differ)

    def novig_code(self, name):
        code = self.novig_codes.get(name, name)
        return code if code in {c for c, _ in self.teams.values()} else None


NBA = League(
    'nba', 'NBA', 'KXNBAGAME', 'basketball_team_full_game_winner', 'professional basketball',
    {
        'atl': ('ATL', 'Atlanta'), 'bos': ('BOS', 'Boston'), 'bkn': ('BKN', 'Brooklyn'),
        'cha': ('CHA', 'Charlotte'), 'chi': ('CHI', 'Chicago'), 'cle': ('CLE', 'Cleveland'),
        'dal': ('DAL', 'Dallas'), 'den': ('DEN', 'Denver'), 'det': ('DET', 'Detroit'),
        'gs': ('GSW', 'Golden State'), 'hou': ('HOU', 'Houston'), 'ind': ('IND', 'Indiana'),
        'lac': ('LAC', 'Los Angeles C'), 'lal': ('LAL', 'Los Angeles L'), 'mem': ('MEM', 'Memphis'),
        'mia': ('MIA', 'Miami'), 'mil': ('MIL', 'Milwaukee'), 'min': ('MIN', 'Minnesota'),
        'no': ('NOP', 'New Orleans'), 'ny': ('NYK', 'New York'), 'okc': ('OKC', 'Oklahoma City'),
        'orl': ('ORL', 'Orlando'), 'phi': ('PHI', 'Philadelphia'), 'pho': ('PHX', 'Phoenix'),
        'por': ('POR', 'Portland'), 'sac': ('SAC', 'Sacramento'), 'sa': ('SAS', 'San Antonio'),
        'tor': ('TOR', 'Toronto'), 'uta': ('UTA', 'Utah'), 'was': ('WAS', 'Washington'),
    },
    # Both LA franchises read "LA" in Polymarket's text; the nickname tells them apart.
    {'lal': 'LA', 'lac': 'LA'}, 'safeName', 'NBA', {},
)

NHL = League(
    'nhl', 'NHL', 'KXNHLGAME', 'hockey_team_full_game_winner', 'NHL',
    {
        'ana': ('ANA', 'Anaheim'), 'bos': ('BOS', 'Boston'), 'buf': ('BUF', 'Buffalo'),
        'car': ('CAR', 'Carolina'), 'cbj': ('CBJ', 'Columbus'), 'cgy': ('CGY', 'Calgary'),
        'chi': ('CHI', 'Chicago'), 'col': ('COL', 'Colorado'), 'dal': ('DAL', 'Dallas'),
        'det': ('DET', 'Detroit'), 'edm': ('EDM', 'Edmonton'), 'fla': ('FLA', 'Florida'),
        'la': ('LA', 'Los Angeles'), 'min': ('MIN', 'Minnesota'), 'mon': ('MTL', 'Montreal'),
        'nas': ('NSH', 'Nashville'), 'nj': ('NJ', 'New Jersey'), 'nyi': ('NYI', 'New York I'),
        'nyr': ('NYR', 'New York R'), 'ott': ('OTT', 'Ottawa'), 'phi': ('PHI', 'Philadelphia'),
        'pit': ('PIT', 'Pittsburgh'), 'sea': ('SEA', 'Seattle'), 'sj': ('SJ', 'San Jose'),
        'stl': ('STL', 'St. Louis'), 'tb': ('TB', 'Tampa Bay'), 'tor': ('TOR', 'Toronto'),
        'uta': ('UTA', 'Utah'), 'van': ('VAN', 'Vancouver'), 'veg': ('VGK', 'Vegas'),
        'was': ('WSH', 'Washington'), 'wpg': ('WPG', 'Winnipeg'),
    },
    {'la': 'LAK', 'mon': 'MTL', 'nas': 'NSH', 'nj': 'NJD', 'sj': 'SJS', 'tb': 'TBL',
     'veg': 'VGK', 'was': 'WSH'},
    'name', 'NHL', {'LAK': 'LA', 'TBL': 'TB', 'NJD': 'NJ', 'SJS': 'SJ'},
)

LEAGUES = {league.key: league for league in (NBA, NHL)}


def by_series(event_ticker: str) -> League | None:
    """League for a Kalshi event ticker like KXNHLGAME-26DEC14VANSJ."""
    prefix = str(event_ticker).split('-', 1)[0]
    return next((lg for lg in LEAGUES.values() if lg.kalshi_series == prefix), None)
