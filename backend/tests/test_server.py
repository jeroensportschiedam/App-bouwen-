"""HTTP-laag: inloggen, rechten, eigendom en alle beheerschermen."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import auth, database, models as m
from app import services as svc
from app.clock import local_date, utcnow
from app.server import app

PW = "geheim-genoeg"


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    m.Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    app.dependency_overrides[database.get_db] = lambda: db
    auth._attempts.clear()
    hashed = auth.hash_password(PW)
    trainer = m.Trainer(name="Tom")
    a, b = (m.Customer(name=n, email=f"{n}@x.nl", membership_type=m.SessionType.CLUB, notes="intern") for n in "ab")
    db.add_all([trainer, a, b])
    db.flush()
    db.add_all([m.User(email="o@x.nl", role="OWNER", password_hash=hashed),
                m.User(email="t@x.nl", role="TRAINER", trainer_id=trainer.id, password_hash=hashed),
                m.User(email="a@x.nl", role="MEMBER", customer_id=a.id, password_hash=hashed)])
    db.commit()

    def login(email):
        c = TestClient(app)
        assert c.post("/api/public/login", json={"email": email, "password": PW}).status_code == 200
        return c
    yield login, db, a, b
    app.dependency_overrides.clear()
    db.close()


def test_every_admin_route_needs_staff_and_my_route_needs_member(env):
    login, *_ = env
    anon, lid, owner = TestClient(app), login("a@x.nl"), login("o@x.nl")
    paths = {(meth, r.path) for r in _routes() for meth in r.methods}
    checked = 0
    for meth, path in paths:
        url = path.replace("{id}", "1")
        if path.startswith("/api/admin"):
            assert anon.request(meth, url, json={}).status_code == 401, path
            assert lid.request(meth, url, json={}).status_code == 403, path
            checked += 1
        elif path.startswith("/api/my"):
            assert anon.request(meth, url, json={}).status_code == 401, path
            assert owner.request(meth, url, json={}).status_code == 403, path
            checked += 1
    assert checked > 60


def _routes():
    from app.server import admin, my
    return [*admin.routes, *my.routes]


def test_trainer_has_no_access_to_money(env):
    login, _, a, _ = env
    t = login("t@x.nl")
    for path in ("invoices", "reports", "settings", "export/members.csv", "export/invoices.csv"):
        assert t.get("/api/admin/" + path).status_code == 403
    assert t.post(f"/api/admin/members/{a.id}/sell", json={"product_id": 1}).status_code == 403
    assert "mrr_cents" not in t.get("/api/admin/dashboard").json()
    assert t.get(f"/api/admin/members/{a.id}").json()["invoices"] == []


def test_wrong_password_and_throttle(env):
    c = TestClient(app)
    codes = [c.post("/api/public/login", json={"email": "o@x.nl", "password": "fout"}).status_code for _ in range(9)]
    assert codes[0] == 401 and codes[-1] == 429


def test_member_cannot_touch_someone_else(env):
    login, db, a, b = env
    with svc.LOCK:
        inv = svc.make_invoice(db, customer_id=b.id, description="<b>x</b>", total_cents=1090, vat_rate=9, today=local_date(utcnow()))
        db.commit()
    lid = login("a@x.nl")
    assert lid.get(f"/factuur/{inv.id}").status_code == 404
    assert lid.post(f"/api/my/invoices/{inv.id}/pay").status_code == 404
    page = login("o@x.nl").get(f"/factuur/{inv.id}").text
    assert "&lt;b&gt;" in page and "€ 10,00" in page and "€ 0,90" in page
    assert "intern" not in lid.get("/api/my/overview").text


def test_invite_link_works_once(env):
    login, db, a, b = env
    link = login("o@x.nl").post(f"/api/admin/members/{b.id}/invite").json()["link"]
    token, c = link.split("token=")[1], TestClient(app)
    assert c.post("/api/public/set-password", json={"token": token, "password": "nieuw-wachtwoord"}).json() == {"role": "MEMBER"}
    assert c.get("/api/my/overview").json()["profile"]["name"] == "b"
    assert c.post("/api/public/set-password", json={"token": token, "password": "nieuw-wachtwoord"}).status_code == 400


def test_full_flow(env):
    login, db, a, _ = env
    o, today = login("o@x.nl"), local_date(utcnow())
    act = o.post("/api/admin/activities", json={"name": "Club", "session_type": "CLUB", "capacity": 2}).json()
    prod = o.post("/api/admin/products", json={"name": "Onb", "kind": "MEMBERSHIP", "price_cents": 5000, "club_credits": -1}).json()
    r = o.post(f"/api/admin/members/{a.id}/memberships", json={"product_id": prod["id"], "start": str(today)})
    assert r.status_code == 200, r.text
    day = today + timedelta(days=2)
    s = o.post("/api/admin/sessions", json={"activity_id": act["id"], "start": f"{day}T19:00"}).json()
    lid = login("a@x.nl")
    assert lid.post(f"/api/my/sessions/{s['id']}/book").status_code == 200
    booking = lid.get("/api/my/overview").json()["bookings"][0]
    assert booking["can_cancel"] and lid.post(f"/api/my/bookings/{booking['id']}/cancel").status_code == 200
    ex = o.post("/api/admin/exercises", json={"name": "Squat"}).json()
    assert o.post("/api/admin/plans", json={"name": "A", "customer_id": a.id, "items": [{"exercise_id": ex["id"]}]}).status_code == 200
    log = {"date": str(today), "entries": [{"exercise_id": ex["id"], "sets": [{"reps": 5, "kg": 60}]}]}
    assert lid.post("/api/my/training-logs", json=log).status_code == 200
    assert "<svg" in lid.get("/api/my/qr.svg").text
    for path in ("dashboard", "members", "products", "staff", "series", "invoices", "checkins", "plans", "training-logs",
                 "messages", "reports", "settings", f"members/{a.id}", f"sessions/{s['id']}", f"sessions?start={today}&end={day}"):
        assert o.get("/api/admin/" + path).status_code == 200, path


def test_import_and_safe_export(env):
    login, *_ = env
    o = login("o@x.nl")
    csv = 'naam;email;product;resterende_credits;klant_sinds\n=1+1;n@x.nl;Clubtraining;3;01-02-2024\n;x@x.nl;;;\nDub;a@x.nl;;;\n'
    r = o.post("/api/admin/import/members", json={"text": csv}).json()
    assert r["added"] == 1 and len(r["skipped"]) == 2
    assert "'=1+1" in o.get("/api/admin/export/members.csv").text


def test_marketing_needs_consent(env):
    login, db, a, _ = env
    a.marketing_opt_in = True
    db.commit()
    body = {"segment": "active", "subject": "x", "body": "y", "preview": True}
    o = login("o@x.nl")
    assert o.post("/api/admin/campaigns", json=body).json()["count"] == 1
    assert o.post("/api/admin/campaigns", json=body | {"marketing": False}).json()["count"] == 2


def test_old_database_gets_new_columns(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/oud.db")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE customers (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, email VARCHAR, phone VARCHAR, "
                          "customer_since DATE, membership_type VARCHAR NOT NULL, status VARCHAR NOT NULL)"))
        conn.execute(text("INSERT INTO customers (name, membership_type, status) VALUES ('Oud', 'CLUB', 'ACTIVE')"))
    m.Base.metadata.create_all(engine)
    database.add_missing_columns(engine)
    assert "checkin_code" in {c["name"] for c in inspect(engine).get_columns("customers")}
    assert sessionmaker(bind=engine)().query(m.Customer).one().name == "Oud"
