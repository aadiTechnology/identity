"""Operator commands:  python -m app.cli <command> --help"""
import argparse
import getpass
import os
import sys

from sqlalchemy import select

from . import models as m
from .db import Base, SessionLocal, engine
from .security import check_password_strength, ensure_signing_key, hash_password, hash_token, new_token


def create_admin(a):
    pw = os.environ.get("IDENTITY_ADMIN_PASSWORD") or getpass.getpass("Password: ")
    weak = check_password_strength(pw)
    if weak:
        sys.exit(weak)
    with SessionLocal() as db:
        u = db.execute(select(m.User).where(m.User.email == a.email.lower())).scalar_one_or_none()
        if u:
            u.is_platform_admin, u.password_hash, u.status = True, hash_password(pw), "active"
        else:
            db.add(m.User(email=a.email.lower(), name=a.name, password_hash=hash_password(pw), is_platform_admin=True))
        db.commit()
    print("Platform admin ready:", a.email)


def register_product(a):
    with SessionLocal() as db:
        p = db.get(m.Product, a.key) or m.Product(key=a.key, name=a.name)
        p.name, p.description, p.initiate_url, p.active = a.name, a.description, a.initiate_url, True
        db.merge(p)
        db.commit()
    print("Product registered:", a.key)


def register_service(a):
    """A shared service that products call (not a place people sign in). Companies are entitled to it through a normal subscription."""
    with SessionLocal() as db:
        p = db.get(m.Product, a.key) or m.Product(key=a.key, name=a.name)
        p.name, p.description, p.kind, p.active = a.name, a.description, "service", True
        db.merge(p)
        db.commit()
    print("Service registered:", a.key)


def set_product_secret(a):
    """Create (or replace) the shared secret a product uses to call Identity (snapshot reads and enrolling people). Shown once."""
    with SessionLocal() as db:
        p = db.get(m.Product, a.key)
        if p is None:
            sys.exit(f"No product {a.key!r}. Register it first with register-product.")
        secret = new_token()[0]
        p.webhook_secret = secret
        db.commit()
    print(f"Secret for {a.key} (shown once; put it in that product's IDENTITY_PRODUCT_SECRET):")
    print(secret)


def register_client(a):
    secret = None
    with SessionLocal() as db:
        c = db.get(m.OAuthClient, a.client_id) or m.OAuthClient(client_id=a.client_id, product_key=a.product, name=a.name or a.client_id)
        c.product_key, c.redirect_uris, c.post_logout_redirect_uris, c.active = a.product, a.redirect_uri, a.logout_uri, True
        if a.confidential and not c.secret_hash:
            secret = new_token()[0]
            c.secret_hash = hash_token(secret)
        db.merge(c)
        db.commit()
    print("Client registered:", a.client_id)
    if secret:
        print("Client secret (shown once, store it in the product's environment):", secret)


def import_tracker_cmd(a):
    from .importer import import_tracker

    with SessionLocal() as db:
        rep = import_tracker(db, a.source_url, a.product)
        print("\n".join(rep.lines()))
        if a.dry_run:
            db.rollback()
            print("Dry run: nothing was written.")
        else:
            db.commit()
            print("Imported.")


DEMO_PASSWORD = "Demo-Password-1"


