from __future__ import annotations

import sys
import time
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
  sys.path.insert(0, str(BACKEND_DIR))

from app.main import ACCESS_TOKEN_EXPIRE_MINUTES, JWT_ALGORITHM, JWT_SECRET, app  # noqa: E402
from app.state import CommandError, default_room_state, validate_command  # noqa: E402


@pytest.fixture(scope="module")
def client():
  with TestClient(app) as test_client:
    status = test_client.get("/api/auth/status").json()
    if not status.get("initialized"):
      created = test_client.post(
        "/api/auth/init-admin",
        json={"username": "admin", "password": "admin-pass"},
      )
      assert created.status_code == 200, created.text
      assert set(created.json()) == {"user"}
    login = test_client.post(
      "/api/auth/login",
      json={"usernameOrEmail": "admin", "password": "admin-pass"},
    )
    assert login.status_code == 200, login.text
    yield test_client


def _auth_header(client: TestClient) -> dict:
  login = client.post(
    "/api/auth/login?json_tokens=true",
    json={"usernameOrEmail": "admin", "password": "admin-pass"},
  )
  token = login.json()["accessToken"]
  return {"Authorization": f"Bearer {token}"}


def _ensure_member(client: TestClient) -> dict:
  client.post(
    "/api/auth/register",
    json={"username": "member1", "password": "member-pass"},
  )
  login = client.post(
    "/api/auth/login?json_tokens=true",
    json={"usernameOrEmail": "member1", "password": "member-pass"},
  )
  assert login.status_code == 200, login.text
  return {"Authorization": f"Bearer {login.json()['accessToken']}"}


def _create_room(client: TestClient, room_id: str) -> None:
  headers = _auth_header(client)
  existing = client.get(f"/api/rooms/{room_id}")
  if existing.status_code == 200:
    return
  created = client.post("/api/rooms", json={"roomId": room_id}, headers=headers)
  assert created.status_code == 200, created.text


def _recv_until(ws, wanted: str, limit: int = 12):
  for _ in range(limit):
    msg = ws.receive_json()
    if msg.get("type") == wanted:
      return msg
  raise AssertionError(f"did not receive {wanted}")


def test_validate_seek_rejects_non_numeric_time():
  state = default_room_state()
  with pytest.raises(CommandError) as err:
    validate_command(state, "SEEK", {"time": "soon"})
  assert err.value.code == "INVALID_PAYLOAD"


def test_validate_play_index_out_of_range():
  state = default_room_state()
  with pytest.raises(CommandError) as err:
    validate_command(state, "PLAY_INDEX", {"index": 0})
  assert err.value.code == "INDEX_OUT_OF_RANGE"


def test_cookie_sessions_do_not_expose_tokens(client: TestClient):
  browser = TestClient(app)
  login = browser.post(
    "/api/auth/login",
    json={"usernameOrEmail": "admin", "password": "admin-pass"},
  )
  refreshed = browser.post("/api/auth/refresh", json={"refreshToken": "ignored"})
  for response in (login, refreshed):
    assert response.status_code == 200
    assert set(response.json()) == {"user"}
    assert set(response.cookies.keys()) == {"access_token", "refresh_token"}
    assert all("HttpOnly" in h for h in response.headers.get_list("set-cookie"))


def test_login_returns_json_tokens(client: TestClient):
  login = client.post(
    "/api/auth/login?json_tokens=true",
    json={"usernameOrEmail": "admin", "password": "admin-pass"},
  )
  assert not login.cookies
  body = login.json()
  assert body["accessToken"]
  assert body["refreshToken"]
  assert body["expiresIn"] == ACCESS_TOKEN_EXPIRE_MINUTES * 60
  me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['accessToken']}"})
  assert me.status_code == 200
  assert me.json()["user"]["username"] == "admin"


def test_refresh_accepts_json_body(client: TestClient):
  login = client.post(
    "/api/auth/login?json_tokens=true",
    json={"usernameOrEmail": "admin", "password": "admin-pass"},
  )
  refresh_token = login.json()["refreshToken"]
  bare = TestClient(app)
  refreshed = bare.post("/api/auth/refresh", json={"refreshToken": refresh_token})
  assert refreshed.status_code == 200, refreshed.text
  assert refreshed.json()["accessToken"]
  reuse_client = TestClient(app)
  reused = reuse_client.post("/api/auth/refresh", json={"refreshToken": refresh_token})
  assert reused.status_code == 401


