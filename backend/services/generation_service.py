"""Orchestrates: validate -> create tasks -> submit -> poll -> download -> (auto) assemble."""
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from database import repository as repo
from providers import get_provider
from providers.base import (AuthError, GenerationRequest, InsufficientCredits, ProviderError)
from services import task_manager as tm
from services import video_editor
from services.video_downloader import download_clip
from utils.config import settings
from utils.logging import get_logger

log = get_logger("generation")
_pool = ThreadPoolExecutor(max_workers=settings.max_concurrent_jobs, thread_name_prefix="gen")
_assemble_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="asm")
_submit_lock = threading.Lock()      # makes the daily-cap check + submit atomic
_final_lock = threading.Lock()
MAX_PROMPT_CHARS = 2500              # smallest style.prompt limit across Magic Hour models (kling-3.0 / veo3.1)
IMAGE_KEYS = ("image", "image_path", "image_url", "reference_image")


class ValidationFailed(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


class Conflict(Exception):
    pass


# ---------- paths -------------------------------------------------------------------
def project_dir(pid: str) -> Path:
    return settings.output_dir / pid


def clip_path(pid: str, scene: int) -> Path:
    return project_dir(pid) / "clips" / f"scene_{scene:02d}.mp4"


def final_path(pid: str) -> Path:
    return project_dir(pid) / "final" / f"{pid}_final.mp4"


# ---------- prompts / validation -----------------------------------------------------
def _read(name: str) -> str:
    p = settings.prompts_dir / name
    return p.read_text(encoding="utf-8").strip() if p.is_file() else ""


def build_prompt(scene: dict, total: int) -> str:
    extra = ""
    for k, label in (("camera", "Camera"), ("motion", "Motion"), ("details", "Details")):
        if scene.get(k):
            extra += f"{label}: {scene[k]}\n"
    tpl = _read("scene-template.txt") or "Scene {scene} of {total}. {action}\n{extra}"
    scene_part = tpl.format(scene=scene["scene"], total=total, duration=scene["duration"],
                            action=str(scene["action"]).strip(), extra=extra)
    return f"{scene_part.strip()}\n\n{_read('master-visual.txt')}".strip()


def image_ref(scene: dict):
    for k in IMAGE_KEYS:
        if scene.get(k):
            return str(scene[k])
    return None


def validate_project(project: dict, provider) -> list[GenerationRequest]:
    """Returns one GenerationRequest per scene (image_ref still raw) or raises ValidationFailed."""
    scenes = project["payload"]["scenes"]
    problems, reqs, seen = [], [], set()
    for i, s in enumerate(scenes, 1):
        n = s.get("scene")
        if not isinstance(n, int) or n < 1:
            problems.append(f"scenes[{i - 1}]: 'scene' must be a positive integer")
            continue
        if n in seen:
            problems.append(f"scene {n}: duplicate scene number")
        seen.add(n)
        if not str(s.get("action", "")).strip():
            problems.append(f"scene {n}: 'action' is required")
        d = s.get("duration")
        if not isinstance(d, int) or not 1 <= d <= 60:
            problems.append(f"scene {n}: 'duration' must be an integer 1-60 seconds")
        ref = image_ref(s)
        if ref is None:
            if provider.requires_reference_images:
                problems.append(f"scene {n}: a reference image is required for image-to-video "
                                f"(add one of {list(IMAGE_KEYS)}: an https URL or a file under the inputs directory)")
        else:
            try:
                provider.validate_image_ref(ref, settings.input_dir)
            except ProviderError as e:
                problems.append(f"scene {n}: {e}")
        if problems and problems[-1].startswith(f"scene {n}"):
            continue
        try:
            prompt = build_prompt(s, len(scenes))
        except (KeyError, IndexError, ValueError) as e:
            problems.append(f"scene {n}: prompt template error {e}")
            continue
        if len(prompt) > MAX_PROMPT_CHARS:
            problems.append(f"scene {n}: prompt is {len(prompt)} chars (limit {MAX_PROMPT_CHARS}); shorten the action text")
        reqs.append(GenerationRequest(n, prompt, ref, d, name=f"{project['id']}-scene-{n}"))
    if problems:
        raise ValidationFailed(problems)
    return sorted(reqs, key=lambda r: r.scene_number)


# ---------- public operations ---------------------------------------------------------
def start_generation(pid: str) -> dict:
    project = repo.get_project(pid)
    provider = get_provider()
    if project["status"] not in ("queued",):
        raise Conflict(f"project is '{project['status']}'; only 'queued' projects can be generated "
                       "(POST /projects/{pid}/queue first, or use /retry for failed scenes)")
    reqs = validate_project(project, provider)
    try:
        ids = []
        for r in reqs:
            ids.append(repo.create_task(pid, r.scene_number, provider.name,
                                        {"prompt": r.prompt, "image_ref": r.image_ref, "duration_s": r.duration_s}))
    except sqlite3.IntegrityError:
        raise Conflict("generation tasks already exist for this project; use /retry for failed scenes")
    repo.set_project_status(pid, "generating")
    for t in ids:
        _pool.submit(_run_task, t)
    total = sum(r.duration_s for r in reqs)
    warn = [] if abs(total - project["target_duration"]) <= 5 else \
        [f"scene durations total {total}s but target_duration is {project['target_duration']}s"]
    return {"project_id": pid, "provider": provider.name, "tasks": ids, "total_seconds": total, "warnings": warn}


def retry_failed(pid: str) -> dict:
    project = repo.get_project(pid)
    tasks = repo.list_tasks(pid)
    if any(t["status"] in tm.TASK_ACTIVE for t in tasks):
        raise Conflict("generation is still in progress")
    failed = [t for t in tasks if t["status"] == "failed"]
    if not failed:
        raise Conflict("no failed tasks to retry")
    provider = get_provider()
    validate_project(project, provider)   # re-check inputs (images may have been fixed)
    for t in failed:
        repo.reset_failed_task(t["id"])
    repo.set_project_status(pid, "generating")
    for t in failed:
        _pool.submit(_run_task, t["id"])
    return {"project_id": pid, "retrying": [t["id"] for t in failed]}


def start_assembly(pid: str) -> dict:
    project = repo.get_project(pid)
    if project["status"] not in ("completed", "failed", "awaiting_review"):
        raise Conflict(f"project is '{project['status']}'; assembly needs all clips completed")
    latest = _latest_by_scene(repo.list_tasks(pid))
    if not latest or any(t["status"] != "completed" for t in latest):
        raise Conflict("all scene clips must be completed before assembling")
    repo.set_project_status(pid, "assembling")
    _assemble_pool.submit(_assemble_job, pid)
    return {"project_id": pid, "status": "assembling"}


def provider_check() -> dict:
    p = get_provider()
    return {"provider": p.name, **p.check_connection()}


# ---------- workers ---------------------------------------------------------------------
def _latest_by_scene(tasks):
    d = {}
    for t in tasks:
        d[t["scene_number"]] = t
    return [d[k] for k in sorted(d)]


def _set_task(tid: str, new: str, **fields):
    t = repo.get_task(tid)
    if t["status"] != new:
        tm.check_task(t["status"], new)
    done = {"completed_at": repo.now()} if new in ("completed", "failed") else {}
    repo.update_task(tid, status=new, **done, **fields)


def _fail(tid: str, msg: str):
    log.error("task %s failed: %s", tid, msg)
    _set_task(tid, "failed", error_message=msg[:1000])


def _run_task(tid: str):
    t = None
    try:
        t = repo.get_task(tid)
        if t["status"] not in tm.TASK_ACTIVE:   # e.g. failed fast because a sibling hit an auth/credit error
            t = None
            return
        provider = get_provider(t["provider"])
        if not t["provider_task_id"]:
            _submit(t, provider)
            t = repo.get_task(tid)
        _poll_and_download(t, provider)
    except (AuthError, InsufficientCredits) as e:
        _fail(tid, str(e))
        _fail_queued_siblings(t["project_id"], f"aborted: {e}")
    except ProviderError as e:
        _fail(tid, str(e))
    except Exception as e:  # never let a worker die silently
        log.exception("unexpected error in task %s", tid)
        try:
            _fail(tid, f"internal error: {type(e).__name__}: {e}")
        except Exception:
            pass
    finally:
        if t:
            _finalize_project(t["project_id"])


def _fail_queued_siblings(pid: str, msg: str):
    for s in repo.list_tasks(pid):
        if s["status"] == "queued" and not s["provider_task_id"]:
            _fail(s["id"], msg)


def _submit(t: dict, provider):
    req_json = json.loads(t["request_json"])
    image = req_json["image_ref"]
    ref = provider.prepare_image(image, settings.input_dir) if image else None
    with _submit_lock:
        jobs, credits = repo.daily_usage(provider.name)
        if settings.daily_max_tasks and jobs >= settings.daily_max_tasks:
            raise ProviderError(f"daily task limit reached ({jobs}/{settings.daily_max_tasks}); retry tomorrow or raise DAILY_MAX_TASKS")
        if settings.daily_max_credits and credits >= settings.daily_max_credits:
            raise ProviderError(f"daily credit limit reached ({credits}/{settings.daily_max_credits}); retry tomorrow")
        req = GenerationRequest(t["scene_number"], req_json["prompt"], ref, req_json["duration_s"],
                                name=f"{t['project_id']}-scene-{t['scene_number']}")
        # Idempotency-Key = task id + attempt: a crash/retry of the same attempt can never double-charge
        res = provider.submit(req, f"{t['id']}-{t['attempt']}")
        repo.log_submission(t["id"], provider.name, res.provider_task_id, res.estimated_cost)
    _set_task(t["id"], "generating", provider_task_id=res.provider_task_id,
              estimated_cost=res.estimated_cost, response_json=res.raw)
    log.info("task %s submitted to %s as %s", t["id"], provider.name, res.provider_task_id)


def _poll_and_download(t: dict, provider):
    tid, ptid = t["id"], t["provider_task_id"]
    deadline = time.time() + settings.job_timeout_s
    while True:
        st = _poll_once(provider, ptid)
        if (st.raw or {}).get("credits_charged") is not None:   # final charge (or refund) as reported by provider
            repo.update_task(tid, actual_cost=st.raw["credits_charged"])
        cur = repo.get_task(tid)["status"]
        if st.state == "processing" and cur == "generating":
            _set_task(tid, "processing")
        if st.state == "failed":
            raise ProviderError(st.error or "provider reported failure")
        if st.state == "canceled":
            raise ProviderError("job was canceled at the provider")
        if st.state == "completed":
            break
        if time.time() > deadline:
            raise ProviderError(f"timed out after {settings.job_timeout_s}s waiting for provider")
        time.sleep(settings.poll_interval_s)
    dest = clip_path(t["project_id"], t["scene_number"])
    meta = download_clip(provider, st, dest, refresh=lambda: _poll_once(provider, ptid))
    _set_task(tid, "completed", local_path=str(dest), response_json={**(st.raw or {}), "clip": meta})


def _poll_once(provider, ptid):
    """Transient provider errors are already retried inside the provider; extra patience for flaky polls."""
    for i in range(3):
        try:
            return provider.get_status(ptid)
        except ProviderError as e:
            if not e.retryable or i == 2:
                raise
            time.sleep(settings.poll_interval_s)


def _finalize_project(pid: str):
    with _final_lock:
        tasks = _latest_by_scene(repo.list_tasks(pid))
        if any(t["status"] in tm.TASK_ACTIVE for t in tasks):
            return
        if tasks and all(t["status"] == "completed" for t in tasks):
            repo.set_project_status(pid, "completed")
            if settings.auto_assemble:
                repo.set_project_status(pid, "assembling")
                _assemble_pool.submit(_assemble_job, pid)
        elif any(t["status"] == "failed" for t in tasks):
            repo.set_project_status(pid, "failed")


def _assemble_job(pid: str):
    try:
        tasks = _latest_by_scene(repo.list_tasks(pid))
        clips = [Path(t["local_path"]) for t in tasks]
        missing = [str(c) for c in clips if not c.is_file()]
        if missing:
            raise video_editor.AssemblyError(f"clip files missing on disk: {missing}")
        r = video_editor.assemble(clips, final_path(pid), settings.audio_dir)
        repo.set_output(pid, final_path=r["path"], audio_report=json.dumps(r["audio"]))
        repo.set_project_status(pid, "awaiting_review")
        log.info("project %s assembled: %s", pid, r)
    except Exception as e:
        log.exception("assembly failed for %s", pid)
        repo.set_output(pid, error=str(e)[:500])
        repo.set_project_status(pid, "failed")


def recover() -> None:
    """On startup: resume unfinished tasks (provider ids are persisted; submits are idempotent)."""
    for t in repo.tasks_in_states(tm.TASK_ACTIVE):
        log.info("recovering task %s (%s)", t["id"], t["status"])
        _pool.submit(_run_task, t["id"])
    from database.db import connect
    with connect() as c:
        stuck = [r[0] for r in c.execute("SELECT id FROM projects WHERE status='assembling'")]
    for pid in stuck:
        _assemble_pool.submit(_assemble_job, pid)
