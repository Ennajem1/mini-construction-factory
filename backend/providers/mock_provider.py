"""Credit-free provider for local testing. Stateless: the task id encodes when it becomes ready."""
import subprocess
import time

from providers.base import GenerationRequest, StatusResult, SubmitResult, VideoProvider


class MockVideoProvider(VideoProvider):
    name = "mock"
    requires_reference_images = False   # nothing is sent anywhere, so no image is needed

    def check_connection(self) -> dict:
        return {"ok": True, "note": "mock provider, no network"}

    def prepare_image(self, ref, input_dir) -> str:
        return ref

    def submit(self, req: GenerationRequest, idempotency_key: str) -> SubmitResult:
        ready = int(time.time()) + 4
        return SubmitResult(f"mock-{ready}-{req.duration_s}-{req.scene_number}", 0, {"mock": True})

    def get_status(self, provider_task_id: str) -> StatusResult:
        _, ready, _dur, _scene = provider_task_id.split("-")
        if time.time() < int(ready):
            return StatusResult("processing")
        return StatusResult("completed", download_url=f"mock://{provider_task_id}")

    def fetch_clip(self, status: StatusResult, dest) -> None:
        _, _ready, dur, scene = status.download_url[len("mock://"):].split("-")
        # 720x1280 on purpose: exercises the 1080x1920 normalisation path
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                        "-i", f"testsrc2=size=720x1280:rate=24:duration={dur}",
                        "-vf", f"hue=h={int(scene) * 40}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-f", "mp4", str(dest)], check=True, timeout=120)
