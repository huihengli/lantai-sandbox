"""一键授权（授权码 + PKCE）：正常流程、通道与 scope、一次性、绑定校验、会话复核、限频与信息不外泄。"""
import base64
import hashlib
import json
import threading
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import clock, config
from app.db import SessionLocal
from app.errors import LantaiError
from app.models import AuditLog, AuthCode, AuthToken, Base, User
from app.schemas import ConnectTokenIn
from app.services import agent_connect, audit

SECRET = "test-only-client-secret-" + "x" * 20
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
STATE = "state-" + "s" * 20


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setattr(config, "CONNECT_CLIENT_SECRET_SHA256", hashlib.sha256(SECRET.encode()).hexdigest())


def req(**kw):
    return {"client_id": "aurix", "redirect_uri": config.CONNECT_REDIRECT_URI, "state": STATE,
            "code_challenge": CHALLENGE, "code_challenge_method": "S256", **kw}


def approve(client, who, **kw):
    return client.post("/ui/agent-connect/approve", json=req(**kw), headers=who.session).json()


def code_of(resp):
    return parse_qs(urlsplit(resp["data"]["redirect_to"]).query)["code"][0]


def redeem(client, code, **kw):
    return client.post("/api/exec/token", json={
        "client_id": "aurix", "client_secret": SECRET, "redirect_uri": config.CONNECT_REDIRECT_URI,
        "code": code, "code_verifier": VERIFIER, **kw})


def test_full_flow_issues_bound_pair(client, lin):
    p = client.post("/ui/agent-connect/preview", json=req(), headers=lin.session).json()["data"]
    assert set(p) == {"client_name", "deny_url"}
    assert parse_qs(urlsplit(p["deny_url"]).query) == {"error": ["access_denied"], "state": [STATE]}

    a = approve(client, lin, ttl_seconds=600)
    assert set(a["data"]) == {"redirect_to"}  # 浏览器拿不到任何令牌
    url = urlsplit(a["data"]["redirect_to"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == config.CONNECT_REDIRECT_URI
    assert parse_qs(url.query)["state"] == [STATE]

    r = redeem(client, code_of(a))
    assert r.headers["cache-control"] == "no-store"
    g = r.json()["data"]
    assert g["scopes"] == ["prepare", "protect", "read"] and g["executor_scopes"] == ["confirm", "otp"]
    agent, exe = ({"Authorization": "Bearer " + g[k]} for k in ("agent_token", "executor_token"))
    me, ex = client.get("/api/v1/me", headers=agent).json()["data"], client.get("/api/exec/me", headers=exe).json()["data"]
    assert me["grant_id"] == ex["grant_id"] == g["grant_id"] and me["token_expires_at"] == ex["expires_at"]
    # 通道隔离不变
    assert client.get("/api/v1/me", headers=exe).json()["error"]["code"] == "CHANNEL_NOT_ALLOWED"
    assert client.get("/api/exec/me", headers=agent).json()["error"]["code"] == "CHANNEL_NOT_ALLOWED"
    # 与手工签发的授权一样可列出、可撤销
    client.delete(f"/ui/agent-grants/{g['grant_id']}", headers=lin.session)
    assert client.get("/api/exec/me", headers=exe).json()["error"]["code"] == "AUTH_REVOKED"


def test_ttl_is_capped_by_server(client, lin):
    def seconds(**kw):
        g = redeem(client, code_of(approve(client, lin, **kw))).json()["data"]
        with SessionLocal() as db:
            row = db.get(AuthToken, g["grant_id"])
            return (row.expires_at - row.created_at).total_seconds()

    assert seconds() == config.AGENT_TOKEN_TTL_SECONDS
    assert seconds(ttl_seconds=10**6) == config.AGENT_TOKEN_MAX_TTL_SECONDS
    assert seconds(ttl_seconds=10**7, long_lived=True) == config.AGENT_TOKEN_LONG_TTL_SECONDS


@pytest.mark.parametrize("path", ["preview", "approve"])
def test_only_user_session_can_approve(client, lin, path):
    for headers in (lin.agent, lin.executor):
        assert client.post(f"/ui/agent-connect/{path}", json=req(), headers=headers).json()["error"]["code"] \
            == "CHANNEL_NOT_ALLOWED"
    assert client.post(f"/ui/agent-connect/{path}", json=req()).json()["error"]["code"] == "AUTH_INVALID"


@pytest.mark.parametrize("path", ["preview", "approve"])
@pytest.mark.parametrize("bad", [
    {"client_id": "evil"}, {"redirect_uri": "http://evil.example/cb"},
    {"redirect_uri": "http://127.0.0.1:8200/ui/authorize/callback/../x"},
    {"code_challenge_method": "plain"}, {"code_challenge": "short"}, {"state": "short"}, {"scopes": ["confirm"]},
])
def test_bad_request_never_redirects(client, lin, path, bad):
    r = client.post(f"/ui/agent-connect/{path}", json=req(**bad), headers=lin.session, follow_redirects=False)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "evil.example" not in r.text and "location" not in r.headers


def test_code_is_single_use_and_replay_revokes(client, lin):
    code = code_of(approve(client, lin))
    g = redeem(client, code).json()["data"]
    again = redeem(client, code)
    assert again.status_code == 401 and again.json()["error"]["code"] == "AUTH_INVALID"
    for token, path in ((g["agent_token"], "/api/v1/me"), (g["executor_token"], "/api/exec/me")):
        assert client.get(path, headers={"Authorization": "Bearer " + token}).json()["error"]["code"] == "AUTH_REVOKED"
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "agent_connect_replay")) is not None


