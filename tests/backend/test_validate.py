from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
  sys.path.insert(0, str(BACKEND_DIR))

from app.state import CommandError, default_room_state, validate_command  # noqa: E402


def test_add_songs_requires_song_id():
  state = default_room_state()
  with pytest.raises(CommandError) as err:
    validate_command(state, "ADD_SONGS", {"songs": [{"title": "x"}]})
  assert err.value.code == "INVALID_PAYLOAD"


def test_set_playmode_rejects_unknown_mode():
  state = default_room_state()
  with pytest.raises(CommandError) as err:
    validate_command(state, "SET_PLAYMODE", {"playMode": 9})
  assert err.value.code == "INVALID_PAYLOAD"


def test_play_index_accepts_valid_index():
  state = default_room_state()
  state["queue"] = [{"id": "a"}, {"id": "b"}]
  clean = validate_command(state, "PLAY_INDEX", {"index": "1"})
  assert clean["index"] == 1


def test_unknown_command():
  state = default_room_state()
  with pytest.raises(CommandError) as err:
    validate_command(state, "NOT_A_COMMAND", {})
  assert err.value.code == "UNKNOWN_COMMAND"
