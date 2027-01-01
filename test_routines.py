from datetime import date, timedelta
import pytest
import routines
from test_service import client, auth, create

DAY = date(2027, 1, 4)
PLAN = dict(name="Test A", note="only owner", category="Dom", weekdays=[1, 2],
            times=["18:30", "08:00"], start=DAY.isoformat(), end="2027-01-26")


@pytest.fixture(autouse=True)
def day(monkeypatch):
    monkeypatch.setattr(routines, "today", lambda: DAY)


def plans(c, user):
    r = c.get("/routines", headers=auth(user))
    assert r.status_code == 200
    return r.json()["items"]


def add(c, user="a", data=PLAN):
    result = c.post("/routines", headers=auth(user), json=data)
    assert result.status_code == 200, result.text
    return "/routines/" + result.json()["id"]


def join(c, user, owner="a"):
    code = c.post("/invite", headers=auth(owner)).json()["code"]
    r = c.post("/join", headers=auth(user), json={"code": code, "name": user})
    assert r.status_code == 200


@pytest.mark.parametrize("exit_method", ["remove", "leave", "owner_leaves"])
def test_scoped_sharing(client, exit_method):
    c=client
    home=create(c, "a")
    join(c, "b")
    one = add(c)
    add(c, data={**PLAN,"name":"Test B"})
    form = dict(homeId=home["homeId"], viewer="b", allow=True, revision=0)
    def grant(**args):
        return c.put(one+"/share",headers=auth("a"),json={**form,**args}).status_code
    assert not plans(c,"b")
    assert grant(viewer="c")==403
    assert grant(viewer="a")==400
    join(c, "c")
    assert grant()==200 and grant()==200
    assert not plans(c,"c")
    assert "routineShares" not in c.get("/home",headers=auth("b")).text
    assert "Test A" not in c.get("/home",headers=auth("a")).text
    item,=plans(c,"b")
    assert not item["mine"] and not item["note"] and not item["viewers"] and not item["week"]
    assert c.put(one, headers=auth("b"), json={"data":PLAN,"revision":0}).status_code == 404
    assert c.delete(one+"?revision=0",headers=auth("b")).status_code == 404
    assert c.put(one+"/share",headers=auth("b"),json={**form,"viewer":"c"}).status_code==404
    mark=dict(slot="08:00",done=True,day=DAY.isoformat(),revision=0)
    assert c.put(one+"/check",headers=auth("b"),json=mark).status_code==404
    assert grant(allow=False)==200 and not plans(c,"b")
    assert grant()==200
    if exit_method=="owner_leaves":
        assert c.delete("/membership", headers=auth("a")).status_code==200
        assert len(plans(c,"a"))==2
        join(c,"a","b")
    else:
        if exit_method=="remove":
            assert c.delete("/members/b", headers=auth("a")).status_code==200
        else:
            assert c.delete("/membership", headers=auth("b")).status_code==200
        join(c,"b")
    assert not plans(c,"b")
    assert not any(i["viewers"] for i in plans(c,"a"))
    assert grant()==200
    assert c.delete("/account/private",headers=auth("b")).status_code == 200
    assert len(plans(c,"a"))==2
    assert c.delete("/account/private",headers=auth("a")).status_code == 200
    assert not plans(c,"b") and not plans(c,"a")


@pytest.mark.parametrize("change", [{"name":" "},{"times":["25:00"]},{"weekdays":[8]},
    {"times":["08:00","08:00"]},{"weekdays":[]},{"end":"2027-01-01"},{"owner":"c"},
    {"viewers":["b"]}, {"completed":["08:00"]}])
def test_bad_plan(client,change):
    assert client.post("/routines",headers=auth("a"),json={**PLAN,**change}).status_code == 422


def test_private_any_time_and_conflicts(client, monkeypatch):
    c = client
    assert c.get("/routines").status_code == 401
    url = add(c, data={**PLAN, "times": []})
    assert not plans(c, "b")
    mark = dict(slot="any", done=True, day=DAY.isoformat(), revision=0)

    def toggle(**changes):
        return c.put(url + "/check", headers=auth("a"), json={**mark, **changes}).status_code

    def edit(rev, **changes):
        return c.put(url, headers=auth("a"), json={"revision": rev, "data": {
            **PLAN, "times": [], **changes}}).status_code

    assert toggle(slot="08:30") == 409
    assert toggle() == 200 and toggle() == 409
    assert edit(1, paused=True) == 200
    assert toggle(revision=2) == 409
    assert edit(2) == 200
    assert plans(c, "a")[0]["completed"] == ["any"]
    assert toggle(revision=3, done=False) == 200
    assert not plans(c, "a")[0]["completed"]
    assert toggle(revision=4) == 200
    monkeypatch.setattr(routines, "today", lambda: DAY + timedelta(days=1))
    item, = plans(c, "a")
    assert item["completed"] == [] and item["week"] == [0, 0, 0, 0, 0, 1, 0]
    assert toggle(revision=5) == 409
    assert toggle(revision=5, day=(DAY + timedelta(days=1)).isoformat()) == 200
    assert c.delete(url+"?revision=5", headers=auth("a")).status_code == 409
    assert c.delete(url+"?revision=6", headers=auth("a")).status_code == 200
    assert not plans(c, "a")


def test_separate_collections_and_grants(client):
    c = client
    home = create(c, "a")
    join(c, "b")
    old = c.post("/medicines", headers=auth("a"), json={"name": "Legacy"}).json()["id"]
    form = dict(homeId=home["homeId"], viewer="b", allow=True, revision=0)
    assert c.put("/medicines/"+old+"/share", headers=auth("a"), json=form).status_code == 200
    assert not plans(c, "a") and not plans(c, "b")
    url = add(c)
    assert not plans(c, "b")
    assert c.put(url+"/share", headers=auth("a"), json=form).status_code == 200
    mark = dict(slot="08:00", done=True, day=DAY.isoformat(), revision=0)
    assert c.put(url+"/check", headers=auth("a"), json=mark).status_code == 200
    item, = plans(c, "b")
    assert item["name"] == PLAN["name"] and item["completed"] == ["08:00"]
    assert not item["note"] and not item["week"]
    assert c.delete(url+"?revision=1", headers=auth("a")).status_code == 200
    assert c.get("/medicines", headers=auth("b")).json()["items"][0]["id"] == old
    assert c.delete("/account/private", headers=auth("a")).status_code == 200
    assert not c.get("/medicines", headers=auth("a")).json()["items"]