def seed_demo(_):
    """Fictional companies and people so every screen can be shown. Refuses to run in production."""
    from .config import get_settings

    if get_settings().is_prod:
        sys.exit("seed-demo is for demo and test environments only (APP_ENV=demo).")
    with SessionLocal() as db:
        for key, name, desc in [("tracker", "Project Tracker", "Projects, timesheets and profitability"), ("dms", "Documents", "Versioned files and approvals"),
                                ("crm", "CRM", "Leads, deals and follow-ups"), ("social", "Aadi Social", "Brand kit and social publishing")]:
            iss = get_settings().issuer
            db.merge(m.Product(key=key, name=name, description=desc, initiate_url=f"{iss}/demo/{key}/login", active=True))
            cid = f"demo-{key}"
            db.merge(m.OAuthClient(client_id=cid, product_key=key, name=name + " (demo)", redirect_uris=[f"{iss}/demo/{key}/callback"],
                                   post_logout_redirect_uris=[f"{iss}/demo/{key}/signed-out"], active=True))
        db.commit()
        if not db.execute(select(m.User).where(m.User.email == "admin@demo.example.com")).scalar_one_or_none():
            db.add(m.User(email="admin@demo.example.com", name="Platform Admin", password_hash=hash_password(DEMO_PASSWORD), is_platform_admin=True))
            db.commit()
        tenants = {}
        for name, subs in [("Sunrise Logistics", ["tracker", "dms", "crm"]), ("Greenline Foods", ["tracker"]), ("Frostway Dairy", ["dms"])]:
            slug = name.lower().replace(" ", "-")
            t = db.execute(select(m.Tenant).where(m.Tenant.slug == slug)).scalar_one_or_none() or m.Tenant(name=name, slug=slug)
            db.add(t)
            db.flush()
            for k in subs:
                if not db.execute(select(m.Subscription).where(m.Subscription.tenant_id == t.id, m.Subscription.product_key == k)).scalar_one_or_none():
                    db.add(m.Subscription(tenant_id=t.id, product_key=k))
            tenants[slug] = t
        people = [("asha@demo.example.com", "Asha Rao", ["sunrise-logistics", "greenline-foods"]), ("rahul@demo.example.com", "Rahul Deshmukh", ["greenline-foods"]),
                  ("meera@demo.example.com", "Meera Iyer", ["frostway-dairy"]), ("priya@demo.example.com", "Priya Nair", ["sunrise-logistics"]),
                  ("nobody@demo.example.com", "Neha Kapoor", [])]
        for email, name, slugs in people:
            u = db.execute(select(m.User).where(m.User.email == email)).scalar_one_or_none()
            if not u:
                u = m.User(email=email, name=name, password_hash=hash_password(DEMO_PASSWORD))
                db.add(u)
                db.flush()
            for s_ in slugs:
                if not db.execute(select(m.TenantMember).where(m.TenantMember.tenant_id == tenants[s_].id, m.TenantMember.user_id == u.id)).scalar_one_or_none():
                    db.add(m.TenantMember(tenant_id=tenants[s_].id, user_id=u.id))
        db.commit()
    _seed_tracker_demo()
    print("Demo data ready. Sign in as asha@demo.example.com (two companies), rahul@... (one product), meera@... (one product), nobody@... (none). Password:", DEMO_PASSWORD)


def register_product_from_env(raw: str) -> str:
    """Registers a product and its sign-in client from one JSON text (the REGISTER_PRODUCT_JSON variable), so a product can be added where there is no shell.
    Idempotent. A secret is set only when the text carries one; an existing secret is left alone otherwise. No people, companies or subscriptions are created.
    {"key": "employees", "name": "Employee Management", "description": "...", "initiate_url": "https://x/auth/login", "client_id": "employees-web",
     "redirect_uri": "https://x/auth/callback", "logout_uri": "https://x/", "client_secret": "...", "product_secret": "..."}"""
    import json

    spec = json.loads(raw)
    for k in ("key", "name", "initiate_url", "client_id", "redirect_uri"):
        if not spec.get(k):
            raise ValueError(f"REGISTER_PRODUCT_JSON needs {k}")
    with SessionLocal() as db:
        p = db.get(m.Product, spec["key"]) or m.Product(key=spec["key"], name=spec["name"])
        p.name, p.description, p.initiate_url, p.active = spec["name"], spec.get("description", ""), spec["initiate_url"], True
        if spec.get("product_secret"):
            p.webhook_secret = spec["product_secret"]
        db.merge(p)
        c = db.get(m.OAuthClient, spec["client_id"]) or m.OAuthClient(client_id=spec["client_id"], product_key=spec["key"], name=spec["name"])
        c.product_key, c.active = spec["key"], True
        c.redirect_uris = [spec["redirect_uri"]]
        c.post_logout_redirect_uris = [spec["logout_uri"]] if spec.get("logout_uri") else []
        if spec.get("client_secret"):
            c.secret_hash = hash_token(spec["client_secret"])
        db.merge(c)
        db.commit()
    return spec["key"]


