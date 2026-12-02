"""A short note of each device's last sync, so another device (and the person) can tell why it is not syncing.

A phone that could not take in the computer's changes used to keep the reason in its own log, and the computer only
saw that it was behind. After every sync a device writes ``health.json``: when, what failed, which batches it
skipped, how much storage it has left, what is waiting, and what it runs on. The note goes to the device's folder in
the library (``devices/<id>/health.json``), where the other devices read it, and to the device's own sync folder,
where its own screens read it even when the library cannot be reached.

The note holds counts, short reasons and the names the host gives in ``set_about`` (versions, the system): never a
key, a pairing code, an address or a file's contents. Older versions ignore the file.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from . import sync_exchange as _exchange, sync_paths
    from .sync_store import Store, StoreError
except ImportError:
    import sync_exchange as _exchange  # type: ignore[no-redef]
    import sync_paths  # type: ignore[no-redef]
    from sync_store import Store, StoreError  # type: ignore[no-redef]

HEALTH_FILE = "health.json"
FORMAT = 1
#: A note bigger than this is not read.
MAX_HEALTH_BYTES = 32 * 1024
#: At most this many problems, each cut to this many characters, are kept.
MAX_PROBLEMS = 20
MAX_TEXT_CHARS = 300
#: Below this much free storage a device is said to be running out.
LOW_STORAGE_BYTES = 500 * 1024 * 1024
#: An unchanged note is written to the library again after this long, so its time says the device is still syncing.
REWRITE_SECONDS = 3600
#: Free storage is compared in steps of this size, so a few files more or less do not rewrite the note.
_FREE_STEP = 64 * 1024 * 1024

_ABOUT: dict[str, str] = {}
#: What was last written to the library, per (addon_dir, profile): the note without its time, and when.
_last_written: dict[tuple[str, str], tuple[str, float]] = {}


@dataclass(frozen=True)
class Health:
    """One device's last sync as it told it."""
    at: int
    about: dict[str, str] = field(default_factory=dict)
    #: Why the last sync failed ("OSError: [Errno 28] No space left on device"), or None.
    error: str | None = None
    problems: tuple[str, ...] = ()
    #: Batches of another device it could not take in, in its last sync (refused, or too big)...
    skipped: int = 0
    #: ...that it waits for, as they do not match their name yet (still being written, or damaged)...
    incomplete: int = 0
    #: ...and batches it refused for good, in any sync.
    refused_for_good: int = 0
    free_bytes: int | None = None
    waiting: dict[str, int] = field(default_factory=dict)

    def issues(self) -> list[tuple[str, dict[str, Any]]]:
        """See ``issues``: here so a window can ask without importing the engine."""
        return issues(self)


def set_about(fields: dict[str, str]) -> None:
    """What this device runs ("App": "Ankrimento 0.1.0 beta 10", "Android": "14"…), told to the other devices."""
    _ABOUT.clear()
    _ABOUT.update({str(key)[:60]: str(value)[:MAX_TEXT_CHARS] for key, value in fields.items()})


def _free_bytes(path: Path) -> int | None:
    try:
        return int(shutil.disk_usage(path).free)
    except OSError:
        return None


_ADDRESSES = re.compile(
    r"\[[0-9A-Fa-f:.%]+\](?::\d{1,5})?"                                    # [fe80::1]:8765
    r"|\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b"                            # 192.168.1.5:8765
    r"|(?<![0-9A-Za-z:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{1,4})*::[0-9A-Fa-f:]*[0-9A-Fa-f](?![0-9A-Za-z:])")  # fe80::1


def without_addresses(text: str) -> str:
    """``text`` with network addresses (a hub's, a computer's) replaced by "<address>", for what may be shared."""
    return _ADDRESSES.sub("<address>", text)


def _cut(text: str) -> str:
    text = without_addresses(text)
    return text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS - 1] + "…"


