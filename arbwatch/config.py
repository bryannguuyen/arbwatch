from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import math
import tomllib

from .engine import Limits
from .models import money
from .live import LiveSettings
from .oddsapi import OddsSettings, load_settings as load_odds
from .paper import PaperSettings, load_settings as load_paper
from .shadow import ShadowSettings, load_settings as load_shadow
from .pilot import PilotSettings, load_settings as load_pilot


@dataclass(frozen=True)
class Config:
    path: Path
    role: str
    source: str
    snapshot_path: Path
    data_dir: Path
    poll_seconds: float
    limits: Limits
    ntfy_url: str
    ntfy_token_env: str
    cooldown_seconds: float
    improvement: Decimal
    ntfy_auth_mode: str = "token"
    live: LiveSettings = LiveSettings()
    oddsapi: OddsSettings = OddsSettings()
    paper: PaperSettings = PaperSettings()
    quiet_hours: str = ""  # "23:00-08:00": hold phone alerts (board still shows them).
    shadow: ShadowSettings = ShadowSettings()  # Recheck arbs a few seconds later (read only).
    pilot: PilotSettings = PilotSettings()  # Auto-arb practice on play money.


def load(path: str | Path) -> Config:
    path = Path(path).expanduser().resolve()
    with path.open("rb") as f:
        raw = tomllib.load(f)
    if raw.get("mode", "paper") != "paper":
        raise ValueError("Live execution is not implemented. mode must be paper.")
    role = raw.get("role", "observer")
    source = raw.get("source", "demo")
    if role not in ("primary", "observer") or source not in ("demo", "snapshot", "live", "oddsapi", "all"):
        raise ValueError("Invalid role or source")
    r = raw.get("risk", {})
    n = raw.get("notifications", {})
    live = raw.get("live", {})
    if any(not isinstance(t, dict) for t in (r, n, live)):
        raise ValueError("risk, notifications and live must be TOML tables")
    for name in ("snapshot_path", "data_dir"):
        if name in raw and (not isinstance(raw[name], str) or not raw[name].strip()):
            raise ValueError(f"{name} must be a nonempty path string")

    def timing(value):
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError("Timing values must be finite nonnegative numbers")
        return float(value)

    limit = Limits(
        max_contracts=r.get("max_contracts", 100),
        max_cost=money(r.get("max_cost", "100")),
        min_profit=money(r.get("min_profit", "1")),
        min_roi=money(r.get("min_roi", "0.01")),
        max_age_seconds=timing(r.get("max_age_seconds", 5)),
        max_skew_seconds=timing(r.get("max_skew_seconds", 2)),
    )
    if type(limit.max_contracts) is not int or not 1 <= limit.max_contracts <= 10000:
        raise ValueError("max_contracts must be an integer from 1 to 10000")
    if limit.max_cost <= 0 or limit.min_profit < 0 or limit.min_roi < 0:
        raise ValueError("Invalid risk limits")
    poll = timing(raw.get("poll_seconds", 2))
    cooldown = timing(n.get("cooldown_seconds", 60))
    improvement = money(n.get("min_profit_improvement", "1"))
    if poll < 0.1 or limit.max_age_seconds <= 0 or improvement <= 0:
        raise ValueError("Invalid polling, freshness or improvement setting")
    settings = LiveSettings(timing(live.get('discovery_seconds', 60)),
                            timing(live.get('horizon_hours', 48)), live.get('max_games', 20),
                            live.get('alert_policy', 'strict'), live.get('fee_profile', 'unknown'),
                            timing(live.get('min_seconds_to_start', 60)),
                            live.get('novig', False), live.get('novig_alerts', False),
                            tuple(live.get('leagues', ['nba', 'nhl', 'nfl'])) if isinstance(live.get('leagues', []), list) else (),
                            live.get('in_play', False), live.get('kalshi_stream', False),
                            live.get('polymarket_stream', False), live.get('novig_stream', False))
    from .leagues import LEAGUES
    if not settings.leagues or len(set(settings.leagues)) != len(settings.leagues) \
            or any(k not in LEAGUES for k in settings.leagues):
        raise ValueError('live.leagues must list some of: ' + ', '.join(LEAGUES))
    if any(type(v) is not bool for v in (settings.novig, settings.novig_alerts, settings.in_play,
                                         settings.kalshi_stream, settings.polymarket_stream,
                                         settings.novig_stream)):
        raise ValueError('live.novig, live.novig_alerts, live.in_play, live.kalshi_stream, '
                         'live.polymarket_stream and live.novig_stream must be true or false')
    if settings.novig_stream and not settings.novig:
        raise ValueError('live.novig_stream requires live.novig = true')
    if settings.novig_alerts and not settings.novig:
        raise ValueError('live.novig_alerts requires live.novig = true')
    if (not 30 <= settings.discovery_seconds <= 300 or not 1 <= settings.horizon_hours <= 168
            or type(settings.max_games) is not int or not 1 <= settings.max_games <= 25
            or (source in ('live', 'oddsapi', 'all') and poll < 5)):
        raise ValueError('Live tracking requires poll_seconds >= 5, discovery_seconds 30..300, '
                         'horizon_hours 1..168 and max_games 1..25')
    if (settings.alert_policy not in ('strict', 'conditional')
            or settings.fee_profile not in ('unknown', 'standard_direct')
            or not 60 <= settings.min_seconds_to_start <= 3600):
        raise ValueError('Invalid live alert policy, fee profile or pregame cutoff')
    url = n.get("ntfy_url", "")
    token_env = n.get("token_env", "ARBWATCH_NTFY_TOKEN")
    auth_mode = n.get("auth_mode", "token")
    if auth_mode not in ("token", "anonymous"):
        raise ValueError("notifications.auth_mode must be token or anonymous")
    if not isinstance(url, str) or not isinstance(token_env, str) or not token_env.strip():
        raise ValueError("Notification URL and token environment name must be strings")
    if url:
        from urllib.parse import urlsplit
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or not parsed.path.strip("/")
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("ntfy_url must be an HTTPS topic URL without credentials or query")
    quiet = n.get("quiet_hours", "")
    from .linewatch import parse_quiet
    parse_quiet(quiet)
    odds = load_odds(raw.get('oddsapi', {}), required=source in ('oddsapi', 'all'))
    return Config(path, role, source,
                  (path.parent / raw.get("snapshot_path", "data/books.json")).resolve(),
                  (path.parent / raw.get("data_dir", "data")).resolve(), poll, limit,
                  url, token_env,
                  cooldown, improvement, auth_mode, settings, odds, load_paper(raw.get('paper', {})), quiet,
                  load_shadow(raw), load_pilot(raw))
