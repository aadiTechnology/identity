"""Sign-in for Aadi's own mobile app, without a browser.

The app shows its own email and password screen and posts them here. Passwords are checked by the same code as the sign-in page (lockout and
rate limits included). A good password buys a one-time authorisation code; the app then redeems it at /token with its PKCE secret, exactly as a
browser product would, and from then on keeps only short-lived access tokens and a rotating refresh token.

Only a *public* client that lists NATIVE_REDIRECT as a return address may use this: an ordinary product's client cannot, so a product cannot
start collecting passwords by accident. Sign-out revokes the refresh tokens and the session at once.
"""
from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m, ratelimit, service
from ..config import get_settings
from ..db import get_db
from ..security import hash_token, new_token
from .ui import authenticate

router = APIRouter()
NATIVE_REDIRECT = "aadi-app://native"


class MobileLogin(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)
    client_id: str = Field(max_length=80)
    code_challenge: str = Field(min_length=43, max_length=128)
    tenant_id: str = ""


class MobileLogout(BaseModel):
    refresh_token: str = Field(max_length=200)
    client_id: str = Field(max_length=80)


def _no_store(body: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def native_client(db: Session, client_id: str) -> m.OAuthClient | None:
    c = db.get(m.OAuthClient, client_id)
    return c if c and c.active and not c.secret_hash and NATIVE_REDIRECT in (c.redirect_uris or []) else None


@router.post("/api/v1/mobile/login")
def mobile_login(b: MobileLogin, request: Request, db: Session = Depends(get_db)):
    cfg = get_settings()
    ip = request.client.host if request.client else "?"
    email = b.email.strip().lower()
    # Per address and per account: a guesser cannot spread attempts over accounts from one address, nor over addresses against one account.
    if ratelimit.hit(f"login:{ip}", cfg.login_rate_per_minute) or ratelimit.hit(f"mobile-login:{email}", 10):
        return _no_store({"error": "slow_down", "message": "Too many attempts. Wait a minute and try again."}, 429)
    c = native_client(db, b.client_id)
    if not c:
        return _no_store({"error": "invalid_client", "message": "This app is not set up for sign-in."}, 400)
    u = authenticate(db, email, b.password)
    if not u:
        return _no_store({"error": "invalid_credentials", "message": "Email or password is incorrect."}, 401)
    pairs = [p for p in service.eligible_pairs(db, u) if p.product_key == c.product_key]
    if not pairs:
        service.audit(db, "auth.mobile_no_access", u.id)
        db.commit()
        return _no_store({"error": "no_access", "message": "Your companies have no active subscription to this product for you."}, 403)
    if b.tenant_id:
        pairs = [p for p in pairs if p.tenant_id == b.tenant_id]
        if not pairs:
            return _no_store({"error": "no_access", "message": "You do not have access to that company."}, 403)
    if len(pairs) > 1:  # same product in several companies: the app asks which one, then calls again
        return _no_store({"choose": [{"tenant_id": p.tenant_id, "name": p.tenant_name} for p in pairs]})
    _, sess = service.create_session(db, u)
    code, h = new_token()
    db.add(m.AuthCode(code_hash=h, client_id=c.client_id, user_id=u.id, tenant_id=pairs[0].tenant_id, session_id=sess.id, redirect_uri=NATIVE_REDIRECT,
                      code_challenge=b.code_challenge, nonce="", expires_at=m.now() + timedelta(seconds=cfg.auth_code_seconds)))
    service.audit(db, "auth.login", u.id, pairs[0].tenant_id, via="mobile")
    db.commit()
    return _no_store({"code": code, "redirect_uri": NATIVE_REDIRECT})


@router.post("/api/v1/mobile/logout", status_code=204)
def mobile_logout(b: MobileLogout, request: Request, db: Session = Depends(get_db)):
    """Ends the sign-in this refresh token belongs to, on every device that shares it. Always 204: the app is signed out either way."""
    ip = request.client.host if request.client else "?"
    if ratelimit.hit(f"mobile-logout:{ip}", 60):
        return Response(status_code=204)
    r = db.execute(select(m.RefreshToken).where(m.RefreshToken.token_hash == hash_token(b.refresh_token), m.RefreshToken.client_id == b.client_id)).scalar_one_or_none()
    if r:
        for x in db.execute(select(m.RefreshToken).where(m.RefreshToken.session_id == r.session_id)).scalars():
            x.revoked = True
        s = db.get(m.LoginSession, r.session_id)
        if s:
            s.revoked = True
        service.audit(db, "auth.logout", r.user_id, r.tenant_id, via="mobile")
        db.commit()
    return Response(status_code=204)
