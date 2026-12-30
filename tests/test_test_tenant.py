"""The Aadi-Test company: seed, wipe, one-time maintenance and the test sign-in page."""
import os

from sqlalchemy import select

from app import models as m, test_tenant as tt
from app.config import get_settings
from app.security import hash_password
from conftest import PW, login


def products(db):
    for key, name in (("tracker", "Project Tracker"), ("academics", "Academic Video Creation")):
        db.add(m.Product(key=key, name=name, initiate_url=f"https://{key}.example.com/login"))
    db.add(m.Product(key="video-engine", name="Video Engine", kind="service"))
    db.commit()


def test_seed_creates_the_company_and_is_repeatable(db):
    products(db)
    out = tt.seed(db)
    assert (out["people"], out["new_people"], out["subscriptions"]) == (15, 15, ["tracker", "academics", "video-engine"])
    again = tt.seed(db)
    assert again["new_people"] == 0
    assert db.query(m.User).count() == 15 and db.query(m.TenantMember).count() == 15
    admins = [x for x in db.execute(select(m.TenantMember).where(m.TenantMember.is_admin.is_(True))).scalars()]
    assert len(admins) == 1 and db.get(m.User, admins[0].user_id).email == "prajakta@aadi-test.example.com"
    assert not any(u.is_platform_admin for u in db.query(m.User))  # nobody here administers the platform
    assert db.query(m.MemberProduct).count() == 30  # 15 people x tracker + academics


def test_wipe_keeps_platform_administrators_products_and_keys(db):
    products(db)
    db.add(m.User(email="root@example.com", name="Root", password_hash=hash_password(PW), is_platform_admin=True))
    db.commit()
    tt.seed(db)
    counts = tt.wipe(db)
    assert counts["tenants"] == 1 and counts["users"] == 15
    assert [u.email for u in db.query(m.User)] == ["root@example.com"]
    assert db.query(m.Tenant).count() == 0 and db.query(m.Product).count() == 3 and db.query(m.SigningKey).count() >= 1


def test_maintenance_runs_once_per_id(db):
    products(db)
    tt.seed(db)
    first = tt.maintenance_once(db, "run-1")
    assert first and first["wiped"]["users"] == 15 and first["seeded"]["new_people"] == 15
    assert tt.maintenance_once(db, "run-1") is None  # the same id after a restart: nothing happens
    db.query(m.User).filter(m.User.email == "aman@aadi-test.example.com").delete()
    db.commit()
    assert tt.maintenance_once(db, "run-1") is None and db.query(m.User).count() == 14  # and it did not re-seed
    assert tt.maintenance_once(db, "run-2")["seeded"]["new_people"] == 15


def test_the_test_page_does_not_exist_when_switched_off(client, db, monkeypatch):
    products(db)
    tt.seed(db)
    monkeypatch.setenv("TEST_LOGINS_ENABLED", "false")
    get_settings.cache_clear()
    try:
        r = client.get("/testlogin")
        assert r.status_code == 404 and tt.PASSWORD not in r.text
    finally:
        monkeypatch.delenv("TEST_LOGINS_ENABLED")
        get_settings.cache_clear()


def test_only_the_test_page_lists_the_people(client, db, monkeypatch):
    products(db)
    tt.seed(db)
    monkeypatch.setenv("TEST_LOGINS_ENABLED", "true")
    get_settings.cache_clear()
    try:
        plain = client.get("/login").text
        assert "Aadi-Test" not in plain and tt.PASSWORD not in plain and "Forgot password?" in plain
        assert client.get("/testlogin", params={"next": "/company"}).text.count('name="next" value="/company"') == 16  # the form and every person
        page = client.get("/testlogin").text
        assert "<h1>Sign in</h1>" in page and "Forgot password?" in page  # same page as /login
        assert "Test company: Aadi-Test" in page and tt.PASSWORD in page and "prajakta@aadi-test.example.com" in page
        assert page.count('class="testrow"') == 15
        r = client.post("/login", data={"email": "prajakta@aadi-test.example.com", "password": tt.PASSWORD, "next": "/", "csrf": client.cookies.get("id_csrf")})
        assert r.status_code == 303  # the one-click form signs in
    finally:
        monkeypatch.delenv("TEST_LOGINS_ENABLED")
        get_settings.cache_clear()


