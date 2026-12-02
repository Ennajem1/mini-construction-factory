import json, uuid
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from database.db import connect, init_db
from database import repository as repo
from providers.base import ProviderError
from services import generation_service as gen
from utils.config import settings
from utils.logging import get_logger

log = get_logger("app")
init_db()
app = FastAPI(title="Mini Construction Content Factory API", version="0.2.0")


@app.on_event("startup")
def _startup():
    gen.recover()


class ProjectIn(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    concept: str = Field(min_length=10, max_length=2000)
    target_duration: int = Field(default=30, ge=20, le=60)
    scenes: list[dict] = Field(min_length=1, max_length=10)


# ---------------------------------------------------------------- existing endpoints
@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/projects")
def create_project(body: ProjectIn):
    pid = "MC-" + uuid.uuid4().hex[:8].upper()
    payload = body.model_dump()
    with connect() as c:
        c.execute("INSERT INTO projects VALUES (?,?,?,?,?,?,?)",
          (pid, body.title, body.concept, body.target_duration, "draft",
           json.dumps(payload), datetime.now(timezone.utc).isoformat()))
    return {"id": pid, "status": "draft", "project": payload}

@app.get("/projects")
def projects():
    with connect() as c:
        rows = c.execute("SELECT id,title,concept,target_duration,status,created_at FROM projects ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]

@app.get("/projects/{pid}")
def get_project(pid: str):
    with connect() as c:
        r = c.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    if not r: raise HTTPException(404, "Project not found")
    out = dict(r)
    out["payload"] = json.loads(out.pop("payload_json"))
    return out

@app.post("/projects/{pid}/queue")
def queue(pid: str):
    with connect() as c:
        r = c.execute("SELECT id,status FROM projects WHERE id=?", (pid,)).fetchone()
        if not r: raise HTTPException(404, "Project not found")
        if r["status"] in ("generating", "assembling"):   # don't clobber an in-flight pipeline
            raise HTTPException(409, f"project is '{r['status']}' and cannot be re-queued now")
        c.execute("UPDATE projects SET status='queued' WHERE id=?", (pid,))
    return {"id": pid, "status": "queued"}

@app.get("/queue")
def queue_list():
    with connect() as c:
        rows = c.execute("SELECT id,title,concept,target_duration,status,created_at FROM projects WHERE status='queued' ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- phase 2: generation
def _need(pid: str) -> dict:
    p = repo.get_project(pid)
    if not p:
        raise HTTPException(404, "Project not found")
    return p


def _task_out(t: dict) -> dict:
    t = dict(t)
    for k in ("request_json", "response_json"):
        v = t.pop(k, None)
        t[k.replace("_json", "")] = json.loads(v) if v else None
    return t


def _guard(fn, *a):
    try:
        return fn(*a)
    except gen.ValidationFailed as e:
        raise HTTPException(422, {"message": "project cannot be generated yet", "problems": e.problems})
    except gen.Conflict as e:
        raise HTTPException(409, str(e))
    except ProviderError as e:      # e.g. missing API key / unknown provider
        raise HTTPException(503, f"provider unavailable: {e}")
    except ValueError as e:
        raise HTTPException(503, str(e))


@app.get("/provider/check")
def provider_check():
    """Verifies provider credentials/connectivity without spending credits (Magic Hour: GET /v1/account)."""
    return _guard(gen.provider_check)


@app.post("/projects/{pid}/generate", status_code=202)
def generate(pid: str):
    _need(pid)
    return _guard(gen.start_generation, pid)


@app.get("/projects/{pid}/tasks")
def project_tasks(pid: str):
    _need(pid)
    return [_task_out(t) for t in repo.list_tasks(pid)]


@app.get("/tasks/{task_id}")
def get_task(task_id: str):
    t = repo.get_task(task_id)
    if not t:
        raise HTTPException(404, "Task not found")
    return _task_out(t)


@app.post("/projects/{pid}/retry", status_code=202)
def retry(pid: str):
    _need(pid)
    return _guard(gen.retry_failed, pid)


@app.post("/projects/{pid}/assemble", status_code=202)
def assemble(pid: str):
    _need(pid)
    return _guard(gen.start_assembly, pid)


@app.get("/projects/{pid}/output")
def output(pid: str, download: bool = False):
    p = _need(pid)
    o = repo.get_output(pid) or {}
    path = o.get("final_path")
    if download:
        if not path or not gen.Path(path).is_file():
            raise HTTPException(404, "final video not available yet")
        return FileResponse(path, media_type="video/mp4", filename=gen.Path(path).name)
    return {"project_id": pid, "status": p["status"], "final_path": path,
            "ready": bool(path and gen.Path(path).is_file()),
            "audio": json.loads(o["audio_report"]) if o.get("audio_report") else None,
            "error": o.get("error_message")}


@app.post("/projects/{pid}/approve")
def approve(pid: str):
    p = _need(pid)
    if p["status"] != "awaiting_review":
        raise HTTPException(409, f"project is '{p['status']}', not 'awaiting_review'")
    repo.set_project_status(pid, "approved")
    return {"id": pid, "status": "approved"}
