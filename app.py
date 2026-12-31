import os
import shutil
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlparse

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
import yt_dlp

app = FastAPI(title="YouTube to MP3 Web")

ALLOWED_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
JOBS: dict[str, dict] = {}
DEFAULT_COOKIES_PATH = Path(os.getenv("YTDLP_COOKIES_FILE", "/etc/secrets/cookies.txt"))


class ConvertRequest(BaseModel):
    url: str
    bitrate: str = "192"


def is_valid_youtube_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and parsed.netloc.lower() in ALLOWED_HOSTS


def cleanup_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def run_conversion(job_id: str, url: str, bitrate: str) -> None:
    JOBS[job_id]["status"] = "processing"
    work_dir = Path(tempfile.mkdtemp(prefix="ytmp3_"))
    out_template = str(work_dir / f"{job_id}.%(ext)s")

    ydl_opts: dict = {
        "format": "bestaudio/best",
        "outtmpl": out_template,
        "noplaylist": True,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": bitrate,
            }
        ],
    }

    if DEFAULT_COOKIES_PATH.is_file():
        cookies_copy = work_dir / "cookies.txt"
        shutil.copyfile(DEFAULT_COOKIES_PATH, cookies_copy)
        ydl_opts["cookiefile"] = str(cookies_copy)

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = (info or {}).get("title") or "audio"

        mp3_files = list(work_dir.glob("*.mp3"))
        if not mp3_files:
            raise RuntimeError("No se generó el MP3")

        safe_name = "".join(c for c in title if c.isalnum() or c in (" ", "-", "_")).strip() or "audio"
        JOBS[job_id].update({
            "status": "done",
            "title": safe_name,
            "work_dir": work_dir,
            "file_path": mp3_files[0],
        })
    except Exception as exc:
        cleanup_dir(work_dir)
        JOBS[job_id].update({"status": "error", "error": str(exc)})


@app.get("/", response_class=HTMLResponse)
def index():
    return Path("index.html").read_text(encoding="utf-8")


@app.post("/api/jobs")
def create_job(req: ConvertRequest, background_tasks: BackgroundTasks):
    if not is_valid_youtube_url(req.url):
        raise HTTPException(status_code=400, detail="URL de YouTube no válida")
    if req.bitrate not in {"128", "192", "320"}:
        raise HTTPException(status_code=400, detail="Bitrate no soportado")

    job_id = uuid.uuid4().hex
    JOBS[job_id] = {"status": "queued", "title": None, "error": None}
    background_tasks.add_task(run_conversion, job_id, req.url, req.bitrate)
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Trabajo no encontrado")
    return {
        "status": job["status"],
        "title": job.get("title"),
        "error": job.get("error"),
    }


@app.get("/api/jobs/{job_id}/download")
def download_job(job_id: str, background_tasks: BackgroundTasks):
    job = JOBS.get(job_id)
    if not job or job["status"] != "done":
        raise HTTPException(status_code=404, detail="Archivo no disponible")

    file_path: Path = job["file_path"]
    work_dir: Path = job["work_dir"]
    filename = f"{job['title']}.mp3"

    def finalize():
        cleanup_dir(work_dir)
        JOBS.pop(job_id, None)

    background_tasks.add_task(finalize)
    return FileResponse(path=file_path, media_type="audio/mpeg", filename=filename)