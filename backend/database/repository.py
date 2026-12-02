"""All SQL for projects/tasks lives here."""
import json
import uuid
from datetime import datetime, timezone

from database.db import connect


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_project(pid: str):
    with connect() as c:
        r = c.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    if not r:
        return None
    out = dict(r)
    out["payload"] = json.loads(out.pop("payload_json"))
    return out


def set_project_status(pid: str, status: str) -> None:
    with connect() as c:
        c.execute("UPDATE projects SET status=? WHERE id=?", (status, pid))


def set_output(pid: str, final_path=None, audio_report=None, error=None) -> None:
    with connect() as c:
        c.execute("""INSERT INTO project_outputs(project_id,final_path,audio_report,error_message,updated_at)
                     VALUES(?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET
                     final_path=excluded.final_path, audio_report=excluded.audio_report,
                     error_message=excluded.error_message, updated_at=excluded.updated_at""",
                  (pid, final_path, audio_report, error, now()))


def get_output(pid: str):
    with connect() as c:
        r = c.execute("SELECT * FROM project_outputs WHERE project_id=?", (pid,)).fetchone()
    return dict(r) if r else None


def create_task(pid: str, scene: int, provider: str, request: dict) -> str:
    """Insert a queued task. Raises sqlite3.IntegrityError if a live task already exists."""
    tid = "T-" + uuid.uuid4().hex[:10].upper()
    ts = now()
    with connect() as c:
        c.execute("""INSERT INTO generation_tasks(id,project_id,scene_number,provider,status,request_json,
                     created_at,updated_at) VALUES(?,?,?,?,'queued',?,?,?)""",
                  (tid, pid, scene, provider, json.dumps(request), ts, ts))
    return tid


def get_task(tid: str):
    with connect() as c:
        r = c.execute("SELECT * FROM generation_tasks WHERE id=?", (tid,)).fetchone()
    return dict(r) if r else None


def list_tasks(pid: str):
    with connect() as c:
        rows = c.execute("SELECT * FROM generation_tasks WHERE project_id=? ORDER BY scene_number, attempt",
                         (pid,)).fetchall()
    return [dict(r) for r in rows]


def update_task(tid: str, **fields) -> None:
    for k in ("request_json", "response_json"):
        if k in fields and not isinstance(fields[k], (str, type(None))):
            fields[k] = json.dumps(fields[k])
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE generation_tasks SET {cols} WHERE id=?", (*fields.values(), tid))


def reset_failed_task(tid: str) -> None:
    with connect() as c:
        c.execute("""UPDATE generation_tasks SET status='queued', attempt=attempt+1, provider_task_id=NULL,
                     error_message=NULL, response_json=NULL, local_path=NULL, completed_at=NULL, updated_at=?
                     WHERE id=? AND status='failed'""", (now(), tid))


def tasks_in_states(states):
    q = ",".join("?" * len(states))
    with connect() as c:
        rows = c.execute(f"SELECT * FROM generation_tasks WHERE status IN ({q})", tuple(states)).fetchall()
    return [dict(r) for r in rows]


def log_submission(task_id: str, provider: str, provider_task_id: str, credits) -> None:
    with connect() as c:
        c.execute("INSERT INTO provider_submissions(task_id,provider,provider_task_id,credits,submitted_at) "
                  "VALUES(?,?,?,?,?)", (task_id, provider, provider_task_id, credits, now()))


def daily_usage(provider: str):
    """(jobs submitted, credits charged) to the provider today, UTC. Retries count; failures don't refund the count."""
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with connect() as c:
        r = c.execute("SELECT COUNT(*), COALESCE(SUM(credits),0) FROM provider_submissions "
                      "WHERE provider=? AND substr(submitted_at,1,10)=?", (provider, day)).fetchone()
    return r[0], r[1]
