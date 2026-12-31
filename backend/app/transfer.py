"""One producer owns the snapshot. A slow HTTP reader only retains a private spool."""

from concurrent.futures import wait
from threading import Condition, Event

from anyio.to_thread import run_sync

CHUNK_BYTES = 64 * 1024


class Transfer:
    def __init__(self, file):
        self.file = file
        self.changed = Condition()
        self.cancelled = Event()
        self.size = 0
        self.job = None

    def start(self, pool, produce):
        self.job = pool.submit(produce)
        self.job.add_done_callback(self._finished)
        with self.changed:
            # Permission, audit and initial rendering errors still precede HTTP 200.
            self.changed.wait_for(lambda: self.size or self.job.done())
            if not self.size:
                return self.job.result()  # Small report, already fully prepared.
        return self._read()

    def _finished(self, job):
        with self.changed:
            self.changed.notify_all()

    def write(self, block):
        with self.changed:
            self.file.seek(self.size)
            self.file.write(block)
            self.size += len(block)
            self.changed.notify_all()

    async def http_body(self, stream):
        # A disconnect must interrupt the redaction pass even if no second
        # chunk is ready. close() wakes any reader before the spool is closed.
        while block := await run_sync(next, stream, None, abandon_on_cancel=True):
            yield block

    def _read(self):
        offset = 0
        while True:
            with self.changed:
                self.changed.wait_for(
                    lambda pos=offset: (
                        self.cancelled.is_set() or pos < self.size or self.job.done()
                    )
                )
                if self.cancelled.is_set():
                    return
                if offset == self.size:
                    # Propagate late errors instead of completing a truncated stream.
                    self.job.result()
                    return
                self.file.seek(offset)
                data = self.file.read(min(self.size - offset, CHUNK_BYTES))
                if not data:
                    raise OSError("Short report spool read")
                offset += len(data)
            yield data

    def close(self):
        with self.changed:
            self.cancelled.set()
            self.changed.notify_all()
        if self.job and not self.job.cancel():
            wait([self.job])
        # Break the future -> callback -> transfer cycle on all exits.
        self.job = None
