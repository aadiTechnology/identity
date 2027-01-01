"""The Aadi mobile app signs people in without a browser: password check, code, token, refresh, sign-out."""
from app import models as m
from app.routes.mobile import NATIVE_REDIRECT
from tests.conftest import PW, make_world, pkce

URL = "/api/v1/mobile/login"


def _world(db):
    w = make_world(db)
    db.add(m.OAuthClient(client_id="tracker-mobile", product_key="tracker", name="Tracker mobile", redirect_uris=[NATIVE_REDIRECT]))
    db.commit()
    return w


def _login(client, email, password=PW, client_id="tracker-mobile", challenge="c" * 43, **extra):
    return client.post(URL, json={"email": email, "password": password, "client_id": client_id, "code_challenge": challenge, **extra})


def _tokens(client, code, verifier, client_id="tracker-mobile"):
    return client.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": NATIVE_REDIRECT, "client_id": client_id, "code_verifier": verifier})


def test_login_code_token_refresh_and_logout(client, db):
    _world(db)
    v, ch = pkce()
    r = _login(client, "solo@example.com", challenge=ch)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    t = _tokens(client, r.json()["code"], v)
    assert t.status_code == 200
    body = t.json()
    assert body["access_token"] and body["refresh_token"]
    # refresh rotates
    r2 = client.post("/token", data={"grant_type": "refresh_token", "refresh_token": body["refresh_token"], "client_id": "tracker-mobile"})
    assert r2.status_code == 200 and r2.json()["refresh_token"] != body["refresh_token"]
    # logout revokes the newest token at once
    assert client.post("/api/v1/mobile/logout", json={"refresh_token": r2.json()["refresh_token"], "client_id": "tracker-mobile"}).status_code == 204
    r3 = client.post("/token", data={"grant_type": "refresh_token", "refresh_token": r2.json()["refresh_token"], "client_id": "tracker-mobile"})
    assert r3.status_code == 400
    # signing out twice, or with nonsense, is still quiet
    assert client.post("/api/v1/mobile/logout", json={"refresh_token": "nope", "client_id": "tracker-mobile"}).status_code == 204


def test_wrong_password_and_unknown_person_look_the_same(client, db):
    _world(db)
    a = _login(client, "solo@example.com", "Wrong-Pass-1")
    b = _login(client, "nobody@example.com", "Wrong-Pass-1")
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_account_locks_after_repeated_failures(client, db):
    _world(db)
    for _ in range(5):
        _login(client, "solo@example.com", "Wrong-Pass-1")
    assert _login(client, "solo@example.com").status_code == 401  # right password, but locked


def test_only_native_public_clients_may_use_it(client, db):
    _world(db)
    assert _login(client, "solo@example.com", client_id="tracker-web").status_code == 400  # a product's own client is refused
    assert _login(client, "solo@example.com", client_id="dms-web").status_code == 400      # confidential client too
    assert _login(client, "solo@example.com", client_id="missing").status_code == 400


def test_no_subscription_is_refused(client, db):
    _world(db)
    r = _login(client, "none@example.com")
    assert r.status_code == 403 and r.json()["error"] == "no_access"


def test_several_companies_ask_which_one(client, db):
    w = _world(db)
    r = _login(client, "multi@example.com")
    assert r.status_code == 200 and "code" not in r.json() and len(r.json()["choose"]) == 2
    r2 = _login(client, "multi@example.com", tenant_id=w["beta"].id)
    assert "code" in r2.json()
    assert _login(client, "solo@example.com", tenant_id=w["alpha"].id).status_code == 403  # not a member of that company


def test_code_needs_the_right_secret_and_works_once(client, db):
    _world(db)
    v, ch = pkce()
    code = _login(client, "solo@example.com", challenge=ch).json()["code"]
    assert _tokens(client, code, "not-the-secret" * 4).status_code == 400
    assert _tokens(client, code, v).status_code == 400  # a failed try spends the code
    code2 = _login(client, "solo@example.com", challenge=ch).json()["code"]
    assert _tokens(client, code2, v).status_code == 200
    assert _tokens(client, code2, v).status_code == 400


def test_login_is_rate_limited_per_account(client, db):
    _world(db)
    codes = [_login(client, "solo@example.com", "Wrong-Pass-1").status_code for _ in range(14)]
    assert 429 in codes


def test_clients_register_from_the_environment(client, db):
    from app import cli
    make_world(db)
    assert cli.register_mobile_clients_from_env('[{"client_id": "tracker-mobile", "product_key": "tracker"}]') == ["tracker-mobile"]
    c = db.get(m.OAuthClient, "tracker-mobile")
    assert c.redirect_uris == [NATIVE_REDIRECT] and not c.secret_hash
    assert _login(client, "solo@example.com").status_code == 200
