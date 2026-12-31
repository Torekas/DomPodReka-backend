"""Private, account-scoped inventory. Never serialize it in /home or notifications."""
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Query
from pydantic import Field, StrictBool, model_validator

from models import Form, Title

Clock = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
Version = Annotated[int, Field(ge=0, le=2**53)]


def today():
    return datetime.now(ZoneInfo("Europe/Warsaw")).date()


class Medicine(Form):
    name: Title
    quantity: str = Field(default="", max_length=40)
    expiry: date | Literal[""] = ""
    note: str = Field(default="", max_length=500)
    dose: str = Field(default="", max_length=80)
    times: list[Clock] = Field(default_factory=list, max_length=12)
    weekdays: list[Annotated[int, Field(ge=1, le=7)]] = Field(default_factory=list, max_length=7)
    start: date | Literal[""] = ""
    end: date | Literal[""] = ""

    @model_validator(mode="after")
    def validate_plan(self):
        if self.times:
            if not self.start or not self.weekdays or (self.end and self.end < self.start):
                raise ValueError("Invalid plan")
            if len(set(self.times)) != len(self.times) or len(set(self.weekdays)) != len(self.weekdays):
                raise ValueError("Duplicate schedule entry")
            self.times.sort()
        elif self.start or self.end or self.weekdays or self.dose:
            raise ValueError("Missing times")
        return self

    def planned(self, day):
        return bool(self.times and self.start <= day and (not self.end or day <= self.end)
                    and day.isoweekday() in self.weekdays)


class Change(Form):
    revision: Version
    data: Medicine


class Mark(Form):
    revision: Version
    day: date
    time: Clock
    taken: StrictBool


class Share(Form):
    homeId: str = Field(min_length=1, max_length=64)
    viewer: str = Field(min_length=1, max_length=128)
    allow: StrictBool
    revision: Version


def register(app, user, store):
    def mine(mid, uid, version=None):
        selector = {"_id": mid, "owner": uid}
        if version is not None:
            selector["revision"] = version
        return selector

    def current(db, mid, uid, version):
        row = db.database.medicines.find_one(mine(mid, uid))
        if not row:
            raise HTTPException(404, "Brak leku.")
        if row["revision"] != version:
            raise HTTPException(409, "Odśwież apteczkę.")
        return row

    def committed(changed):
        if not changed:
            raise HTTPException(409, "Odśwież apteczkę.")
        return {"ok": True}

    @app.get("/medicines")
    def cabinet(uid=Depends(user), db=Depends(store)):
        day = today().isoformat()
        home = db.find_one({"members.uid": uid}, {"members": 1, "medicineShares": 1}) or {}
        members = {m["uid"]: m["name"] for m in home.get("members", [])}
        grants = [g for g in home.get("medicineShares", [])
                  if g["owner"] in members and g["viewer"] in members]
        shared = {g["mid"]: g["owner"] for g in grants if g["viewer"] == uid}
        output = []
        criteria = [{"owner": uid}]
        if shared:
            criteria.append({"_id": {"$in": list(shared)}})
        for row in db.database.medicines.find({"$or": criteria}):
            mid, owner = row["_id"], row["owner"]
            own = owner == uid
            if not own and shared.get(mid) != owner:
                continue
            data = row["data"].copy()
            if not own:
                data["note"] = ""
            viewers = [g["viewer"] for g in grants if g["mid"] == mid and g["owner"] == uid] if own else []
            output.append(dict(**data, id=mid, mine=own, ownerName=members.get(owner, ""),
                               viewers=viewers, revision=row["revision"],
                               taken=row["taken"] if row["day"] == day else []))
        return {"items": output, "day": day, "homeId": home.get("_id", ""),
                "members": [m for m in home.get("members", []) if m["uid"] != uid]}

    @app.post("/medicines")
    def create(data: Medicine, uid=Depends(user), db=Depends(store)):
        meds = db.database.medicines
        if meds.count_documents({"owner": uid}, limit=150) >= 150:
            raise HTTPException(413, "Limit 150 leków.")
        mid = str(uuid4())
        meds.insert_one(dict(_id=mid, owner=uid, revision=0, day="", taken=[],
                             data=data.model_dump(mode="json")))
        return {"id": mid}

    @app.put("/medicines/{mid}")
    def edit(mid: str, form: Change, uid=Depends(user), db=Depends(store)):
        row = current(db, mid, uid, form.revision)
        day = today()
        # A recorded slot must not disappear or be re-labelled as a different drug or dose.
        if row["day"] == day.isoformat() and row["taken"]:
            if (not form.data.planned(day) or not set(row["taken"]).issubset(form.data.times)
                    or any(row["data"][k] != getattr(form.data, k) for k in ("name", "dose"))):
                raise HTTPException(412, "Nie zmieniaj zapisanej dawki.")
        return committed(db.database.medicines.update_one(mine(mid, uid, form.revision),
                         {"$set": {"data": form.data.model_dump(mode="json")}, "$inc": {"revision": 1}}).matched_count)

    @app.put("/medicines/{mid}/dose")
    def mark(mid: str, form: Mark, uid=Depends(user), db=Depends(store)):
        row = current(db, mid, uid, form.revision)
        plan = Medicine.model_validate(row["data"])
        if form.day != today() or not plan.planned(form.day) or form.time not in plan.times:
            raise HTTPException(409, "Termin uległ zmianie.")
        day = form.day.isoformat()
        taken = set(row["taken"] if row["day"] == day else [])
        if form.taken:
            taken.add(form.time)
        else:
            taken.discard(form.time)
        return committed(db.database.medicines.update_one(mine(mid, uid, form.revision),
                         {"$set": {"day": day, "taken": sorted(taken)}, "$inc": {"revision": 1}}).matched_count)

    @app.put("/medicines/{mid}/share")
    def share(mid: str, form: Share, uid=Depends(user), db=Depends(store)):
        current(db, mid, uid, form.revision)
        if form.viewer == uid:
            raise HTTPException(400, "Wybierz domownika.")
        grant = dict(mid=mid, owner=uid, viewer=form.viewer)
        # Membership and permission changes on the same document are atomic.
        criteria = {"_id": form.homeId, "members.uid": {"$all": [uid, form.viewer]}}
        operation = "$addToSet" if form.allow else "$pull"
        if not db.update_one(criteria, {operation: {"medicineShares": grant}}).matched_count:
            raise HTTPException(403, "Wybierz osobę z tego samego domu.")
        return {"ok": True}

    @app.delete("/medicines/{mid}")
    def delete(mid: str, revision: int = Query(ge=0), uid=Depends(user), db=Depends(store)):
        current(db, mid, uid, revision)
        committed(db.database.medicines.delete_one(mine(mid, uid, revision)).deleted_count)
        db.update_one({"members.uid": uid}, {"$pull": {"medicineShares": {"owner": uid, "mid": mid}}})
        return {"ok": True}

    @app.delete("/medicines")
    def erase(uid=Depends(user), db=Depends(store)):
        db.database.medicines.delete_many({"owner": uid})
        db.update_one({"members.uid": uid}, {"$pull": {"medicineShares": {"owner": uid}}})
        return {"ok": True}
