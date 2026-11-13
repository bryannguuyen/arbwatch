import json
from decimal import Decimal
from pathlib import Path

from .models import Book, Level


def demo(now: float) -> list[Book]:
    """Fictional prices. Never presents a real exchange opportunity."""
    return [
        Book("DEMO_A", "demo_pool_a", "fictional_yes", "demo_game_full_ot_v1",
             "yes", now, (Level(Decimal("0.46"), 100),), Decimal("0.01"), True),
        Book("DEMO_B", "demo_pool_b", "fictional_no", "demo_game_full_ot_v1",
             "no", now, (Level(Decimal("0.50"), 100),), Decimal("0.005"), True),
    ]


def snapshot(path: Path) -> list[Book]:
    """Read a producer's complete atomic snapshot; never refresh its timestamps."""
    with path.open("rb") as stream:
        content = stream.read(2_000_001)
    if len(content) > 2_000_000:
        raise ValueError("Snapshot exceeds 2 MB")
    data = json.loads(content)
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1 or not isinstance(data.get("books"), list)):
        raise ValueError("Expected schema_version=1 and books array")
    if len(data["books"]) > 100:
        raise ValueError("MVP supports at most 100 books per snapshot")
    books = [Book.from_dict(raw) for raw in data["books"]]
    identities = [(b.venue, b.market_id, b.outcome) for b in books]
    if len(set(identities)) != len(identities):
        raise ValueError("Duplicate books in snapshot")
    return books