def test_replay_without_client_secret_cannot_revoke(client, lin):
    """只截获了授权码、没有客户端密钥的人，不能借重放撤销用户的授权。"""
    code = code_of(approve(client, lin))
    g = redeem(client, code).json()["data"]
    redeem(client, code, client_secret="wrong")
    assert client.get("/api/v1/me", headers={"Authorization": "Bearer " + g["agent_token"]}).json()["ok"]


@pytest.mark.parametrize("bad", [
    {"client_secret": "wrong"}, {"code_verifier": "w" * 64}, {"client_id": "other"},
    {"redirect_uri": "http://127.0.0.1:9999/ui/authorize/callback"}, {"code": "lt_c_not_exist"},
])
def test_redeem_failures_are_uniform_and_do_not_consume(client, lin, bad):
    code = code_of(approve(client, lin))
    r = redeem(client, **{"code": code, **bad})
    assert r.status_code == 401
    assert r.json()["error"] == {"code": "AUTH_INVALID", "message": "授权码无效或已过期", "details": {}}
    assert redeem(client, code).json()["ok"]  # 失败的尝试不占用授权码


def test_code_expires(client, lin):
    code = code_of(approve(client, lin))
    clock.advance(config.CONNECT_CODE_TTL_SECONDS + 1)
    assert redeem(client, code).json()["error"]["code"] == "AUTH_INVALID"


def test_redeem_rechecks_session_and_user(client, lin):
    code = code_of(approve(client, lin))
    client.post("/ui/logout", headers=lin.session)
    assert redeem(client, code).json()["error"]["code"] == "AUTH_INVALID"


def test_redeem_rejects_frozen_user(client, lin):
    code = code_of(approve(client, lin))
    with SessionLocal() as db:
        uid = db.scalar(select(AuthCode.user_id))
        db.get(User, uid).status = "frozen"
        db.commit()
    assert redeem(client, code).json()["error"]["code"] == "AUTH_INVALID"
    with SessionLocal() as db:
        assert db.scalar(select(AuthCode.grant_id)) is None