def register_mobile_clients_from_env(raw: str) -> list[str]:
    """Registers the mobile app's public sign-in clients from one JSON text (the REGISTER_MOBILE_CLIENTS_JSON variable):
    [{"client_id": "employees-mobile", "product_key": "employees"}]. Idempotent; the product must already exist. A client has no secret and one
    return address, the app's own, so it can only be used by the mobile sign-in endpoint."""
    import json
    from .routes.mobile import NATIVE_REDIRECT

    items = json.loads(raw)
    done = []
    with SessionLocal() as db:
        for it in items:
            if not it.get("client_id") or not it.get("product_key"):
                raise ValueError("REGISTER_MOBILE_CLIENTS_JSON needs client_id and product_key")
            p = db.get(m.Product, it["product_key"])
            if p is None:
                raise ValueError(f"unknown product {it['product_key']}")
            c = db.get(m.OAuthClient, it["client_id"]) or m.OAuthClient(client_id=it["client_id"], product_key=p.key, name=p.name + " (mobile app)")
            c.product_key, c.active, c.redirect_uris, c.post_logout_redirect_uris, c.secret_hash = p.key, True, [NATIVE_REDIRECT], [], ""
            db.merge(c)
            done.append(it["client_id"])
        db.commit()
    return done


def register_services_from_env(raw: str) -> list[str]:
    """Registers shared services (kind "service"), one service client for a calling product and, optionally, active subscriptions for named companies, from one
    JSON text (the REGISTER_SERVICES_JSON variable). Idempotent; a client secret is set only when the text carries one. No people or companies are created.
    {"services": [{"key": "email", "name": "Email", "description": "..."}],
     "client": {"client_id": "employees-svc", "name": "Employee Management", "product_key": "employees", "client_secret": "...",
                "audiences": ["email", "document"], "scopes": ["email:send", "document:write", "document:read"]},
     "subscribe": ["aadi-test"]}   (company slugs that get an active subscription to every listed service)"""
    import json

    spec = json.loads(raw)
    services = spec.get("services") or []
    if not services or not all(x.get("key") and x.get("name") for x in services):
        raise ValueError("REGISTER_SERVICES_JSON needs services with key and name")
    client = spec.get("client")
    if client and not (client.get("client_id") and client.get("product_key") and client.get("audiences") and client.get("scopes")):
        raise ValueError("REGISTER_SERVICES_JSON client needs client_id, product_key, audiences and scopes")
    with SessionLocal() as db:
        for x in services:
            p = db.get(m.Product, x["key"]) or m.Product(key=x["key"], name=x["name"])
            if p.kind != "service" and db.get(m.Product, x["key"]) is not None:
                raise ValueError(f"{x['key']} already exists and is not a service")
            p.name, p.description, p.kind, p.active = x["name"], x.get("description", ""), "service", True
            db.merge(p)
        db.flush()
        if client:
            if not db.get(m.Product, client["product_key"]):
                raise ValueError(f"unknown calling product {client['product_key']}")
            c = db.get(m.ServiceClient, client["client_id"]) or m.ServiceClient(client_id=client["client_id"], name=client.get("name") or client["client_id"],
                                                                            product_key=client["product_key"], secret_hash="")
            c.product_key, c.audiences, c.scopes, c.active = client["product_key"], list(client["audiences"]), list(client["scopes"]), True
            if client.get("client_secret"):
                c.secret_hash = hash_token(client["client_secret"])
            if not c.secret_hash:
                raise ValueError("a new service client needs a client_secret")
            db.merge(c)
        for slug in spec.get("subscribe") or []:
            t = db.execute(select(m.Tenant).where(m.Tenant.slug == slug)).scalar_one_or_none()
            if t is None:
                continue
            for x in services:
                if not db.execute(select(m.Subscription).where(m.Subscription.tenant_id == t.id, m.Subscription.product_key == x["key"])).scalar_one_or_none():
                    db.add(m.Subscription(tenant_id=t.id, product_key=x["key"], status="active"))
        db.commit()
    return [x["key"] for x in services]


