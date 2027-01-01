"""Account-owned household routines, separate from the shared home snapshot."""
from datetime import date, datetime, timedelta
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Query
from pydantic import Field, StrictBool, model_validator

from models import Form, Title

Clock = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
Version = Annotated[int, Field(ge=0, le=2**53)]


def today():
    return datetime.now(ZoneInfo("Europe/Warsaw")).date()


class Routine(Form):
    name: Title
    category: Literal["Dom", "Rośliny", "Zwierzęta", "Porządki", "Nauka", "Inne"] = "Dom"
    description: str = Field(default="", max_length=300)
    note: str = Field(default="", max_length=500)
    weekdays: list[Annotated[int, Field(ge=1, le=7)]] = Field(min_length=1, max_length=7)
    times: list[Clock] = Field(default_factory=list, max_length=12)
    start: date
    end: date | Literal[""] = ""
    paused: StrictBool = False

    @model_validator(mode="after")
    def check(self):
        if self.end and self.end < self.start:
            raise ValueError("Invalid date range")
        if len(set(self.times)) != len(self.times) or len(set(self.weekdays)) != len(self.weekdays):
            raise ValueError("Duplicate schedule entry")
        self.times.sort()
        self.weekdays.sort()
        return self

    def slots(self, day):
        if (self.paused or day < self.start or (self.end and day > self.end)
                or day.isoweekday() not in self.weekdays):
            return []
        return self.times or ["any"]


class Edit(Form):
    revision: Version
    data: Routine


class Check(Form):
    revision: Version
    day: date
    slot: Clock | Literal["any"]
    done: StrictBool


class Share(Form):
    homeId: str = Field(min_length=1, max_length=64)
    viewer: str = Field(min_length=1, max_length=128)
    allow: StrictBool
    revision: Version


def register(app, user, store):
    def own(rid, uid, version):
        return {"_id": rid, "owner": uid, "revision": version}

    def current(db, rid, uid, version):
        row = db.database.routines.find_one({"_id": rid, "owner": uid})
        if not row:
            raise HTTPException(404, "Brak rutyny.")
        if row["revision"] != version:
            raise HTTPException(409, "Odśwież rutyny.")
        return row

    def committed(changed):
        if not changed:
            raise HTTPException(409, "Odśwież rutyny.")
        return {"ok": True}

    def view(row, day, own_view, owner_name, viewers):
        data = row["data"].copy()
        if not own_view:
            data["note"] = ""
        marks = row.get("marks", {})
        # No access to other days, viewer identities or the private note for recipients.
        week = [len(marks.get((day - timedelta(days=i)).isoformat(), []))
                for i in reversed(range(7))] if own_view else []
        return dict(**data, id=row["_id"], revision=row["revision"], mine=own_view,
                    ownerName=owner_name, viewers=viewers if own_view else [],
                    completed=marks.get(day.isoformat(), []), week=week)

    @app.get("/routines")
    def read(uid=Depends(user), db=Depends(store)):
        day = today()
        home = db.find_one({"members.uid": uid}, {"members": 1, "routineShares": 1}) or {}
        members = {m["uid"]: m["name"] for m in home.get("members", [])}
        shared, viewers = {}, {}
        for grant in home.get("routineShares", []):
            author, viewer, rid = grant["owner"], grant["viewer"], grant["rid"]
            if author in members and viewer in members:
                if viewer == uid:
                    shared[rid] = author
                if author == uid:
                    viewers.setdefault(rid, []).append(viewer)
        criteria = [{"owner": uid}]
        if shared:
            criteria.append({"_id": {"$in": list(shared)}})
        items = []
        for row in db.database.routines.find({"$or": criteria}):
            rid, author = row["_id"], row["owner"]
            if author == uid or shared.get(rid) == author:
                items.append(view(row, day, author == uid, members.get(author, ""), viewers.get(rid, [])))
        return {"items": items, "day": day.isoformat(), "homeId": home.get("_id", ""),
                "members": [m for m in home.get("members", []) if m["uid"] != uid]}

    @app.post("/routines")
    def create(data: Routine, uid=Depends(user), db=Depends(store)):
        coll = db.database.routines
        if coll.count_documents({"owner": uid}, limit=150) >= 150:
            raise HTTPException(413, "Limit 150 rutyn.")
        rid = str(uuid4())
        coll.insert_one(dict(_id=rid, owner=uid, revision=0, marks={}, data=data.model_dump(mode="json")))
        return {"id": rid}

    @app.put("/routines/{rid}")
    def edit(rid: str, form: Edit, uid=Depends(user), db=Depends(store)):
        row = current(db, rid, uid, form.revision)
        day = today().isoformat()
        marks = row["marks"]
        if day in marks:
            # Pausing and resuming do not erase today's completed work.
            slots = form.data.model_copy(update={"paused": False}).slots(date.fromisoformat(day))
            marks[day] = [s for s in marks[day] if s in slots]
        return committed(db.database.routines.update_one(own(rid, uid, form.revision),
                         {"$set": {"data": form.data.model_dump(mode="json"), "marks": marks},
                          "$inc": {"revision": 1}}).matched_count)

    @app.put("/routines/{rid}/check")
    def check(rid: str, form: Check, uid=Depends(user), db=Depends(store)):
        row = current(db, rid, uid, form.revision)
        day = today()
        if form.day != day or form.slot not in Routine.model_validate(row["data"]).slots(day):
            raise HTTPException(409, "Zmieniony termin.")
        key = day.isoformat()
        # Keep at most the last seven calendar days on each write.
        marks = {d: values for d, values in row["marks"].items()
                 if (day - timedelta(days=6)).isoformat() <= d <= key}
        done = set(marks.get(key, []))
        if form.done:
            done.add(form.slot)
        else:
            done.discard(form.slot)
        marks[key] = sorted(done)
        return committed(db.database.routines.update_one(own(rid, uid, form.revision),
                         {"$set": {"marks": marks}, "$inc": {"revision": 1}}).matched_count)

    @app.put("/routines/{rid}/share")
    def share(rid: str, form: Share, uid=Depends(user), db=Depends(store)):
        current(db, rid, uid, form.revision)
        if form.viewer == uid:
            raise HTTPException(400, "Wybierz domownika.")
        grant = dict(rid=rid, owner=uid, viewer=form.viewer)
        criteria = {"_id": form.homeId, "members.uid": {"$all": [uid, form.viewer]}}
        operation = "$addToSet" if form.allow else "$pull"
        if not db.update_one(criteria, {operation: {"routineShares": grant}}).matched_count:
            raise HTTPException(403, "Wybierz osobę z tego samego domu.")
        return {"ok": True}

    @app.delete("/routines/{rid}")
    def delete(rid: str, revision: int = Query(ge=0), uid=Depends(user), db=Depends(store)):
        current(db, rid, uid, revision)
        committed(db.database.routines.delete_one(own(rid, uid, revision)).deleted_count)
        db.update_one({"members.uid": uid}, {"$pull": {"routineShares": {"owner": uid, "rid": rid}}})
        return {"ok": True}
