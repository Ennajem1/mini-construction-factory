# Mini Construction Content Factory — Local MVP

## Start
1. Copy `.env.example` to `.env`.
2. Add your Kling API key later; keep it private.
3. Run `docker compose up -d --build`.

## Local URLs
- API health: http://localhost:8000/health
- API docs: http://localhost:8000/docs
- n8n: http://localhost:5678

## Create a test project
In http://localhost:8000/docs, open POST /projects and use:

{
  "title": "Secret Underground Mini Pool",
  "concept": "Transform an empty miniature garden plot into a photorealistic underground luxury pool.",
  "target_duration": 30,
  "scenes": [
    {"scene":1,"duration":5,"action":"Reveal the empty site and mark the pool footprint."},
    {"scene":2,"duration":5,"action":"Excavate the miniature soil carefully."},
    {"scene":3,"duration":7,"action":"Build the pool shell and surrounding structure."},
    {"scene":4,"duration":7,"action":"Install stone finishes, glass and landscaping."},
    {"scene":5,"duration":8,"action":"Fill the pool and reveal the finished project."}
  ]
}

Then use POST /projects/{pid}/queue with the returned ID.

## Phase 2: video generation pipeline
Flow: `POST /projects` -> `POST /projects/{pid}/queue` -> `POST /projects/{pid}/generate`
-> clips are submitted (max `MAX_CONCURRENT_JOBS` at once), polled, downloaded and validated
-> auto-assembled (`AUTO_ASSEMBLE=true`) into `outputs/{pid}/final/{pid}_final.mp4` (1080x1920, H.264/AAC)
-> project status `awaiting_review` -> `POST /projects/{pid}/approve`.

| Endpoint | Purpose |
|---|---|
| `GET /provider/check` | Verifies the API key (Magic Hour `GET /v1/account`, no credits spent) |
| `POST /projects/{pid}/generate` | Validate + create one task per scene + start (202) |
| `GET /projects/{pid}/tasks`, `GET /tasks/{id}` | Task status, provider id, cost, local path, errors |
| `POST /projects/{pid}/retry` | Re-run only failed scenes (new attempt, new idempotency key) |
| `POST /projects/{pid}/assemble` | (Re)assemble from completed clips |
| `GET /projects/{pid}/output[?download=true]` | Final video info / file, audio report |

### Providers
`VIDEO_PROVIDER=mock` (default, free, fake clips) or `magic_hour`. Add a new provider by implementing
`providers/base.py:VideoProvider` and registering it in `providers/__init__.py`.
Set `MAGIC_HOUR_API_KEY` in `.env` only (never in code). `DAILY_MAX_TASKS` / `DAILY_MAX_CREDITS` cap spend per UTC day.

### Inputs
- Each scene needs a reference image (`image` field: an https URL ending in an image extension, or a
  file under `./inputs/`). Magic Hour has **no aspect-ratio parameter**: output framing follows the
  input image, so supply 9:16 images (min ~720p recommended).
- Scene `duration` is sent as `end_seconds`; allowed values depend on the model (e.g. kling-2.6 only 5 or 10).
- ASMR audio: put licensed `.wav/.mp3/.m4a/.ogg/.flac` files in `./assets/audio/`. Without them the final
  video is exported silent and `/output` reports `audio.status = "missing"`.

### Not yet done
Kling adapter, image generation, review UI. Magic Hour documents no rate limits; 429s are retried with backoff.
