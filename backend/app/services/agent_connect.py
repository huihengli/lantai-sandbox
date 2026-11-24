"""一键授权（授权码 + PKCE）：用户在澜台授权页同意后，执行器在后台用一次性授权码换取令牌对。

令牌明文只经执行器与澜台的后台请求传递，不经过浏览器、剪贴板与聊天。授权码单独泄露无用：
兑换还需要 code_verifier（只在执行器内存里）与客户端密钥。没有刷新令牌，也不会自动同意。"""
import base64
import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

from sqlalchemy import select, update

from app import clock, config
from app.errors import LantaiError
from app.models import AuthCode, AuthToken, User
from app.money import new_id
from app.schemas import ConnectApproveIn, ConnectRequestIn, ConnectTokenIn
from app.security import auth, ratelimit
from app.services import audit

SCOPES = sorted(auth.AGENT_ALLOWED_SCOPES)  # 固定值，不接受调用方指定


def config_problem() -> str | None:
    """启动自检：未配置客户端密钥 = 功能关闭；配置了就必须合法，避免带着错误配置静默运行。"""
    if not config.CONNECT_CLIENT_SECRET_SHA256:
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", config.CONNECT_CLIENT_SECRET_SHA256):
        return "CONNECT_CLIENT_SECRET_SHA256 应为客户端密钥的 SHA-256（64 位十六进制）"
    u = urlsplit(config.CONNECT_REDIRECT_URI)
    loopback = u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1")
    if not u.hostname or not (u.scheme == "https" or loopback) or u.query or u.fragment or u.username:
        return "CONNECT_REDIRECT_URI 应为 https 或本机回环 http 地址，且不含查询串、片段与用户信息"
    return None


def _require_enabled() -> None:
    if not config.CONNECT_CLIENT_SECRET_SHA256:
        raise LantaiError("NOT_FOUND", "未启用一键授权")


def check_request(body: ConnectRequestIn) -> None:
    """应用与回调地址必须与登记值完全一致；不符时绝不跳转（防开放重定向）。"""
    _require_enabled()
    if body.client_id != config.CONNECT_CLIENT_ID or body.redirect_uri != config.CONNECT_REDIRECT_URI:
        raise LantaiError("VALIDATION_ERROR", "授权请求无效：应用未登记或回调地址不符")


def _redirect(body: ConnectRequestIn, **params: str) -> str:
    return f"{config.CONNECT_REDIRECT_URI}?{urlencode({**params, 'state': body.state})}"


def preview(body: ConnectRequestIn) -> dict:
    check_request(body)
    return {"client_name": config.CONNECT_CLIENT_NAME, "deny_url": _redirect(body, error="access_denied")}


def approve(ctx: audit.Ctx, user: User, session: AuthToken, body: ConnectApproveIn) -> dict:
    check_request(body)
    ratelimit.check(f"connect:{user.id}", config.CONNECT_APPROVE_LIMIT, config.CONNECT_APPROVE_WINDOW)
    code = "lt_c_" + secrets.token_urlsafe(32)
    now = clock.now()
    row = AuthCode(id=new_id("cod"), code_hash=auth.hash_token(code), client_id=body.client_id, user_id=user.id,
                   session_id=session.id, redirect_uri=body.redirect_uri, code_challenge=body.code_challenge,
                   ttl_seconds=auth.grant_ttl(body.ttl_seconds, body.long_lived), created_at=now,
                   expires_at=now + timedelta(seconds=config.CONNECT_CODE_TTL_SECONDS))
    ctx.db.add(row)
    audit.log(ctx, "agent_connect_approve", detail={"code_id": row.id, "client_id": body.client_id,
                                                    "long_lived": body.long_lived})
    return {"redirect_to": _redirect(body, code=code)}


def redeem(ctx: audit.Ctx, body: ConnectTokenIn) -> dict:
    """兑换授权码。除限频外，任何失败原因对外都是同一个错误，不形成探测 oracle。"""
    _require_enabled()
    fail_key = f"connectip:{ctx.ip or 'unknown'}"
    if ratelimit.is_blocked(fail_key, config.CONNECT_FAIL_LIMIT_IP, config.CONNECT_FAIL_WINDOW):
        raise LantaiError("RATE_LIMITED", "尝试次数过多，请稍后再试")
    try:
        return _redeem(ctx, body)
    except LantaiError:
        ratelimit.record(fail_key)
        raise


def _redeem(ctx: audit.Ctx, body: ConnectTokenIn) -> dict:
    db, invalid = ctx.db, LantaiError("AUTH_INVALID", "授权码无效或已过期")
    secret_ok = hmac.compare_digest(auth.hash_token(body.client_secret), config.CONNECT_CLIENT_SECRET_SHA256)
    if not secret_ok or body.client_id != config.CONNECT_CLIENT_ID or body.redirect_uri != config.CONNECT_REDIRECT_URI:
        raise invalid
    now, code_hash = clock.now(), auth.hash_token(body.code)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(body.code_verifier.encode()).digest()).rstrip(b"=").decode()
    # 条件更新同时完成校验与占用：并发兑换只有一个能成功
    used = db.execute(update(AuthCode).where(
        AuthCode.code_hash == code_hash, AuthCode.client_id == body.client_id,
        AuthCode.redirect_uri == body.redirect_uri, AuthCode.code_challenge == challenge,
        AuthCode.used_at.is_(None), AuthCode.expires_at > now,
    ).values(used_at=now).execution_options(synchronize_session=False)).rowcount
    row = db.scalar(select(AuthCode).where(AuthCode.code_hash == code_hash, AuthCode.client_id == body.client_id))
    if row is not None:
        ctx.user_id = row.user_id
    if used != 1:
        if row is not None and row.grant_id:
            # 已用过的授权码再次出现：可能已泄露，撤销它换出的授权（先落库再报错）
            auth.revoke_grant(db, row.user_id, row.grant_id)
            audit.log(ctx, "agent_connect_replay", "rejected", error_code="AUTH_INVALID",
                      detail={"code_id": row.id, "grant_id": row.grant_id})
            db.commit()
        raise invalid
    # 同意之后用户可能已退出登录或被冻结：兑换时重新校验
    session, user = db.get(AuthToken, row.session_id), db.get(User, row.user_id)
    if (session is None or session.revoked_at is not None or session.expires_at <= now
            or user is None or user.status != "active"):
        raise invalid
    out = auth.issue_grant(db, row.user_id, SCOPES, row.ttl_seconds, session.id)
    row.grant_id = out["grant_id"]
    ctx.actor, ctx.grant_id = "executor", out["grant_id"]
    audit.log(ctx, "agent_connect_token", detail={"code_id": row.id, "client_id": row.client_id})
    return out
