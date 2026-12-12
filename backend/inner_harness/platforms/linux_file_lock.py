"""Linux advisory exclusive writer lock."""
import fcntl


class LinuxFileLock:
    def __init__(self, path):
        self.stream = path.open("a+b")
        try:
            fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            self.stream.close()
            self.stream = None
            raise

    def close(self):
        if self.stream is not None:
            stream, self.stream = self.stream, None
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            finally:
                stream.close()