def _register_tracker(url: str):
    """Registers Project Tracker as a product and its sign-in client. No people, companies or subscriptions are created."""
    with SessionLocal() as db:
        existing = db.get(m.Product, "tracker")
        secret = os.environ.get("TRACKER_WEBHOOK_SECRET") or (existing.webhook_secret if existing else "")
        db.merge(m.Product(key="tracker", name="Project Tracker", description="Projects, timesheets and profitability",
                           initiate_url=f"{url}/api/auth/sso/start", active=True,
                           webhook_url=f"{url}/api/auth/identity-events" if secret else "", webhook_secret=secret))
        db.merge(m.OAuthClient(client_id="tracker-web", product_key="tracker", name="Project Tracker", redirect_uris=[f"{url}/api/auth/sso/callback"],
                               post_logout_redirect_uris=[f"{url}/"], active=True))
        db.commit()


DEV_ACADEMICS_SECRET = "dev-academics-secret"  # local development only (the real instance gets a random one)


def dev_setup(a):
    """Local development: registers Project Tracker, Academic Video Creation and the Video Engine service with their local addresses and sign-in
    clients, then seeds the Aadi-Test company. Safe to repeat. Addresses: Tracker http://localhost:8000, Academic web http://localhost:5174."""
    from . import test_tenant

    tracker, academic = a.tracker_url.rstrip("/"), a.academic_url.rstrip("/")
    with SessionLocal() as db:
        ensure_signing_key(db)
        db.merge(m.Product(key="tracker", name="Project Tracker", description="Projects, timesheets and profitability", initiate_url=f"{tracker}/api/auth/sso/start", active=True))
        db.merge(m.Product(key="academics", name="Academic Video Creation", description="Lessons to narrated videos", initiate_url=f"{academic}/auth/login", active=True))
        db.merge(m.Product(key="video-engine", name="Video Engine", description="Shared service: turns approved scripts into narrated videos", kind="service", active=True))
        db.flush()
        db.merge(m.OAuthClient(client_id="tracker-web", product_key="tracker", name="Project Tracker", redirect_uris=[f"{tracker}/api/auth/sso/callback"],
                               post_logout_redirect_uris=[f"{tracker}/"], active=True))
        db.merge(m.OAuthClient(client_id="academics-web", product_key="academics", name="Academic Video Creation", secret_hash=hash_token(DEV_ACADEMICS_SECRET),
                               redirect_uris=[f"{academic}/auth/callback"], post_logout_redirect_uris=[f"{academic}/"], active=True))
        db.merge(m.ServiceClient(client_id="academic-video", name="Academic Video Creation", product_key="academics", secret_hash=hash_token("dev-video-secret"),
                                 audiences=["video-engine"], scopes=["video:create", "video:read", "video:cancel"], active=True))
        db.commit()
        out = test_tenant.seed(db)
    print("Local products registered. Aadi-Test:", out)
    print("Sign in with any Aadi-Test person; the password is", test_tenant.PASSWORD)


def seed_test(_):
    """Adds or refreshes the Aadi-Test company and its 15 people (safe to repeat)."""
    from . import test_tenant

    with SessionLocal() as db:
        ensure_signing_key(db)
        out = test_tenant.seed(db)
    print("Aadi-Test ready:", out, "| every person signs in with the password", test_tenant.PASSWORD)


def reset_and_seed_test(a):
    """ERASES every company, person, session and audit entry (platform administrators, products, clients and keys stay), then seeds Aadi-Test."""
    from . import test_tenant

    if not a.yes:
        if input("This ERASES all companies and people in this database. Type YES to continue: ").strip() != "YES":
            sys.exit("Cancelled. Nothing was changed.")
    with SessionLocal() as db:
        ensure_signing_key(db)
        counts = test_tenant.wipe(db)
        out = test_tenant.seed(db)
    print("Erased:", counts)
    print("Aadi-Test ready:", out)