def test_the_list_needs_the_company_to_exist(client, monkeypatch):
    monkeypatch.setenv("TEST_LOGINS_ENABLED", "true")
    get_settings.cache_clear()
    try:
        r = client.get("/testlogin")
        assert r.status_code == 200 and "Test company" not in r.text
    finally:
        monkeypatch.delenv("TEST_LOGINS_ENABLED")
        get_settings.cache_clear()


def test_every_test_person_has_a_valid_email_and_the_password_meets_the_policy():
    from app.security import check_password_strength
    assert check_password_strength(tt.PASSWORD) is None
    assert len({f for f, *_ in tt.PEOPLE}) == 15 and all(e.endswith(tt.DOMAIN) for e in map(tt.email_of, (f for f, *_ in tt.PEOPLE)))


def test_a_product_and_its_client_can_be_registered_from_the_environment(db):
    import json

    from app import cli

    spec = {"key": "employees", "name": "Employee Management", "initiate_url": "https://e.example.com/auth/login", "client_id": "employees-web",
            "redirect_uri": "https://e.example.com/auth/callback", "logout_uri": "https://e.example.com/", "client_secret": "cs-1", "product_secret": "ps-1"}
    assert cli.register_product_from_env(json.dumps(spec)) == "employees"
    cli.register_product_from_env(json.dumps({k: v for k, v in spec.items() if k not in ("client_secret", "product_secret")}))  # again, without secrets: nothing is lost
    db.expire_all()
    p, c = db.get(m.Product, "employees"), db.get(m.OAuthClient, "employees-web")
    assert p.active and p.initiate_url.endswith("/auth/login") and p.webhook_secret == "ps-1"
    assert c.redirect_uris == ["https://e.example.com/auth/callback"] and c.post_logout_redirect_uris == ["https://e.example.com/"] and c.secret_hash
    assert db.query(m.Product).count() == 1


def test_registering_from_the_environment_refuses_an_incomplete_text(db):
    import json

    import pytest

    from app import cli

    with pytest.raises(ValueError):
        cli.register_product_from_env(json.dumps({"key": "x", "name": "X"}))


def test_shared_services_a_client_and_subscriptions_can_be_registered_from_the_environment(db):
    import json

    import pytest

    from app import cli

    tt.seed(db)
    db.add(m.Product(key="employees", name="Employee Management", active=True))
    db.commit()
    spec = {"services": [{"key": "email", "name": "Email"}, {"key": "document", "name": "Document"}],
            "client": {"client_id": "employees-svc", "name": "Employee Management", "product_key": "employees", "client_secret": "s-1",
                       "audiences": ["email", "document"], "scopes": ["email:send", "document:write", "document:read"]},
            "subscribe": ["aadi-test", "no-such-company"]}
    assert cli.register_services_from_env(json.dumps(spec)) == ["email", "document"]
    cli.register_services_from_env(json.dumps({**spec, "client": {k: v for k, v in spec["client"].items() if k != "client_secret"}}))  # again: secret kept, nothing duplicated
    db.expire_all()
    assert db.get(m.Product, "email").kind == "service" and db.get(m.Product, "document").active
    c = db.get(m.ServiceClient, "employees-svc")
    assert c.secret_hash and c.audiences == ["email", "document"] and "email:send" in c.scopes
    tenant = db.query(m.Tenant).filter_by(slug="aadi-test").one()
    assert db.query(m.Subscription).filter(m.Subscription.tenant_id == tenant.id, m.Subscription.product_key.in_(["email", "document"])).count() == 2
    with pytest.raises(ValueError):
        cli.register_services_from_env(json.dumps({"services": [{"key": "employees", "name": "X"}]}))  # would turn a product into a service
    with pytest.raises(ValueError):
        cli.register_services_from_env(json.dumps({"services": []}))
