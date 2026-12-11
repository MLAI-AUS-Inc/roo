"""Small, single-process registry. Hindsight's memory database remains PostgreSQL.

Atomic durable snapshots avoid a second application schema for the initial VM
service. A process lock prevents multiple API/worker processes sharing this store.
"""
import fcntl
import json
import os
from pathlib import Path
from uuid import uuid4


class Registry:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.path = directory / "registry.json"
        self._lock = (directory / "registry.lock").open("a")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._lock.close()
            raise RuntimeError("Company Context requires exactly one process per registry") from None
        try:
            self.data = json.loads(self.path.read_text()) if self.path.exists() else {"documents": {}, "audit": []}
        except Exception:
            self.close()
            raise

    def save(self):
        temporary = self.directory / f".registry-{uuid4().hex}"
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                os.chmod(temporary, 0o600)
                json.dump(self.data, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)

    def close(self):
        self._lock.close()