def build(conn: Any, addon_dir: str, profile: str, *, report: Any = None, error: BaseException | None = None,
          now: float | None = None) -> dict[str, Any]:
    """The note for a sync that ended with ``report`` or failed with ``error``."""
    sync_dir = sync_paths.get_sync_dir(addon_dir, profile)
    waiting: dict[str, int] = {}
    refused_for_good = 0
    try:
        waiting = {status.removeprefix("pending_"): count for status, count in conn.execute(
            "SELECT status, count(*) FROM sync_inbox WHERE status LIKE 'pending_%' GROUP BY status")}
        refused_for_good = conn.execute("SELECT count(*) FROM sync_seen_packs WHERE outcome='rejected' AND format=?",
                                        (_exchange._judged_as(),)).fetchone()[0]
    except Exception:  # a failing database is what the note may be about: it is still written
        pass
    problems = list(getattr(report, "problems", ()) or ())
    return {
        "format": FORMAT,
        "at": int(time.time() if now is None else now),
        "about": dict(_ABOUT),
        "error": None if error is None else _cut(f"{type(error).__name__}: {error}"),
        "problems": [_cut(str(problem)) for problem in problems[:MAX_PROBLEMS]],
        "skipped": int(getattr(report, "rejected_packs", 0) or 0),
        "incomplete": int(getattr(report, "incomplete_packs", 0) or 0),
        "refused_for_good": int(refused_for_good),
        "free_bytes": _free_bytes(sync_dir if sync_dir.exists() else Path(addon_dir)),
        "waiting": waiting,
    }


def _local_path(addon_dir: str, profile: str) -> Path:
    return sync_paths.get_sync_dir(addon_dir, profile) / HEALTH_FILE


