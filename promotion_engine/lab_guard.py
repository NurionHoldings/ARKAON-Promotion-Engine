"""Keep a lab promotion process off the live bridges and their state."""
from __future__ import annotations

from pathlib import Path

LIVE_PORTS = {4183, 4184, 4186, 4187}


def assert_lab(port: int, state: Path, live_state: Path) -> None:
    if port in LIVE_PORTS:
        raise ValueError("lab promo bridge cannot use a live port")
    if Path(state).resolve() == Path(live_state).resolve():
        raise ValueError("lab promo bridge cannot use the live promo state")