def bootstrap(_):
    """Runs at every start: registers Project Tracker when TRACKER_URL is set. Idempotent, safe in production."""
    url = os.environ.get("TRACKER_URL", "").rstrip("/")
    if url:
        _register_tracker(url)
        print("Project Tracker registered for", url)
    raw = os.environ.get("REGISTER_PRODUCT_JSON", "").strip()
    if raw:
        print("Product registered from the environment:", register_product_from_env(raw))
    raw = os.environ.get("REGISTER_MOBILE_CLIENTS_JSON", "").strip()
    if raw:
        print("Mobile clients registered from the environment:", register_mobile_clients_from_env(raw))
    raw = os.environ.get("REGISTER_SERVICES_JSON", "").strip()
    if raw:
        print("Services registered from the environment:", register_services_from_env(raw))
    # One-time maintenance, switched on by setting BOTH variables in the environment (then it runs once per id, however often the app restarts):
    #   APP_MAINTENANCE=reset-and-seed-aadi-test   APP_MAINTENANCE_ID=<any new text>   APP_MAINTENANCE_CONFIRM=ERASE-ALL-DATA
    if os.environ.get("APP_MAINTENANCE") == "reset-and-seed-aadi-test" and os.environ.get("APP_MAINTENANCE_CONFIRM") == "ERASE-ALL-DATA" and os.environ.get("APP_MAINTENANCE_ID"):
        from . import test_tenant

        with SessionLocal() as db:
            ensure_signing_key(db)
            out = test_tenant.maintenance_once(db, os.environ["APP_MAINTENANCE_ID"])
        print("Maintenance:", "already done for this id" if out is None else out)


def _seed_tracker_demo():
    """When TRACKER_URL is set, point the Project Tracker product at the real demo Project Tracker and add its demo people."""
    url = os.environ.get("TRACKER_URL", "").rstrip("/")
    if not url:
        return
    from .demo_people import DOMAIN, PEOPLE, TENANT_NAME, TENANT_SLUG

    _register_tracker(url)
    with SessionLocal() as db:
        t = db.execute(select(m.Tenant).where(m.Tenant.slug == TENANT_SLUG)).scalar_one_or_none() or m.Tenant(name=TENANT_NAME, slug=TENANT_SLUG)
        db.add(t)
        db.flush()
        if not db.execute(select(m.Subscription).where(m.Subscription.tenant_id == t.id, m.Subscription.product_key == "tracker")).scalar_one_or_none():
            db.add(m.Subscription(tenant_id=t.id, product_key="tracker"))
        for key, name in PEOPLE:
            email = f"{key}@{DOMAIN}"
            u = db.execute(select(m.User).where(m.User.email == email)).scalar_one_or_none()
            if not u:
                u = m.User(email=email, name=name, password_hash=hash_password(DEMO_PASSWORD))
                db.add(u)
                db.flush()
            mem = db.execute(select(m.TenantMember).where(m.TenantMember.tenant_id == t.id, m.TenantMember.user_id == u.id)).scalar_one_or_none()
            if not mem:
                db.add(m.TenantMember(tenant_id=t.id, user_id=u.id, is_admin=key == "priya.rao"))  # the CEO administers the company's people
            elif key == "priya.rao":
                mem.is_admin = True
        # one person who has an Aadi account but no Project Tracker user (shows the refusal)
        v = db.execute(select(m.User).where(m.User.email == f"visitor@{DOMAIN}")).scalar_one_or_none()
        if not v:
            v = m.User(email=f"visitor@{DOMAIN}", name="Vera Visitor", password_hash=hash_password(DEMO_PASSWORD))
            db.add(v)
            db.flush()
            db.add(m.TenantMember(tenant_id=t.id, user_id=v.id))
        db.commit()
    print("Project Tracker demo wired to", url)


