"""Single-process ASGI service for the free, isolated Dom pod ręką deployment."""
import asyncio
import hashlib
import os
import secrets
import time
import uuid
from collections import defaultdict
from pathlib import Path
from functools import lru_cache
from threading import local
from urllib.parse import unquote_plus, urlsplit

import cachecontrol
import requests
from fastapi import (BackgroundTasks, Depends, FastAPI, Header, HTTPException,
                     Request, WebSocket, WebSocketDisconnect)
from fastapi.responses import FileResponse, JSONResponse
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.id_token import verify_firebase_token
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from starlette.concurrency import run_in_threadpool

from models import Device, House, Join, Nick, Save
import medicines
import routines

PROJECT = "dom-pod-reka-a6e544"
ATLAS_HOST = "cluster0.dt9szhs.mongodb.net"
_thread = local()


def verify(header: str):
    try:
        if not header.startswith("Bearer ") or len(header) > 8192:
            raise ValueError()
        if not hasattr(_thread, "request"):
            _thread.request = GoogleRequest(session=cachecontrol.CacheControl(requests.Session()))
        claims = verify_firebase_token(header[7:], _thread.request, audience=PROJECT)
        if claims.get("iss") != f"https://securetoken.google.com/{PROJECT}" or not claims.get("sub"):
            raise ValueError()
        return claims
    except Exception:
        raise HTTPException(401, "Zaloguj się ponownie.") from None


def user(authorization: str = Header(default="")):
    return verify(authorization)["sub"]