def test_legacy_command_without_request_id_still_broadcasts_state(client: TestClient):
  _create_room(client, "legacy-room")
  guest_client = TestClient(app)
  with guest_client.websocket_connect("/ws/rooms/legacy-room?displayName=OldClient") as ws:
    snap = _recv_until(ws, "SNAPSHOT")
    assert snap["state"]["revision"] >= 0
    ws.send_json({
      "type": "COMMAND",
      "clientId": "old-client",
      "command": "ADD_SONGS",
      "payload": {
        "songs": [{"id": "s1", "title": "Song", "artist": "A"}],
        "autoplayIfEmpty": True,
      },
    })
    state_msg = _recv_until(ws, "STATE")
    assert state_msg["state"]["queue"][0]["id"] == "s1"


def test_request_id_ack_and_error(client: TestClient):
  _create_room(client, "ack-room")
  headers = _auth_header(client)
  with client.websocket_connect("/ws/rooms/ack-room", headers=headers) as ws:
    _recv_until(ws, "SNAPSHOT")
    ws.send_json({
      "type": "COMMAND",
      "clientId": "agent-1",
      "command": "ADD_SONGS",
      "requestId": "req-add",
      "payload": {
        "songs": [{"id": "n1", "title": "晴天", "artist": "周杰伦", "isNetease": True, "neteaseId": "n1"}],
        "playSongId": "n1",
      },
    })
    ack = None
    for _ in range(8):
      msg = ws.receive_json()
      if msg.get("type") == "ACK" and msg.get("requestId") == "req-add":
        ack = msg
        break
    assert ack is not None
    assert ack["ok"] is True

    ws.send_json({
      "type": "COMMAND",
      "clientId": "agent-1",
      "command": "SEEK",
      "requestId": "req-bad",
      "payload": {"time": "nope"},
    })
    err = None
    for _ in range(8):
      msg = ws.receive_json()
      if msg.get("type") == "ERROR" and msg.get("requestId") == "req-bad":
        err = msg
        break
    assert err is not None
    assert err["code"] == "INVALID_PAYLOAD"

    # Connection stays open after a payload error.
    ws.send_json({
      "type": "COMMAND",
      "clientId": "agent-1",
      "command": "PAUSE",
      "requestId": "req-pause",
      "payload": {},
    })
    pause_ack = None
    for _ in range(8):
      msg = ws.receive_json()
      if msg.get("type") == "ACK" and msg.get("requestId") == "req-pause":
        pause_ack = msg
        break
    assert pause_ack is not None


def test_invalid_payload_without_request_id_keeps_connection(client: TestClient):
  _create_room(client, "keep-open")
  guest_client = TestClient(app)
  with guest_client.websocket_connect("/ws/rooms/keep-open?displayName=Guest") as ws:
    _recv_until(ws, "SNAPSHOT")
    ws.send_json({
      "type": "COMMAND",
      "clientId": "guest-1",
      "command": "SEEK",
      "payload": {"time": "bad"},
    })
    err = _recv_until(ws, "ERROR")
    assert err["code"] == "INVALID_PAYLOAD"
    ws.send_json({
      "type": "COMMAND",
      "clientId": "guest-1",
      "command": "PLAY",
      "payload": {},
    })
    # PLAY on an empty queue still bumps revision and broadcasts STATE.
    state_msg = _recv_until(ws, "STATE")
    assert "revision" in state_msg["state"]


def test_expired_token_does_not_fall_back_to_guest(client: TestClient):
  _create_room(client, "auth-room")
  expired = jwt.encode(
    {"sub": "1", "exp": int(time.time()) - 10},
    JWT_SECRET,
    algorithm=JWT_ALGORITHM,
  )
  with client.websocket_connect(f"/ws/rooms/auth-room?token={expired}") as ws:
    err = ws.receive_json()
    assert err["type"] == "ERROR"
    assert err["code"] == "AUTH_EXPIRED"
    with pytest.raises(Exception):
      ws.receive_json()


def test_agent_token_query_param_and_revoke(client: TestClient):
  _create_room(client, "agent-room")
  headers = _auth_header(client)
  created = client.post("/api/auth/agent-tokens", json={"name": "kira"}, headers=headers)
  assert created.status_code == 200, created.text
  raw = created.json()["token"]
  token_id = created.json()["id"]
  assert raw.startswith("aura_agt_")

  with client.websocket_connect(f"/ws/rooms/agent-room?token={raw}") as ws:
    saw_admin = False
    saw_snapshot = False
    for _ in range(8):
      msg = ws.receive_json()
      if msg.get("type") == "SNAPSHOT":
        saw_snapshot = True
      if msg.get("type") == "VIEWERS":
        people = []
        if msg.get("creator"):
          people.append(msg["creator"])
        people.extend(msg.get("viewers") or [])
        for person in people:
          if person.get("displayName") == "admin":
            assert person.get("isGuest") is False
            saw_admin = True
      if saw_admin and saw_snapshot:
        break
    assert saw_snapshot
    assert saw_admin

    revoked = client.delete(f"/api/auth/agent-tokens/{token_id}", headers=headers)
    assert revoked.status_code == 200
    assert ws.receive_json()["code"] == "AUTH_REVOKED"
    assert ws.receive()["code"] == 4401
  with client.websocket_connect(f"/ws/rooms/agent-room?token={raw}") as ws:
    err = ws.receive_json()
    assert err["code"] == "AUTH_REVOKED"