def rotate_key(_):
    from .security import rotate_signing_key

    with SessionLocal() as db:
        k = rotate_signing_key(db)
    print("New signing key", k.kid, "(older keys stay published until their tokens expire)")


def encrypt_secrets(_):
    """Encrypt the webhook secrets and signing keys already stored in plaintext. Needs SECRETS_KEY. Safe to repeat: encrypted values are left alone."""
    from sqlalchemy import text
    from sqlalchemy.orm.attributes import flag_modified

    from .config import get_settings
    from .secrets_box import is_encrypted

    if not get_settings().secrets_key:
        sys.exit('SECRETS_KEY is not set: nothing to do. Generate one with: python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"')
    done = 0
    with SessionLocal() as db:
        targets = [(p, "webhook_secret", "SELECT webhook_secret FROM products WHERE key = :id", p.key) for p in db.execute(select(m.Product)).scalars()]
        targets += [(k, "private_pem", "SELECT private_pem FROM signing_keys WHERE kid = :id", k.kid) for k in db.execute(select(m.SigningKey)).scalars()]
        for row, col, sql, ident in targets:
            stored = db.execute(text(sql), {"id": ident}).scalar()  # the ORM hands back decrypted text, so read what is really stored
            if stored and not is_encrypted(stored):
                flag_modified(row, col)  # rewriting the same value makes the column type encrypt it
                done += 1
        db.commit()
    print(f"Encrypted {done} stored secret(s).")


def init_db(_):
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        ensure_signing_key(db)
    print("Tables ready (use Alembic in production).")


def main():
    p = argparse.ArgumentParser(prog="app.cli")
    sp = p.add_subparsers(required=True)
    x = sp.add_parser("create-admin")
    x.add_argument("--email", required=True)
    x.add_argument("--name", default="Platform Admin")
    x.set_defaults(f=create_admin)
    x = sp.add_parser("register-product")
    x.add_argument("--key", required=True)
    x.add_argument("--name", required=True)
    x.add_argument("--initiate-url", required=True)
    x.add_argument("--description", default="")
    x.set_defaults(f=register_product)
    x = sp.add_parser("register-service")
    x.add_argument("--key", required=True)
    x.add_argument("--name", required=True)
    x.add_argument("--description", default="")
    x.set_defaults(f=register_service)
    x = sp.add_parser("dev-setup")
    x.add_argument("--tracker-url", default="http://localhost:8000")
    x.add_argument("--academic-url", default="http://localhost:5174")
    x.set_defaults(f=dev_setup)
    sp.add_parser("seed-test").set_defaults(f=seed_test)
    x = sp.add_parser("reset-and-seed-test")
    x.add_argument("--yes", action="store_true", help="do not ask (for the setup script and automation)")
    x.set_defaults(f=reset_and_seed_test)
    x = sp.add_parser("set-product-secret")
    x.add_argument("--key", required=True)
    x.set_defaults(f=set_product_secret)
    x = sp.add_parser("register-client")
    x.add_argument("--client-id", required=True)
    x.add_argument("--product", required=True)
    x.add_argument("--name")
    x.add_argument("--redirect-uri", action="append", required=True)
    x.add_argument("--logout-uri", action="append", default=[])
    x.add_argument("--confidential", action="store_true", help="issue a client secret (server-side apps)")
    x.set_defaults(f=register_client)
    x = sp.add_parser("import-tracker")
    x.add_argument("--source-url", required=True, help="Project Tracker database URL (read-only account recommended)")
    x.add_argument("--product", default="tracker")
    x.add_argument("--dry-run", action="store_true")
    x.set_defaults(f=import_tracker_cmd)
    x = sp.add_parser("rotate-key")
    x.set_defaults(f=rotate_key)
    x = sp.add_parser("encrypt-secrets")
    x.set_defaults(f=encrypt_secrets)
    x = sp.add_parser("bootstrap")
    x.set_defaults(f=bootstrap)
    x = sp.add_parser("seed-demo")
    x.set_defaults(f=seed_demo)
    x = sp.add_parser("init-db")
    x.set_defaults(f=init_db)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
