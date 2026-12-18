"""Short-lived media workspaces shared by independent local MCP processes."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid


_OWNER = b"BiliRead media v1\n"
_MEDIA = re.compile(r"(?:audio\.wav|(?:audio|video|fragment-[0-3])\.m4s|[0-3]\.jpg)")


def _root():
    return Path(tempfile.gettempdir()) / "biliread-media-v1"


def _plain(path, kind):
    info = path.lstat()
    return (kind(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            and (os.name == "nt" or info.st_uid == os.getuid()))


def _lock(handle):
    """Non-blocking. The OS releases the lock even after a hard process exit."""
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _reclaim(job):
    """Leave unrecognized workspaces and active jobs alone. Never recurse."""
    marker = job / ".owner"
    try:
        if not _plain(job, stat.S_ISDIR) or not _plain(marker, stat.S_ISREG):
            return
        with marker.open("r+b", buffering=0) as handle:
            if handle.read(len(_OWNER) + 1) != _OWNER:
                return
            _lock(handle)
            files = [p for p in job.iterdir() if p != marker]
            if not all(_MEDIA.fullmatch(p.name) and _plain(p, stat.S_ISREG) for p in files):
                return
            for path in files:
                path.unlink()
        marker.unlink()
        job.rmdir()
    except OSError:
        # A competing cleaner, active lock or busy file should not fail an MCP call.
        # If a media file was busy, the marker remains for the next pass.
        return


def cleanup_media():
    """Run on startup and before media tasks, including in long-lived servers."""
    try:
        root = _root()
        if _plain(root, stat.S_ISDIR):
            for job in root.iterdir():
                if re.fullmatch(r"job-[a-f0-9]{32}", job.name):
                    _reclaim(job)
    except OSError:
        pass  # Missing or inaccessible temp storage must not block text tools.


@contextmanager
def media_workspace():
    cleanup_media()
    root = _root()
    root.mkdir(mode=0o700, exist_ok=True)
    if not _plain(root, stat.S_ISDIR):
        raise OSError("Unsafe temporary media directory")
    job = root / ("job-" + uuid.uuid4().hex)
    job.mkdir(mode=0o700)
    try:
        with (job / ".owner").open("xb", buffering=0) as handle:
            _lock(handle)
            handle.write(_OWNER)
            yield job
    finally:
        _reclaim(job)