def atlas_password():
    # A raw password avoids URI escaping. The user, host and database are fixed.
    password = os.environ.get("DOM_MONGO_PASSWORD")
    if password:
        return password
    raw = os.environ.get("DOM_MONGO_URI", "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1].strip()

    def reject(field):
        # Never include the URI, parser exception, or client credentials in logs.
        print("Atlas configuration rejected:", field, flush=True)
        raise HTTPException(503, "Brak konfiguracji oddzielnego klastra.") from None

    try:
        parts = urlsplit(raw)
    except ValueError:
        reject("syntax")
    if parts.scheme != "mongodb+srv" or parts.fragment:
        reject("URI format")
    if (os.environ.get("DOM_ATLAS_HOST", ATLAS_HOST).strip().lower() != ATLAS_HOST
            or parts.netloc.rsplit("@", 1)[-1].lower() != ATLAS_HOST):
        reject("cluster")
    if parts.username != "dom_api":
        reject("user")
    if parts.path not in ("", "/", "/dom_db", "/dom_db/"):
        reject("database")
    if not parts.password:
        reject("missing password")
    return unquote_plus(parts.password)


@lru_cache
def store():
    # Atlas may append options to a copied connection string. Never pass these
    # options to the driver. Set the destination, user and transport here.
    password = atlas_password()
    client = MongoClient(f"mongodb+srv://{ATLAS_HOST}/dom_db", username="dom_api", password=password,
                         tls=True, authSource="admin", serverSelectionTimeoutMS=6000,
                         connectTimeoutMS=6000, maxPoolSize=10, appname="DomPodReka")
    homes = client["dom_db"]["homes"]
    homes.create_index("members.uid", unique=True)
    homes.create_index("invite", unique=True, sparse=True)
    homes.database.medicines.create_index("owner")
    homes.database.routines.create_index("owner")
    return homes


def public(doc):
    return {"homeId": doc["_id"], **{k: doc[k] for k in ("owner", "members", "revision", "data")}}


def digest(code):
    return hashlib.sha256(code.strip().encode()).hexdigest()


def push(devices):
    # Optional data-only FCM signal. Never send shopping or billing data in a push.
    path = os.getenv("DOM_FCM_FILE")
    if not path or not devices:
        return
    import firebase_admin
    from firebase_admin import credentials, messaging
    try:
        try:
            client = firebase_admin.get_app()
        except ValueError:
            cred = credentials.Certificate(path)
            if cred.project_id != PROJECT:
                return
            client = firebase_admin.initialize_app(cred)
        tokens = [d["token"] for d in devices]
        messaging.send_each_for_multicast(messaging.MulticastMessage(
            tokens=tokens, data={"action": "refresh"}), app=client)
    except Exception:
        # A failed signal must never make a committed write appear failed.
        print("FCM refresh unavailable")


def create_app():
    watchers = defaultdict(set)
    app = FastAPI(title="Dom pod ręką", docs_url=None, redoc_url=None, openapi_url=None)
    medicines.register(app, user, store)
    routines.register(app, user, store)

    @app.delete("/account/private")
    def delete_private(uid=Depends(user), db=Depends(store)):
        # Account deletion includes data created by older clients. Leaving a home
        # or deleting a single routine never calls this endpoint.
        db.database.routines.delete_many({"owner": uid})
        db.database.medicines.delete_many({"owner": uid})
        db.update_one({"members.uid": uid}, {"$pull": {
            "routineShares": {"owner": uid}, "medicineShares": {"owner": uid}}})
        return {"ok": True}

    @app.exception_handler(PyMongoError)
    async def unavailable(request: Request, exc):
        detail = str(exc).casefold()
        category = ("authentication" if "bad auth" in detail or "authentication failed" in detail
                    else "permissions" if "not authorized" in detail or "not allowed" in detail
                    else "connection")
        print("Atlas unavailable:", type(exc).__name__, getattr(exc, "code", None), category, flush=True)
        return JSONResponse({"detail": "Baza jest chwilowo niedostępna."}, 503)

    @app.middleware("http")
    async def limit(request, call_next):
        if request.method in ("PUT","POST","PATCH"):
            size = request.headers.get("content-length", "")
            if not size.isdigit() or int(size) > 2_000_000:
                return JSONResponse({"detail": "Zbyt dużo danych."}, 413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    def signal(doc, tasks):
        for trigger in tuple(watchers.get(doc["_id"], ())):
            trigger.set()
        if doc.get("devices"):
            tasks.add_task(push, doc["devices"])

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "dom-pod-reka"}

    @app.get("/privacy")
    def privacy():
        return FileResponse(Path(__file__).parent / "docs" / "privacy.html", media_type="text/html")

    @app.get("/ready")
    def ready(db=Depends(store)):
        db.database.command("ping")
        return {"status": "ok"}

    @app.get("/home")
    def read(uid=Depends(user), db=Depends(store)):
        doc = db.find_one({"members.uid": uid})
        if not doc:
            raise HTTPException(404, "Brak domu.")
        return public(doc)

    @app.post("/home")
    def create(form: Nick, uid=Depends(user), db=Depends(store)):
        doc = dict(_id=str(uuid.uuid4()), owner=uid, revision=0,
                   members=[dict(uid=uid, name=form.name)], data=House().model_dump())
        try:
            db.insert_one(doc)
        except DuplicateKeyError:
            raise HTTPException(409, "Masz już dom.") from None
        return public(doc)

    @app.put("/home")
    async def save(form: Save, tasks: BackgroundTasks, uid=Depends(user), db=Depends(store)):
        # One conditional write covers the complete household snapshot.
        def update():
            selector = {"_id": form.homeId, "members.uid": uid, "revision": form.revision}
            old = db.find_one(selector, {"data.changes": 1, "members": 1})
            if not old:
                raise HTTPException(409, "Odśwież dom.")
            nickname = next(m["name"] for m in old["members"] if m["uid"] == uid)
            previous = {row["id"]: row for row in old["data"]["changes"]}
            data = form.data.model_dump(mode="json", exclude_none=True)
            for row in data["changes"]:
                if previous.get(row["id"]) != row:
                    row["author"] = nickname
            return db.find_one_and_update(selector,
                {"$set": {"data": data}, "$inc": {"revision": 1}}, return_document=ReturnDocument.AFTER)
        doc = await run_in_threadpool(update)
        if not doc:
            raise HTTPException(409, "Odśwież dom.")
        signal(doc, tasks)
        return public(doc)

    @app.post("/invite")
    def invite(uid=Depends(user), db=Depends(store)):
        code = secrets.token_urlsafe(15)
        result = db.update_one({"owner": uid}, {"$set": {"invite": digest(code),
                                "expires": int(time.time()) + 3600}})
        if not result.matched_count:
            raise HTTPException(403, "Tylko właściciel może zapraszać.")
        return {"code": code}

    @app.post("/join")
    async def join(form: Join, tasks: BackgroundTasks, uid=Depends(user), db=Depends(store)):
        try:
            doc = await run_in_threadpool(db.find_one_and_update,
                {"invite": digest(form.code), "expires": {"$gt": time.time()},
                 "members.uid": {"$ne": uid}, "members.9": {"$exists": False}},
                {"$push": {"members": dict(uid=uid, name=form.name)},
                 "$unset": {"invite": "", "expires": ""}, "$inc": {"revision": 1}},
                return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            raise HTTPException(409, "Masz już dom.") from None
        if not doc:
            raise HTTPException(400, "Kod jest nieważny lub dom jest pełny.")
        signal(doc, tasks)
        return public(doc)

    @app.post("/device")
    def register(form: Device, uid=Depends(user), db=Depends(store)):
        if not os.getenv("DOM_FCM_FILE"):
            return {"enabled": False}
        db.update_one({"members.uid": uid}, {"$pull": {"devices": {"token": form.token}}})
        db.update_one({"members.uid": uid}, {"$push": {"devices": {
            "$each": [{"uid": uid, "token": form.token}], "$slice": -30}}})
        return {"enabled": True}

    @app.delete("/members/{target}")
    async def remove(target: str, tasks: BackgroundTasks, uid=Depends(user), db=Depends(store)):
        if uid == target:
            raise HTTPException(400, "Użyj opcji opuszczenia domu.")
        doc = await run_in_threadpool(db.find_one_and_update,
            {"owner": uid, "members.uid": target}, {"$pull": {"members": {"uid": target},
            "devices": {"uid": target}, "medicineShares": {"$or": [{"owner": target}, {"viewer": target}]},
            "routineShares": {"$or": [{"owner": target}, {"viewer": target}]}},
            "$inc": {"revision": 1},
            "$unset": {"invite": "", "expires": ""}}, return_document=ReturnDocument.AFTER)
        if not doc:
            raise HTTPException(403, "Brak dostępu.")
        signal(doc, tasks)
        return {"ok": True}

    @app.delete("/membership")
    async def leave(tasks: BackgroundTasks, uid=Depends(user), db=Depends(store)):
        def operation():
            doc = db.find_one({"members.uid": uid})
            if not doc:
                return None
            query = {"_id": doc["_id"], "revision": doc["revision"], "members.uid": uid}
            remaining = [m for m in doc["members"] if m["uid"] != uid]
            if not remaining:
                if db.delete_one(query).deleted_count:
                    return {**doc, "devices": []}
            else:
                changes = {"$set": {"owner": remaining[0]["uid"] if doc["owner"] == uid else doc["owner"],
                                    "members": remaining},
                           "$pull": {"devices": {"uid": uid},
                                     "medicineShares": {"$or": [{"owner": uid}, {"viewer": uid}]},
                                     "routineShares": {"$or": [{"owner": uid}, {"viewer": uid}]}},
                           "$inc": {"revision": 1},
                           "$unset": {"invite": "", "expires": ""}}
                after = db.find_one_and_update(query, changes, return_document=ReturnDocument.AFTER)
                if after:
                    return after
            raise HTTPException(409, "Odśwież dom.")
        doc = await run_in_threadpool(operation)
        if doc:
            signal(doc, tasks)
        return {"ok": True}

    @app.websocket("/live")
    async def live(ws: WebSocket):
        try:
            claims = await run_in_threadpool(verify, ws.headers.get("authorization", ""))
            db = app.dependency_overrides.get(store, store)
            homes = await run_in_threadpool(db)
            query = {"members.uid": claims["sub"]}
            doc = await run_in_threadpool(homes.find_one, query, {"_id": 1})
            if not doc:
                raise HTTPException(403)
        except (HTTPException, PyMongoError):
            await ws.close(code=1008)
            return
        await ws.accept()
        key = doc["_id"]
        trigger = asyncio.Event()
        watchers[key].add(trigger)
        try:
            await ws.send_text("refresh")
            while time.time() < claims["exp"]:
                try:
                    await asyncio.wait_for(trigger.wait(), timeout=45)
                except asyncio.TimeoutError:
                    await ws.send_text("ping")
                    continue
                trigger.clear()
                await ws.send_text("refresh")
                if not await run_in_threadpool(homes.find_one, {**query, "_id":key}, {"_id":1}):
                    break
            await ws.close()
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
        finally:
            watchers[key].discard(trigger)
            if not watchers[key]:
                watchers.pop(key, None)
    return app


app = create_app()