def test_concurrent_redeem_issues_one_grant(tmp_path):
    """并发兑换同一授权码：条件更新保证最多换出一次授权（文件库 + 独立连接，真实并发）。"""
    eng = create_engine(f"sqlite:///{tmp_path / 'c.db'}", connect_args={"timeout": 20})
    Base.metadata.create_all(eng)
    make = sessionmaker(eng, expire_on_commit=False)
    now = clock.now()
    later = now + timedelta(seconds=600)
    with make() as db:
        db.add(User(id="u1", name="测试", phone="13800000009", phone_masked="138****0009", password_hash="x",
                    status="active", created_at=now))
        db.flush()
        db.add(AuthToken(id="ses_1", token_hash="h", kind="user_session", user_id="u1", scopes="grant",
                         expires_at=later, created_at=now))
        db.add(AuthCode(id="cod_1", code_hash=hashlib.sha256(b"lt_c_x").hexdigest(), client_id="aurix", user_id="u1",
                        session_id="ses_1", redirect_uri=config.CONNECT_REDIRECT_URI, code_challenge=CHALLENGE,
                        ttl_seconds=600, expires_at=later, created_at=now))
        db.commit()
    body = ConnectTokenIn(client_id="aurix", client_secret=SECRET, redirect_uri=config.CONNECT_REDIRECT_URI,
                          code="lt_c_x", code_verifier=VERIFIER)
    gate, results = threading.Barrier(6), []

    def work():
        with make() as db:
            ctx = audit.Ctx(db, "req_t", None, "unknown", "exec")
            gate.wait()
            try:
                audit.guarded(ctx, "agent_connect_token", lambda: agent_connect.redeem(ctx, body))
                results.append("ok")
            except LantaiError as e:
                results.append(e.code)

    threads = [threading.Thread(target=work) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["AUTH_INVALID"] * 5 + ["ok"]
    with make() as db:
        tokens = list(db.scalars(select(AuthToken).where(AuthToken.kind != "user_session")))
        assert len(tokens) == 2 and all(t.revoked_at is not None for t in tokens)  # 重复提交视同泄露，授权被撤销
    eng.dispose()


def test_redeem_failures_are_rate_limited(client, lin):
    for _ in range(config.CONNECT_FAIL_LIMIT_IP):
        assert redeem(client, "lt_c_nope").status_code == 401
    assert redeem(client, "lt_c_nope").json()["error"]["code"] == "RATE_LIMITED"


def test_approve_is_rate_limited(client, lin):
    for _ in range(config.CONNECT_APPROVE_LIMIT):
        assert approve(client, lin)["ok"]
    assert approve(client, lin)["error"]["code"] == "RATE_LIMITED"


def test_disabled_without_secret(client, lin, monkeypatch):
    monkeypatch.setattr(config, "CONNECT_CLIENT_SECRET_SHA256", "")
    assert approve(client, lin)["error"]["code"] == "NOT_FOUND"
    assert redeem(client, "lt_c_x", client_secret="").json()["error"]["code"] == "NOT_FOUND"


def test_no_plaintext_in_db_or_audit(client, lin):
    code = code_of(approve(client, lin))
    g = redeem(client, code).json()["data"]
    redeem(client, code, code_verifier="w" * 64)
    with SessionLocal() as db:
        dump = json.dumps([[r.action, r.detail_json, r.user_id] for r in db.scalars(select(AuditLog))])
        codes = [c.code_hash for c in db.scalars(select(AuthCode))]
    for secret in (code, g["agent_token"], g["executor_token"], SECRET, VERIFIER):
        assert secret not in dump and secret not in codes
    mine = client.get("/ui/audit", headers=lin.session).json()["data"]
    assert {"agent_connect_approve", "agent_connect_token"} <= {x["action"] for x in mine}


@pytest.mark.parametrize("uri,good", [
    ("http://127.0.0.1:8200/ui/authorize/callback", True), ("https://aurix.example/cb", True),
    ("http://aurix.example/cb", False), ("javascript:alert(1)", False), ("https://a.example/cb?x=1", False),
    ("https://a.example/cb#f", False), ("https://u@a.example/cb", False),
])
def test_config_check_redirect_uri(monkeypatch, uri, good):
    monkeypatch.setattr(config, "CONNECT_REDIRECT_URI", uri)
    assert (agent_connect.config_problem() is None) is good


def test_config_check_secret_hash(monkeypatch):
    monkeypatch.setattr(config, "CONNECT_CLIENT_SECRET_SHA256", "plain-secret")
    assert agent_connect.config_problem()
    monkeypatch.setattr(config, "CONNECT_CLIENT_SECRET_SHA256", "")
    assert agent_connect.config_problem() is None
