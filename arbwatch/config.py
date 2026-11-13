from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import math
import tomllib

from .engine import Limits
from .models import money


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


def load(path: str | Path) -> Config:
    path = Path(path).expanduser().resolve()
    with path.open("rb") as f:
        raw = tomllib.load(f)
    if raw.get("mode", "paper") != "paper":
        raise ValueError("Live execution is not implemented. mode must be paper.")
    role = raw.get("role", "observer")
    source = raw.get("source", "demo")
    if role not in ("primary", "observer") or source not in ("demo", "snapshot"):
        raise ValueError("Invalid role or source")
    r = raw.get("risk", {})
    limit = Limits(
        max_contracts=r.get("max_contracts", 100),
        max_cost=money(r.get("max_cost", "100")),
        min_profit=money(r.get("min_profit", "1")),
        min_roi=money(r.get("min_roi", "0.01")),
        max_age_seconds=float(r.get("max_age_seconds", 5)),
        max_skew_seconds=float(r.get("max_skew_seconds", 2)),
    )
    if type(limit.max_contracts) is not int or not 1 <= limit.max_contracts <= 10000:
        raise ValueError("max_contracts must be an integer from 1 to 10000")
    if limit.max_cost <= 0 or limit.min_profit < 0 or limit.min_roi < 0:
        raise ValueError("Invalid risk limits")
    poll = float(raw.get("poll_seconds", 2))
    n = raw.get("notifications", {})
    cooldown = float(n.get("cooldown_seconds", 60))
    improvement = money(n.get("min_profit_improvement", "1"))
    for value in (poll, limit.max_age_seconds, limit.max_skew_seconds, cooldown):
        if not math.isfinite(value) or value < 0:
            raise ValueError("Timing values must be finite and nonnegative")
    if poll < 0.1 or limit.max_age_seconds <= 0 or improvement <= 0:
        raise ValueError("Invalid polling, freshness or improvement setting")
    url = n.get("ntfy_url", "")
    if url:
        from urllib.parse import urlsplit
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.netloc or not parsed.path.strip("/")
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("ntfy_url must be an HTTPS topic URL without credentials or query")
    return Config(path, role, source,
                  (path.parent / raw.get("snapshot_path", "data/books.json")).resolve(),
                  (path.parent / raw.get("data_dir", "data")).resolve(), poll, limit,
                  url, n.get("token_env", "ARBWATCH_NTFY_TOKEN"),
                  cooldown, improvement)
