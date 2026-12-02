"""Status vocabulary and legal transitions for tasks and projects."""

# task: queued -> generating (accepted by provider) -> processing (rendering) -> completed
TASK_TRANSITIONS = {
    "queued": {"generating", "failed"},
    "generating": {"processing", "completed", "failed"},
    "processing": {"completed", "failed"},
    "completed": set(),
    "failed": {"queued"},          # only via explicit retry
}
TASK_ACTIVE = {"queued", "generating", "processing"}

# project: draft -> queued -> generating -> completed -> assembling -> awaiting_review -> approved
PROJECT_TRANSITIONS = {
    "draft": {"queued"},
    "queued": {"generating", "queued"},
    "generating": {"completed", "failed"},
    "completed": {"assembling", "generating"},
    "assembling": {"awaiting_review", "failed"},
    "awaiting_review": {"approved", "assembling", "generating"},
    "approved": set(),
    "failed": {"queued", "generating", "assembling"},
}


class InvalidTransition(Exception):
    pass


def check_task(old: str, new: str) -> None:
    if new not in TASK_TRANSITIONS.get(old, set()):
        raise InvalidTransition(f"task {old} -> {new}")


def check_project(old: str, new: str) -> None:
    if new not in PROJECT_TRANSITIONS.get(old, set()):
        raise InvalidTransition(f"project {old} -> {new}")
