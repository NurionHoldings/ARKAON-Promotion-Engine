from pathlib import Path

import pytest

from promotion_engine.lab_guard import assert_lab


def test_lab_bridge_refuses_live_ports_and_state(tmp_path):
    live = tmp_path / "state"
    live.mkdir()
    other = tmp_path / "lab"
    other.mkdir()
    for port in (4183, 4184, 4186, 4187):
        with pytest.raises(ValueError, match="live port"):
            assert_lab(port, other, live)
    with pytest.raises(ValueError, match="live promo state"):
        assert_lab(4188, live, live)
    assert_lab(4188, other, live)
