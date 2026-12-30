import time
import uuid
import mongomock
import pytest
from fastapi.testclient import TestClient
import main


@pytest.fixture(autouse=True)
def clear_atlas_settings(monkeypatch):
    for key in ("DOM_MONGO_URI", "DOM_MONGO_PASSWORD", "DOM_ATLAS_HOST"):
        monkeypatch.delenv(key, raising=False)


def test_direct_password_does_not_change_connection(monkeypatch):
    monkeypatch.setenv("DOM_MONGO_PASSWORD", "test@raw+%40")
    monkeypatch.setenv("DOM_MONGO_URI", "invalid")
    assert main.atlas_password() == "test@raw+%40"


@pytest.fixture()
def client(monkeypatch):
    homes = mongomock.MongoClient().dom_db.homes
    homes.create_index("members.uid", unique=True)
    app = main.create_app()
    app.dependency_overrides[main.store] = lambda: homes
    def verify(header):
        if header not in ("Bearer a", "Bearer b", "Bearer c"):
            raise main.HTTPException(401)
        return dict(sub=header[-1], exp=time.time()+180)
    monkeypatch.setattr(main, "verify", verify)
    with TestClient(app) as service:
        yield service


def auth(who):
    return {"Authorization": "Bearer " + who}


def create(client, who):
    r = client.post("/home", headers=auth(who), json={"name": who})
    assert r.status_code == 200, r.text
    return r.json()


def test_denied_and_isolated(client):
    assert client.get("/home").status_code == 401
    a = create(client, "a")
    assert client.get("/home", headers=auth("b")).status_code == 404
    create(client, "b")
    body = {k:a[k] for k in ("homeId","data","revision")}
    assert client.put("/home", headers=auth("b"), json=body).status_code == 409
    assert client.get("/home", headers=auth("a")).json() == a


def test_sharing(client):
    a = create(client,"a")
    code = client.post("/invite",headers=auth("a")).json()["code"]
    assert code not in client.get("/home",headers=auth("a")).text
    invite = {"name":"Bartek","code":code}
    b = client.post("/join",headers=auth("b"), json=invite).json()
    assert a["homeId"]==b["homeId"]
    assert client.post("/join",headers=auth("c"), json=invite).status_code==400
    assert client.post("/invite",headers=auth("b")).status_code==403
    lid = str(uuid.uuid4())
    item = dict(listId=lid, id=str(uuid.uuid4()), name="Chleb", done=True)
    bill = dict(id=str(uuid.uuid4()),title="Prąd",first="2027-01-31",unit=3,step=1)
    change = dict(id=bill["id"]+":2027-01-31",date="2027-01-31",cents=2200,paid="2027-01-27")
    data = dict(lists=[dict(id=lid,title="Sklep")],items=[item],bills=[bill],changes=[change])
    body = dict(revision=b["revision"],homeId=b["homeId"],data=data)
    with client.websocket_connect("/live",headers=auth("a")) as sock:
        assert sock.receive_text()=="refresh"
        r=client.put("/home",headers=auth("b"),json=body)
        assert r.status_code==200, r.text
        assert sock.receive_text()=="refresh"
    assert client.put("/home",headers=auth("a"),json=body).status_code==409
    state=client.get("/home",headers=auth("a")).json()["data"]
    assert state["items"][0]["done"]
    assert state["changes"][0]["author"]=="Bartek"
    assert client.delete("/members/b",headers=auth("a")).status_code==200
    assert client.get("/home",headers=auth("b")).status_code==404
    assert client.delete("/membership",headers=auth("a")).status_code==200
    assert client.get("/home",headers=auth("a")).status_code==404


def test_invalid(client):
    a = create(client,"a")
    data = dict(bills=[{"id":str(uuid.uuid4()),"title":"Z","first":"2027-02-29","step":0,"unit":3}])
    assert client.put("/home", headers=auth("a"),json=dict(homeId=a["homeId"],revision=0,data=data)).status_code==422
    assert client.get("/home",headers=auth("a")).json()==a


def test_no_implicit_database(monkeypatch):
    monkeypatch.delenv("DOM_MONGO_URI",raising=False)
    monkeypatch.delenv("DOM_ATLAS_HOST",raising=False)
    with TestClient(main.app) as c:
        assert c.get("/health").status_code==200
        assert c.get("/ready").status_code==503


@pytest.mark.parametrize("suffix", ["/dom_db", "/", "/?appName=Cluster0", "/dom_db?retryWrites=true&w=majority"])
def test_atlas_url_formats_keep_pinned_connection(monkeypatch, suffix):
    seen = []
    def connect(uri, **options):
        seen.append((uri, options))
        return mongomock.MongoClient()
    monkeypatch.setattr(main, "MongoClient", connect)
    monkeypatch.setenv("DOM_MONGO_URI", f' "mongodb+srv://dom_api:test%40value@{main.ATLAS_HOST}{suffix}" ')
    db = main.store.__wrapped__()
    assert db.full_name == "dom_db.homes"
    uri, options = seen[0]
    assert uri == f"mongodb+srv://{main.ATLAS_HOST}/dom_db"
    assert options["tls"] and options["authSource"] == "admin"
    assert options["username"] == "dom_api" and options["password"] == "test@value"


@pytest.mark.parametrize("uri", [
    "mongodb+srv://dom_api:test@wrong.invalid/dom_db",
    f"mongodb+srv://other:test@{main.ATLAS_HOST}/dom_db",
    f"mongodb+srv://dom_api:test@{main.ATLAS_HOST}/unrelated",
    f"mongodb+srv://dom_api:test@{main.ATLAS_HOST}.invalid/dom_db",
    f"mongodb+srv://dom_api@{main.ATLAS_HOST}/dom_db",
])
def test_wrong_atlas_settings_never_connect(monkeypatch, capsys, uri):
    monkeypatch.setenv("DOM_MONGO_URI", uri)
    monkeypatch.setattr(main, "MongoClient", lambda *a, **k: pytest.fail("unexpected connection"))
    with pytest.raises(main.HTTPException) as error:
        main.store.__wrapped__()
    assert error.value.status_code == 503
    assert "test" not in capsys.readouterr().out
