"""Store interface: JsonStore now, SupabaseStore later (T4.1).

One record per video, keyed by video ID (see ARCHITECTURE.md, Data model):

    {"title": ..., "published": ..., "discord": bool, "telegram": bool,
     "kind": "video" | "short" | None, "skipped": None | reason, "first_seen": ...}

A video is done when both platform flags are true, or when ``skipped`` is set.

JsonStore file layout (``data/posted.json``):

    {"videos": {VIDEO_ID: record, ...}, "meta": {key: value, ...}}

Safe for one process: a lock guards every read-modify-write, and writes go to
a temp file that replaces the real one with ``os.replace`` (atomic), so a crash
mid-write never leaves a half-written file.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PLATFORMS = ("discord", "telegram")
DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "posted.json"


class StoreError(Exception):
    """The store can't be read or written safely."""


def is_done(record: dict[str, Any] | None) -> bool:
    """True if nothing more should be posted for this video."""
    if not record:
        return False
    if record.get("skipped"):
        return True
    return all(record.get(p) is True for p in PLATFORMS)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store(ABC):
    @abstractmethod
    def get(self, video_id: str) -> dict[str, Any] | None:
        """The record for ``video_id``, or None. Returns a copy."""

    @abstractmethod
    def upsert(self, video_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Create or merge ``fields`` into the record. Returns the new record."""

    @abstractmethod
    def all_ids(self) -> set[str]:
        """Every video ID in the store."""

    @abstractmethod
    def get_meta(self, key: str, default: Any = None) -> Any:
        """A meta value (lease expiry, last push, last post), or ``default``."""

    @abstractmethod
    def set_meta(self, key: str, value: Any) -> None:
        """Save a JSON-serialisable meta value."""

    def is_done(self, video_id: str) -> bool:
        return is_done(self.get(video_id))


class JsonStore(Store):
    def __init__(self, path: str | Path = DEFAULT_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    # -- file I/O -------------------------------------------------------------

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"videos": {}, "meta": {}}
        try:
            text = self.path.read_text(encoding="utf-8")
            data = json.loads(text) if text.strip() else {}
        except (OSError, json.JSONDecodeError) as exc:
            # Never fall back to an empty store here: that would forget every
            # posted video and repost them all.
            raise StoreError(f"Can't read store file {self.path}: {exc}") from exc
        if not isinstance(data, dict):
            raise StoreError(f"Store file {self.path} is not a JSON object")
        videos = data.get("videos", {})
        meta = data.get("meta", {})
        if not isinstance(videos, dict) or not isinstance(meta, dict):
            raise StoreError(f"Store file {self.path} has an unexpected layout")
        return {"videos": videos, "meta": meta}

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=self.path.parent, prefix=".posted-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, sort_keys=True, ensure_ascii=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # -- interface ------------------------------------------------------------

    def get(self, video_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._read()["videos"].get(video_id)
            return copy.deepcopy(record) if record is not None else None

    def upsert(self, video_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(video_id, str) or not video_id:
            raise ValueError("video_id must be a non-empty string")
        with self._lock:
            data = self._read()
            record = data["videos"].get(video_id)
            if record is None:
                record = {
                    "discord": False,
                    "telegram": False,
                    "kind": None,
                    "skipped": None,
                    "first_seen": _now(),
                }
            record.update(copy.deepcopy(fields))
            data["videos"][video_id] = record
            self._write(data)
            return copy.deepcopy(record)

    def all_ids(self) -> set[str]:
        with self._lock:
            return set(self._read()["videos"])

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._read()["meta"].get(key, default))

    def set_meta(self, key: str, value: Any) -> None:
        with self._lock:
            data = self._read()
            data["meta"][key] = copy.deepcopy(value)
            self._write(data)
