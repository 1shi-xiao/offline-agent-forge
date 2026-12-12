"""Single-writer event journal. Committed messages are the context authority."""
import copy
import datetime
import json
import os
import re
import threading
import uuid
from pathlib import Path

from .errors import BackendError
from .platforms.file_lock import acquire_writer_lock

MAX_JOURNAL_BYTES = 64 * 1024 * 1024

class Journal:
    def __init__(self, directory, session_id):
        if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", session_id):
            raise BackendError("invalid_session", "Invalid session identity")
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.path = self.directory / "events.jsonl"
        self._mutex = threading.RLock()
        self._events = []
        self._writer_lock = None
        self._output = None
        self._poisoned = False
        try:
            self._writer_lock = acquire_writer_lock(self.directory / ".writer.lock")
        except OSError:
            raise BackendError("session_busy", "Session already has a writer", 409)
        try:
            tail = self._load()
            self._output = self.path.open("ab")
            if tail:
                self.append("journal.tail_recovered", {"bytes": len(tail)})
        except Exception:
            self.close()
            raise

    def _load(self):
        if not self.path.exists():
            return b""
        if self.path.stat().st_size > MAX_JOURNAL_BYTES:
            raise BackendError("journal_limit", "Session journal exceeds prototype limit")
        offset = 0
        tail = b""
        with self.path.open("rb") as source:
            for line in source:
                if len(line) > 4 * 1024 * 1024:
                    raise BackendError("journal_limit", "Journal record is too large")
                if not line.endswith(b"\n"):
                    tail = line
                    break
                try:
                    event = json.loads(line.decode("utf-8"))
                    if event["seq"] != len(self._events) + 1 or event["sessionId"] != self.session_id:
                        raise ValueError("Event identity or sequence mismatch")
                    if not isinstance(event["type"], str) or not isinstance(event["data"], dict):
                        raise ValueError("Invalid event shape")
                except (ValueError, KeyError, TypeError, UnicodeError):
                    raise BackendError("journal_corrupt", "A committed journal record is invalid")
                self._events.append(event)
                offset += len(line)
        if tail:
            backup = self.directory / ("events-tail-" + uuid.uuid4().hex + ".bin")
            with backup.open("xb") as output:
                output.write(tail)
                output.flush()
                os.fsync(output.fileno())
            with self.path.open("r+b") as output:
                output.truncate(offset)
                output.flush()
                os.fsync(output.fileno())
        return tail

    def append(self, event_type, data):
        with self._mutex:
            if self._output is None:
                raise BackendError("journal_closed", "Session writer is closed")
            if self._poisoned:
                raise BackendError("journal_io_failed", "Journal write outcome is uncertain; close and reopen before further writes", 500)
            event = {"seq": len(self._events) + 1, "sessionId": self.session_id,
                     "type": event_type, "data": copy.deepcopy(data),
                     "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")}
            encoded = (json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
            if len(encoded) > 4 * 1024 * 1024:
                raise BackendError("journal_limit", "Event exceeds journal limit")
            if self._output.tell() + len(encoded) > MAX_JOURNAL_BYTES:
                raise BackendError("journal_limit", "Session journal capacity reached; start a new session")
            try:
                self._output.write(encoded)
                self._output.flush()
                os.fsync(self._output.fileno())
            except OSError:
                # Bytes may already be on disk. Never reuse their sequence in this writer.
                self._poisoned = True
                raise BackendError("journal_io_failed", "Journal write outcome is uncertain; close and reopen before further writes", 500) from None
            self._events.append(event)
            return copy.deepcopy(event)

    def events(self, after=0):
        with self._mutex:
            return copy.deepcopy([e for e in self._events if e["seq"] > after])

    def messages(self):
        return [e["data"]["message"] for e in self.events() if e["type"] == "message"]

    def close(self):
        with self._mutex:
            failure = None
            if self._output:
                output = self._output
                self._output = None
                try:
                    output.close()
                except OSError as error:
                    failure = error
            if self._writer_lock:
                try:
                    self._writer_lock.close()
                finally:
                    self._writer_lock = None
            if failure:
                raise BackendError("journal_io_failed", "Journal could not be closed cleanly", 500) from None
