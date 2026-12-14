"""Bounded, session-local resumable uploads. No paths supplied by the peer."""
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time

CHUNK = 4 * 1024 * 1024


class Uploads:
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}
        self.completed = {}
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True
            for row in self.pending.values():
                row["path"].unlink(missing_ok=True)
            self.pending.clear()

    def cancel(self, key):
        with self.lock:
            row = self.pending.pop(key, None)
            if row:
                row["path"].unlink(missing_ok=True)

    def append(self, key, folder, name, offset, total, data, digest):
        if not 0 < len(data) <= CHUNK or not 0 <= offset <= total - len(data):
            raise ValueError("Invalid range")
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Checksum mismatch")
        with self.lock:
            if self.closed:
                raise ValueError("Session expired")
            if key in self.completed:
                return self.completed[key], None
            now = time.monotonic()
            for old, row in list(self.pending.items()):
                if now - row["updated"] > 3600:
                    row["path"].unlink(missing_ok=True)
                    del self.pending[old]
            if key not in self.pending:
                if offset:
                    return 0, None
                if len(self.pending) >= 12:
                    raise ValueError("Too many uploads")
                folder.mkdir(parents=True, exist_ok=True)
                if shutil.disk_usage(folder).free < total:
                    raise ValueError("Insufficient space")
                fd, tmp = tempfile.mkstemp(dir=folder, prefix=".drop-", suffix=".part")
                os.close(fd)
                self.pending[key] = dict(name=name, total=total, path=Path(tmp), size=0, updated=now)
            row = self.pending[key]
            if (row["name"], row["total"]) != (name, total):
                raise ValueError("File changed")
            if offset != row["size"]:
                return row["size"], None
            path = row["path"]
            with path.open("r+b") as out:
                out.seek(offset)
                out.write(data)
                out.truncate()
            end = offset + len(data)
            if end != total:
                row.update(size=end, updated=now)
                return end, None
            dest = path.with_name(name)
            index = 0
            while True:
                try:
                    os.link(path, dest)
                    break
                except FileExistsError:
                    index += 1
                    dest = path.with_name(f"{Path(name).stem} ({index}){Path(name).suffix}")
            path.unlink()
            del self.pending[key]
            if len(self.completed) >= 256:
                del self.completed[next(iter(self.completed))]
            self.completed[key] = total
            return end, dest
