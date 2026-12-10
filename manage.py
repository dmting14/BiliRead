"""Local diagnostics, optional Vosk model installation and cache maintenance."""
import argparse
import hashlib
import importlib.metadata
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from cache_store import cache_dir
from media import ffmpeg, model_path
from subtitles import ContentError

MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip"
MODEL_SHA256 = "3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba"


def install_model(local_archive=None):
    dest = model_path()
    if (dest / "am/final.mdl").is_file():
        print("Model already present")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as staging:
        archive = Path(staging) / "model.zip"
        digest = hashlib.sha256()
        source = local_archive.open("rb") if local_archive else urlopen(MODEL_URL, timeout=30)
        with source as stream, archive.open("wb") as out:
            while block := stream.read(65536):
                out.write(block)
                digest.update(block)
                if out.tell() > 50 * 1024**2:
                    raise ValueError("oversized archive")
        if digest.hexdigest() != MODEL_SHA256:
            raise ValueError("Model checksum mismatch")
        with ZipFile(archive) as bundle:
            bundle.extractall(staging)
        (Path(staging) / "vosk-model-small-cn-0.22").rename(dest)
    print("Verified Vosk Small Chinese 0.22 installed")


def diagnose():
    print("Python", sys.version.split()[0])
    for package in ("mcp", "httpx", "pydantic", "vosk", "imageio-ffmpeg"):
        try:
            print(package, importlib.metadata.version(package))
        except importlib.metadata.PackageNotFoundError:
            print(package, "absent")
    print("Codex CLI", bool(shutil.which("codex")))
    print("Vosk model", (model_path() / "am/final.mdl").is_file())
    try:
        ffmpeg()
        print("FFmpeg ready")
    except ContentError:
        print("FFmpeg absent (optional)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["diagnose", "install-model", "clear-cache"])
    parser.add_argument("--archive", type=Path, help="Use an existing official model ZIP (SHA-256 checked)")
    args = parser.parse_args()
    action = args.action
    if action == "diagnose":
        diagnose()
    elif action == "install-model":
        install_model(args.archive)
    else:
        db = cache_dir() / "transcripts.sqlite3"
        if db.is_file():
            with sqlite3.connect(db) as connection:
                connection.execute("DELETE FROM entries")
                connection.commit()
                connection.execute("VACUUM")
        print("Transcript cache cleared")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as exc:
        sys.exit("Local operation failed: " + type(exc).__name__ + ". Check disk, network and model checksum.")
