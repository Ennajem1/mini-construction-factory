"""SQLite connection and additive, idempotent schema migrations.

Existing `projects` rows/columns are never altered or removed; new data lives in new tables.
"""
import sqlite3
from pathlib import Path

from utils.config import settings

MIGRATIONS = [
    (1, """CREATE TABLE IF NOT EXISTS projects (
      id TEXT PRIMARY KEY, title TEXT NOT NULL, concept TEXT NOT NULL,
      target_duration INTEGER NOT NULL, status TEXT NOT NULL,
      payload_json TEXT NOT NULL, created_at TEXT NOT NULL)"""),
    (2, """CREATE TABLE IF NOT EXISTS generation_tasks (
      id TEXT PRIMARY KEY,
      project_id TEXT NOT NULL REFERENCES projects(id),
      scene_number INTEGER NOT NULL,
      provider TEXT NOT NULL,
      provider_task_id TEXT,
      status TEXT NOT NULL,
      attempt INTEGER NOT NULL DEFAULT 1,
      request_json TEXT,
      response_json TEXT,
      local_path TEXT,
      error_message TEXT,
      estimated_cost INTEGER,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      completed_at TEXT)"""),
    # DB-level duplicate prevention: one live (non-failed) task per project scene.
    (3, """CREATE UNIQUE INDEX IF NOT EXISTS ux_task_live_scene
           ON generation_tasks(project_id, scene_number) WHERE status != 'failed'"""),
    (4, "CREATE INDEX IF NOT EXISTS ix_task_project ON generation_tasks(project_id)"),
    (5, """CREATE TABLE IF NOT EXISTS project_outputs (
      project_id TEXT PRIMARY KEY REFERENCES projects(id),
      final_path TEXT, audio_report TEXT, error_message TEXT, updated_at TEXT NOT NULL)"""),
    (6, """CREATE TABLE IF NOT EXISTS provider_submissions (
      id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, provider TEXT NOT NULL,
      provider_task_id TEXT, credits INTEGER, submitted_at TEXT NOT NULL)"""),
    (7, "ALTER TABLE generation_tasks ADD COLUMN actual_cost INTEGER"),
]


def connect() -> sqlite3.Connection:
    c = sqlite3.connect(settings.database_path, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init_db() -> None:
    Path(settings.database_path).parent.mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY)")
        done = {r[0] for r in c.execute("SELECT version FROM schema_version")}
        for version, sql in MIGRATIONS:
            if version not in done:
                c.execute(sql)
                c.execute("INSERT INTO schema_version VALUES (?)", (version,))
