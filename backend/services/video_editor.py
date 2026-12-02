"""FFmpeg assembly: normalise -> concat -> (optional) licensed ASMR bed -> H.264/AAC MP4."""
import shutil
import subprocess
import tempfile
from pathlib import Path

from services.video_downloader import probe
from utils.logging import get_logger

log = get_logger("editor")
W, H, FPS = 1080, 1920, 30
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".ogg", ".flac"}
MAX_AUDIO_LAYERS = 4


class AssemblyError(Exception):
    pass


def _ffmpeg(args: list[str], timeout=900) -> None:
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise AssemblyError(r.stderr.strip()[-500:] or "ffmpeg failed")


def find_audio_assets(audio_dir: Path) -> list[Path]:
    if not audio_dir.is_dir():
        return []
    return sorted(p for p in audio_dir.iterdir() if p.suffix.lower() in AUDIO_EXTS and p.stat().st_size > 0)[:MAX_AUDIO_LAYERS]


def assemble(clips: list[Path], out_path: Path, audio_dir: Path) -> dict:
    """clips must already be in storyboard order. Originals are never modified."""
    if not clips:
        raise AssemblyError("no clips to assemble")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_name(out_path.stem + ".tmp.mp4")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        norm = []
        for i, c in enumerate(clips):
            n = td / f"n{i:03d}.mp4"
            # fit inside 1080x1920 preserving aspect ratio (pad, never stretch); constant fps; no source audio
            vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
                  f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={FPS},format=yuv420p")
            _ffmpeg(["-i", str(c), "-vf", vf, "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "18", str(n)])
            norm.append(n)
        lst = td / "list.txt"
        lst.write_text("".join(f"file '{n.as_posix()}'\n" for n in norm))
        joined = td / "joined.mp4"
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)])
        dur = float(probe(joined)["format"]["duration"])

        assets = find_audio_assets(audio_dir)
        if assets:
            args = ["-i", str(joined)]
            for a in assets:
                args += ["-stream_loop", "-1", "-i", str(a)]   # loop beds so they cover the whole video
            ins = "".join(f"[{i + 1}:a]" for i in range(len(assets)))
            mix = f"{ins}amix=inputs={len(assets)}:duration=longest:normalize=0," if len(assets) > 1 else f"{ins}"
            fo = max(dur - 1.0, 0)
            fc = (f"{mix}atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,afade=t=in:d=0.5,afade=t=out:st={fo:.3f}:d=1.0,"
                  f"loudnorm=I=-16:TP=-1.5:LRA=11[a]")
            _ffmpeg([*args, "-filter_complex", fc, "-map", "0:v", "-map", "[a]", "-c:v", "copy",
                     "-c:a", "aac", "-b:a", "192k", "-t", f"{dur:.3f}", "-movflags", "+faststart", str(tmp_out)])
            audio = {"status": "mixed", "assets": [a.name for a in assets]}
        else:
            shutil.copy(joined, tmp_out)
            audio = {"status": "missing",
                     "detail": f"No ASMR sound assets found in {audio_dir}; exported without audio. "
                               "Add licensed .wav/.mp3/.m4a/.ogg/.flac files and re-run /assemble."}
            log.warning(audio["detail"])
    tmp_out.replace(out_path)
    info = probe(out_path)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    return {"path": str(out_path), "width": v["width"], "height": v["height"],
            "duration": float(info["format"]["duration"]), "audio": audio}
