"""Live admin feed. Speech text must never pass through Python's file loggers."""
import asyncio
import logging
import time
from collections import OrderedDict
from uuid import uuid4


class Activity(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.entries = OrderedDict()

    def add(self, guild, stage, text, level="INFO"):
        key = uuid4().hex
        self.acquire()
        try:
            self.entries[key] = (guild, dict(id=key, at=int(time.time() * 1000),
                                             stage=stage, text=text[:4096], level=level,
                                             voice=guild is not None))
            if len(self.entries) > 200:
                self.entries.popitem(last=False)
        finally:
            self.release()
        if guild is not None:
            asyncio.get_running_loop().call_later(900, self.expire, key)

    def expire(self, key):
        self.acquire()
        try:
            self.entries.pop(key, None)
        finally:
            self.release()

    def emit(self, record):
        if record.name.split(".")[0] not in {"bot", "discord", "voice_interject", "voice_recv_dave"}:
            return
        try:
            self.add(None, record.name, self.format(record), record.levelname)
        except Exception:
            self.handleError(record)

    def read(self, guild, cursor):
        self.acquire()
        try:
            rows = [row for scope, row in self.entries.values() if scope in (None, guild)]
        finally:
            self.release()
        ids = [row["id"] for row in rows]
        start = ids.index(cursor) + 1 if cursor in ids else 0
        return dict(ids=ids, rows=rows[start:], reset=start == 0)


activity = Activity()
