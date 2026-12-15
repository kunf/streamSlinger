"""Stream history: in-memory list persisted to ``$CONFIG_DIR/streams.json``.

The upstream URL and its request headers are kept here (server side only);
``Stream.public()`` is what the API returns.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import string
import tempfile
import threading
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

MAX_ITEMS = 20
ID_ALPHABET = string.ascii_lowercase + string.digits
ID_LENGTH = 6


def new_id() -> str:
    return "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class Stream:
    id: str
    source_url: str
    title: str
    kind: str  # "hls" | "dash" | "file"
    method: str  # "yt-dlp" | "browser"
    is_live: bool
    created_at: str
    # "auto" | "direct" | "remux": how the stream is handed to VLC (see proxy.Relay.use_remux)
    mode: str = "auto"
    # --- server-side only, never returned by the API ---
    upstream_url: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    PUBLIC_FIELDS = ("id", "source_url", "title", "kind", "method", "is_live", "created_at", "mode")

    def public(self, base_url: str) -> dict[str, Any]:
        """API representation; ``base_url`` is e.g. ``http://192.168.1.5:8088``."""
        data = {k: getattr(self, k) for k in self.PUBLIC_FIELDS}
        data["play_url"] = f"{base_url}/s/{self.id}/index.m3u8"
        data["live_url"] = f"{base_url}/live.m3u8"
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Stream":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


def _is_writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".probe-"):
            pass
        return True
    except OSError:
        return False


def resolve_config_dir() -> Path:
    """``$CONFIG_DIR`` (default ``/config``); fall back to ``./data`` if not writable."""
    preferred = Path(os.environ.get("CONFIG_DIR", "/config"))
    if _is_writable_dir(preferred):
        return preferred
    fallback = Path.cwd() / "data"
    log.warning("config dir %s not writable, falling back to %s", preferred, fallback)
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


class Store:
    """Thread-safe stream history, newest first, capped at ``MAX_ITEMS``."""

    def __init__(self, config_dir: Path | str | None = None, max_items: int = MAX_ITEMS):
        self.dir = Path(config_dir) if config_dir is not None else resolve_config_dir()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "streams.json"
        self.max_items = max_items
        self._lock = threading.RLock()
        self._items: list[Stream] = []
        self.live_id: str | None = None
        self._load()

    # ------------------------------------------------------------ persistence
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text("utf-8"))
            self._items = [Stream.from_dict(d) for d in data.get("items", [])][: self.max_items]
            live = data.get("live_id")
            self.live_id = live if any(s.id == live for s in self._items) else None
        except (OSError, ValueError, TypeError) as exc:
            log.error("could not read %s (%s); starting empty", self.path, exc)
            self._items, self.live_id = [], None

    def _save(self) -> None:
        payload = {"items": [asdict(s) for s in self._items], "live_id": self.live_id}
        # Write atomically so a crash never leaves a truncated file behind.
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".streams-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            log.exception("could not persist %s", self.path)
            try:
                os.unlink(tmp)
            except OSError:
                pass

    # ------------------------------------------------------------------- API
    def list(self) -> list[Stream]:
        with self._lock:
            return list(self._items)

    def get(self, stream_id: str) -> Stream | None:
        with self._lock:
            return next((s for s in self._items if s.id == stream_id), None)

    def add(self, stream: Stream, make_live: bool = True) -> Stream:
        """Insert at the top. A stream with the same source URL is replaced but
        keeps its id, so a play URL saved in VLC stays valid."""
        with self._lock:
            existing = next((s for s in self._items if s.source_url == stream.source_url), None)
            if existing is not None:
                stream.id = existing.id
                stream.mode = existing.mode
                self._items.remove(existing)
            else:
                taken = {s.id for s in self._items}
                while not stream.id or stream.id in taken:
                    stream.id = new_id()
            self._items.insert(0, stream)
            dropped = self._items[self.max_items :]
            del self._items[self.max_items :]
            if self.live_id in {s.id for s in dropped}:
                self.live_id = None
            if make_live:
                self.live_id = stream.id
            self._save()
            return stream

    def update_upstream(self, stream_id: str, upstream_url: str, headers: dict[str, str]) -> Stream | None:
        with self._lock:
            s = self.get(stream_id)
            if s is None:
                return None
            s.upstream_url, s.headers = upstream_url, dict(headers)
            self._save()
            return s

    def delete(self, stream_id: str) -> bool:
        with self._lock:
            s = self.get(stream_id)
            if s is None:
                return False
            self._items.remove(s)
            if self.live_id == stream_id:
                self.live_id = None
            self._save()
            return True

    def set_mode(self, stream_id: str, mode: str) -> Stream | None:
        with self._lock:
            s = self.get(stream_id)
            if s is None:
                return None
            s.mode = mode
            self._save()
            return s

    def set_live(self, stream_id: str) -> Stream | None:
        with self._lock:
            s = self.get(stream_id)
            if s is None:
                return None
            self.live_id = stream_id
            self._save()
            return s