def _same(note: dict[str, Any]) -> str:
    """The note as compared with the last one written: without its time, and with free storage in steps."""
    free = note.get("free_bytes")
    return json.dumps({**note, "at": None, "free_bytes": None if free is None else free // _FREE_STEP},
                      sort_keys=True)


def record(conn: Any, addon_dir: str, profile: str, store: Store | None, *, library_id: str | None,
           device_id: str | None, report: Any = None, error: BaseException | None = None,
           now: float | None = None) -> None:
    """Write the note beside this device's sync data and, with ``store``, to its folder in the library.

    Never fails: a note that cannot be written is skipped. An unchanged note is written to the library at most once
    every REWRITE_SECONDS, as a phone syncs in slices of about a second.
    """
    try:
        note = build(conn, addon_dir, profile, report=report, error=error, now=now)
        data = json.dumps(note, sort_keys=True, separators=(",", ":")).encode("utf-8")
    except Exception:
        return
    try:
        path = _local_path(addon_dir, profile)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError:
        pass
    if store is None or not library_id or not device_id:
        return
    key, same = (addon_dir, profile), _same(note)
    last = _last_written.get(key)
    if last is not None and last[0] == same and note["at"] - last[1] < REWRITE_SECONDS:
        return
    try:
        store.write(f"{_exchange.library_rel(library_id)}/devices/{device_id}/{HEALTH_FILE}", data)
        _last_written[key] = (same, note["at"])
    except (StoreError, OSError):
        pass


def parse(data: bytes | None) -> Health | None:
    """A note as read from a file, or None when it is not one this version understands."""
    if not data or len(data) > MAX_HEALTH_BYTES:
        return None
    try:
        note = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(note, dict) or note.get("format") != FORMAT or not _is_int(note.get("at")):
        return None
    problems, about, waiting = note.get("problems", []), note.get("about", {}), note.get("waiting", {})
    error, free = note.get("error"), note.get("free_bytes")
    if (not isinstance(problems, list) or not all(isinstance(p, str) for p in problems)
            or not isinstance(about, dict) or not all(isinstance(v, str) for v in about.values())
            or not isinstance(waiting, dict) or not all(_is_int(v) for v in waiting.values())
            or not (error is None or isinstance(error, str)) or not (free is None or _is_int(free))
            or not all(_is_int(note.get(name, 0)) for name in ("skipped", "incomplete", "refused_for_good"))):
        return None
    return Health(at=note["at"], about={str(k)[:60]: _cut(v) for k, v in about.items()},
                  error=None if error is None else _cut(error),
                  problems=tuple(_cut(p) for p in problems[:MAX_PROBLEMS]), skipped=note.get("skipped", 0),
                  incomplete=note.get("incomplete", 0), refused_for_good=note.get("refused_for_good", 0),
                  free_bytes=free, waiting={str(k): v for k, v in waiting.items()})


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def read_local(addon_dir: str, profile: str) -> Health | None:
    """This device's own last note: what its screens say about its last sync."""
    try:
        return parse(_local_path(addon_dir, profile).read_bytes())
    except OSError:
        return None


def read_peers(store: Store, library_id: str, own_device: str) -> dict[str, Health]:
    """The notes of the other devices in the library, by device id; those without one are left out."""
    devices = f"{_exchange.library_rel(library_id)}/devices"
    found: dict[str, Health] = {}
    for entry in store.listdir(devices):
        if not entry.is_dir or entry.is_symlink or entry.name == own_device:
            continue
        try:
            health = parse(store.read(f"{devices}/{entry.name}/{HEALTH_FILE}", MAX_HEALTH_BYTES))
        except StoreError:
            continue
        if health is not None:
            found[entry.name] = health
    return found


def oversized_own(store: Store, library_id: str, device_id: str) -> list[str]:
    """This device's published batches (packs and snapshot parts) that every receiver refuses as too big."""
    folder = f"{_exchange.library_rel(library_id)}/devices/{device_id}"
    names = []
    for sub, suffix in (("packs", ".pack"), ("snapshots", ".snap")):
        for entry in store.listdir(f"{folder}/{sub}"):
            if entry.name.endswith(suffix) and not entry.is_dir and entry.size > _exchange.MAX_PACK_BYTES:
                names.append(f"{sub}/{entry.name}")
    return sorted(names)


def _batch_problem(problem: str) -> bool:
    return " left out: " not in problem


def issues(health: Health) -> list[tuple[str, dict[str, Any]]]:
    """What is wrong with a device's syncing, from its note, as (issue, details), most serious first:

    - ``failed``, ``{"why"}``: its last sync stopped with an error;
    - ``skipped``, ``{"count", "why"}``: it could not take in some batches of changes;
    - ``incomplete``, ``{"count"}``: batches it waits for do not match their name (still being written, or damaged);
    - ``refused``, ``{"count"}``: batches it refused for good in an earlier sync;
    - ``low_storage``, ``{"free"}``: it is running out of storage.
    """
    found: list[tuple[str, dict[str, Any]]] = []
    if health.error:
        found.append(("failed", {"why": health.error}))
    if health.skipped:
        why = next((problem for problem in health.problems if _batch_problem(problem)), "")
        found.append(("skipped", {"count": health.skipped, "why": why}))
    if health.incomplete:
        found.append(("incomplete", {"count": health.incomplete}))
    if health.refused_for_good and not health.skipped:
        found.append(("refused", {"count": health.refused_for_good}))
    if health.free_bytes is not None and health.free_bytes < LOW_STORAGE_BYTES:
        found.append(("low_storage", {"free": health.free_bytes}))
    return found


def describe(health: Health) -> list[str]:
    """The note in plain lines, for the report to save for help."""
    lines = [f"last sync {'failed' if health.error else 'ended'} {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(health.at))}"]
    if health.error:
        lines.append(f"error: {health.error}")
    lines += [f"{name}: {value}" for name, value in health.about.items()]
    if health.free_bytes is not None:
        lines.append(f"free storage: {health.free_bytes // (1024 * 1024)} MB")
    lines.append(f"batches skipped in its last sync: {health.skipped}, waiting as incomplete: {health.incomplete}, "
                 f"refused for good: {health.refused_for_good}")
    if health.waiting:
        lines.append("waiting: " + ", ".join(f"{name} {count}" for name, count in sorted(health.waiting.items())))
    lines += [f"problem: {problem}" for problem in health.problems]
    return lines
