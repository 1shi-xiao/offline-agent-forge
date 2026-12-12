"""Windows byte-range writer lock, usable without modern Windows APIs."""
import msvcrt
import os


class WindowsFileLock:
    def __init__(self, path):
        self.stream = path.open("a+b")
        try:
            self.stream.seek(0, os.SEEK_END)
            if self.stream.tell() == 0:
                self.stream.write(b"0")
                self.stream.flush()
            self.stream.seek(0)
            msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
        except Exception:
            self.stream.close()
            self.stream = None
            raise

    def close(self):
        if self.stream is not None:
            stream, self.stream = self.stream, None
            try:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                stream.close()