def test_guest_permission_denied_includes_request_id(client: TestClient):
  _create_room(client, "perm-room")
  headers = _auth_header(client)
  with client.websocket_connect("/ws/rooms/perm-room", headers=headers) as host:
    _recv_until(host, "SNAPSHOT")
    host.send_json({
      "type": "COMMAND",
      "clientId": "host-1",
      "command": "SET_PERMISSIONS",
      "requestId": "perm-set",
      "payload": {
        "permissions": {
          "guest": {"control": False, "edit": False},
          "member": {"control": True, "edit": True},
        }
      },
    })
    ack = None
    for _ in range(8):
      msg = host.receive_json()
      if msg.get("type") == "ACK" and msg.get("requestId") == "perm-set":
        ack = msg
        break
    assert ack is not None

  guest_client = TestClient(app)
  with guest_client.websocket_connect("/ws/rooms/perm-room?displayName=GuestBot") as guest:
    _recv_until(guest, "SNAPSHOT")
    guest.send_json({
      "type": "COMMAND",
      "clientId": "guest-bot",
      "command": "PLAY",
      "requestId": "guest-play",
      "payload": {},
    })
    err = None
    for _ in range(8):
      msg = guest.receive_json()
      if msg.get("type") == "ERROR":
        err = msg
        break
    assert err is not None
    assert err["code"] == "PERMISSION_DENIED"
    assert err["requestId"] == "guest-play"


def test_member_account_is_not_guest(client: TestClient):
  _create_room(client, "member-room")
  member = _ensure_member(client)
  with client.websocket_connect("/ws/rooms/member-room", headers=member) as ws:
    found = False
    saw_snapshot = False
    for _ in range(8):
      msg = ws.receive_json()
      if msg.get("type") == "SNAPSHOT":
        saw_snapshot = True
      if msg.get("type") != "VIEWERS":
        if saw_snapshot and found:
          break
        continue
      people = []
      if msg.get("creator"):
        people.append(msg["creator"])
      people.extend(msg.get("viewers") or [])
      for person in people:
        if person.get("displayName") == "member1":
          assert person.get("isGuest") is False
          found = True
      if saw_snapshot and found:
        break
    assert saw_snapshot
    assert found


def test_room_write_failure_can_be_retried(client: TestClient, monkeypatch, caplog):
  from app.main import store

  def fail_write(*args):
    raise OSError("simulated disk failure")

  _create_room(client, "write-room")
  with client.websocket_connect("/ws/rooms/write-room", headers=_auth_header(client)) as ws:
    revision = _recv_until(ws, "SNAPSHOT")["state"]["revision"]
    command = {
      "type": "COMMAND", "clientId": "test", "requestId": "save",
      "command": "ADD_SONGS", "payload": {"songs": [{"id": "s1", "title": "Song"}]},
    }
    with monkeypatch.context() as patch:
      patch.setattr(store, "upsert_room", fail_write)
      ws.send_json(command)
      error = ws.receive_json()
      assert error["code"] == "PERSISTENCE_ERROR"
      assert error["requestId"] == "save"
      assert "simulated disk failure" in caplog.text
    ws.send_json(command)
    assert ws.receive_json()["state"]["revision"] == revision + 1
    assert ws.receive_json()["type"] == "ACK"


def test_external_revocation_blocks_next_command(client: TestClient):
  from app.main import store

  _create_room(client, "external-revoke")
  headers = _auth_header(client)
  user_id = client.get("/api/auth/me", headers=headers).json()["user"]["id"]
  agent = client.post("/api/auth/agent-tokens", json={"name": "external"}, headers=headers).json()
  bearer = {"Authorization": f"Bearer {agent['token']}"}
  with client.websocket_connect("/ws/rooms/external-revoke", headers=bearer) as ws:
    _recv_until(ws, "SNAPSHOT")
    assert store.revoke_agent_token(user_id, agent["id"], int(time.time()))
    ws.send_json({"type": "COMMAND", "clientId": "test", "requestId": "x", "command": "PAUSE"})
    error = ws.receive_json()
    assert error["code"] == "AUTH_REVOKED"
    assert error["requestId"] == "x"
    assert ws.receive()["code"] == 4401
