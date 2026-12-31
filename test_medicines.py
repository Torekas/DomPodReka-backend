from datetime import date, timedelta
import pytest
import medicines
from test_service import client, auth, create

DAY = date(2027, 1, 4)
PLAN = dict(name="Test A", note="only owner", dose="test", weekdays=[1, 2],
            times=["18:30", "08:00"], start=DAY.isoformat(), end="2027-01-26")


@pytest.fixture(autouse=True)
def day(monkeypatch):
    monkeypatch.setattr(medicines, "today", lambda: DAY)


def shelf(c, user):
    r = c.get("/medicines", headers=auth(user))
    assert r.status_code == 200
    return r.json()["items"]


def add(c, user="a", data=PLAN):
    result = c.post("/medicines", headers=auth(user), json=data)
    assert result.status_code == 200, result.text
    return "/medicines/" + result.json()["id"]


def join(c, user, owner="a"):
    code = c.post("/invite", headers=auth(owner)).json()["code"]
    r = c.post("/join", headers=auth(user), json={"code": code, "name": user})
    assert r.status_code == 200


def test_private_without_home_and_stale_device(client, monkeypatch):
    c = client
    assert c.get("/medicines").status_code == 401
    url = add(c)
    assert shelf(c, "b") == []
    a, = shelf(c, "a")
    assert a["times"] == ["08:00", "18:30"] and a["mine"] and not a["viewers"]
    mark = dict(time="08:00", taken=True, day=DAY.isoformat(), revision=0)
    assert c.put(url+"/dose", headers=auth("a"), json={**mark, "time":"12:30"}).status_code == 409
    assert c.put(url+"/dose", headers=auth("a"), json=mark).status_code == 200
    assert c.put(url+"/dose", headers=auth("a"), json=mark).status_code == 409
    assert shelf(c, "a")[0]["taken"] == ["08:00"]
    assert c.put(url, headers=auth("a"), json={"data":{"name":"other"}, "revision":1}).status_code == 412
    assert c.put(url+"/dose", headers=auth("a"), json={**mark,"taken":False,"revision":1}).status_code == 200
    assert shelf(c, "a")[0]["taken"] == []
    assert c.put(url+"/dose", headers=auth("a"), json={**mark,"revision":2}).status_code == 200
    monkeypatch.setattr(medicines, "today", lambda: DAY + timedelta(days=1))
    assert not shelf(c, "a")[0]["taken"]
    assert c.put(url+"/dose", headers=auth("a"), json={**mark,"revision":3}).status_code == 409
    assert c.put(url, headers=auth("a"), json={"data":{"name":"second"}, "revision":3}).status_code == 200
    assert c.delete(url+"?revision=3",headers=auth("a")).status_code == 409
    assert c.delete(url+"?revision=4",headers=auth("a")).status_code == 200
    assert not shelf(c,"a")


@pytest.mark.parametrize("exit_method", ["remove", "leave", "owner_leaves"])
def test_scoped_sharing(client, exit_method):
    c=client
    home=create(c, "a")
    join(c, "b")
    one = add(c)
    add(c, data={"name":"Test B"})
    form = dict(homeId=home["homeId"], viewer="b", allow=True, revision=0)
    def grant(**args):
        return c.put(one+"/share",headers=auth("a"),json={**form,**args}).status_code
    assert not shelf(c,"b")
    assert grant(viewer="c")==403
    assert grant(viewer="a")==400
    join(c, "c")
    assert grant()==200 and grant()==200
    assert not shelf(c,"c")
    assert "medicineShares" not in c.get("/home",headers=auth("b")).text
    assert "Test A" not in c.get("/home",headers=auth("a")).text
    item,=shelf(c,"b")
    assert not item["mine"] and not item["note"] and not item["viewers"]
    assert c.put(one, headers=auth("b"), json={"data":PLAN,"revision":0}).status_code == 404
    assert c.delete(one+"?revision=0",headers=auth("b")).status_code == 404
    assert c.put(one+"/share",headers=auth("b"),json={**form,"viewer":"c"}).status_code==404
    mark=dict(time="08:00",taken=True,day=DAY.isoformat(),revision=0)
    assert c.put(one+"/dose",headers=auth("b"),json=mark).status_code==404
    assert grant(allow=False)==200 and not shelf(c,"b")
    assert grant()==200
    if exit_method=="owner_leaves":
        assert c.delete("/membership", headers=auth("a")).status_code==200
        assert len(shelf(c,"a"))==2
        join(c,"a","b")
    else:
        if exit_method=="remove":
            assert c.delete("/members/b", headers=auth("a")).status_code==200
        else:
            assert c.delete("/membership", headers=auth("b")).status_code==200
        join(c,"b")
    assert not shelf(c,"b")
    assert not any(i["viewers"] for i in shelf(c,"a"))
    assert grant()==200
    assert c.delete("/medicines",headers=auth("b")).status_code == 200
    assert len(shelf(c,"a"))==2
    assert c.delete("/medicines",headers=auth("a")).status_code == 200
    assert not shelf(c,"b") and not shelf(c,"a")


@pytest.mark.parametrize("change", [{"name":" "},{"times":["25:00"]},{"weekdays":[8]},
    {"times":["08:00","08:00"]},{"weekdays":[]},{"end":"2027-01-01"},{"owner":"c"},
    {"viewers":["b"]}, {"taken":["08:00"]}])
def test_bad_plan(client,change):
    assert client.post("/medicines",headers=auth("a"),json={**PLAN,**change}).status_code == 422
