"""File operations as reviewable plans, with a journal for undo and a quarantine folder.

Safety rules enforced here, whatever the caller asks for:
  * nothing is ever overwritten: an op whose destination exists fails validation;
  * media is never deleted: "removing" a file means moving it into the quarantine folder;
  * every applied op is appended (and fsync'd) to a journal before the next starts, so a batch
    can be undone even if the app crashed half-way.
Only emptying the quarantine deletes anything, and the GUI asks first.
"""
from __future__ import annotations

import ctypes
import datetime as _dt
import hashlib
import json
import os
import shutil
import socket
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable

from .util import APP_DIR_NAME, long_path, norm_path

# An EMPTY '.ignore' file makes Jellyfin (10.11+) skip this folder and everything under it,
# for library scans and the file watcher. The leading dot in the folder name is skipped too.
IGNORE_FILE_TEXT = ""


def ensure_app_dir(root: str) -> str:
    d = os.path.join(root, APP_DIR_NAME)
    os.makedirs(long_path(d), exist_ok=True)
    ign = os.path.join(d, ".ignore")
    if not os.path.exists(ign):
        with open(ign, "w", encoding="utf-8") as f:
            f.write(IGNORE_FILE_TEXT)
    if os.name == "nt":
        try:
            FILE_ATTRIBUTE_HIDDEN = 0x02
            attrs = ctypes.windll.kernel32.GetFileAttributesW(d)
            if attrs != -1 and not attrs & FILE_ATTRIBUTE_HIDDEN:
                ctypes.windll.kernel32.SetFileAttributesW(d, attrs | FILE_ATTRIBUTE_HIDDEN)
        except Exception:
            pass
    return d


def new_session_id() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]


def quarantine_root(root: str) -> str:
    return os.path.join(root, APP_DIR_NAME, "quarantine")


def journal_dir(root: str) -> str:
    return os.path.join(root, APP_DIR_NAME, "journal")


def quarantine_target(root: str, session: str, path: str) -> str:
    try:
        rel = os.path.relpath(path, root)
        if rel.startswith(".."):
            raise ValueError
    except ValueError:
        drive, rest = os.path.splitdrive(os.path.abspath(path))
        rel = os.path.join("_outside", drive.replace(":", "").replace("\\", "_"), rest.lstrip("\\/"))
    return os.path.join(quarantine_root(root), session, rel)


# ---------------------------------------------------------------- ops and plans
@dataclass
class Op:
    kind: str                 # move | write | mkdir | rmdir
    dst: str
    src: str | None = None
    data: bytes | None = None
    category: str = ""        # consolidate | quarantine | playlist | cover | cleanup | restore
    note: str = ""

    def describe(self) -> str:
        if self.kind == "move":
            return f"move  {self.src}  ->  {self.dst}"
        if self.kind == "write":
            return f"write {self.dst} ({len(self.data or b'')} bytes)"
        return f"{self.kind} {self.dst}"


@dataclass
class Plan:
    title: str
    root: str
    session: str = field(default_factory=new_session_id)
    ops: list[Op] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)   # reasons the plan must not be applied
    source: str = "app"                                 # who made it: "app" or "discord"

    # helpers used by planners ------------------------------------------------
    def move(self, src, dst, category, note=""):
        self.ops.append(Op("move", dst=dst, src=src, category=category, note=note))

    def quarantine(self, path, note=""):
        dst = quarantine_target(self.root, self.session, path)
        self.ops.append(Op("move", dst=dst, src=path, category="quarantine", note=note))
        return dst

    def write(self, dst, data: bytes, category, note=""):
        self.ops.append(Op("write", dst=dst, data=data, category=category, note=note))

    def counts(self) -> dict[str, int]:
        c: dict[str, int] = {}
        for o in self.ops:
            c[o.category] = c.get(o.category, 0) + 1
        return c

    def validate(self) -> list[str]:
        """Dry-run against a virtual file system; returns a list of problems (empty = OK)."""
        problems: list[str] = list(self.blockers)
        created: set[str] = set()
        removed: set[str] = set()

        def exists(p):
            k = norm_path(p)
            if k in created:
                return True
            if k in removed:
                return False
            return os.path.lexists(long_path(p))

        for i, o in enumerate(self.ops, 1):
            if o.kind == "move":
                if not exists(o.src):
                    problems.append(f"#{i}: source missing: {o.src}")
                if exists(o.dst):
                    problems.append(f"#{i}: destination already exists (would overwrite): {o.dst}")
                removed.add(norm_path(o.src)); created.discard(norm_path(o.src))
                created.add(norm_path(o.dst)); removed.discard(norm_path(o.dst))
            elif o.kind == "write":
                if exists(o.dst):
                    problems.append(f"#{i}: destination already exists (would overwrite): {o.dst}")
                created.add(norm_path(o.dst)); removed.discard(norm_path(o.dst))
            elif o.kind == "rmdir":
                removed.add(norm_path(o.dst))
        return problems

    def preview_text(self) -> str:
        lines = [f"Plan: {self.title}", f"Operations: {len(self.ops)}  " +
                 ", ".join(f"{k}: {v}" for k, v in sorted(self.counts().items()))]
        lines += [f"WARNING: {w}" for w in self.warnings]
        for i, o in enumerate(self.ops, 1):
            lines.append(f"{i:5d}. [{o.category}] {o.describe()}" + (f"   # {o.note}" if o.note else ""))
        return "\n".join(lines)


# ---------------------------------------------------------------- apply / undo
ProgressFn = Callable[[int, int, str], None]


class ApplyError(Exception):
    pass


def _sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def _move_no_overwrite(src: str, dst: str) -> None:
    if os.path.lexists(long_path(dst)):
        raise ApplyError(f"refusing to overwrite {dst}")
    os.makedirs(long_path(os.path.dirname(dst)), exist_ok=True)
    try:
        os.rename(long_path(src), long_path(dst))   # same volume: atomic, fails if dst exists
    except OSError as e:
        if getattr(e, "winerror", None) == 17 or e.errno == 18:  # different drive
            shutil.copy2(long_path(src), long_path(dst))
            os.remove(long_path(src))
        else:
            raise


def _write_no_overwrite(dst: str, data: bytes) -> None:
    os.makedirs(long_path(os.path.dirname(dst)), exist_ok=True)
    with open(long_path(dst), "xb") as f:  # 'x' = fail if exists
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _remove_empty_parents(path: str, stop: str) -> None:
    d = os.path.dirname(path)
    stop_k = norm_path(stop)
    while d and norm_path(d).startswith(stop_k) and norm_path(d) != stop_k:
        try:
            os.rmdir(long_path(d))
        except OSError:
            return
        d = os.path.dirname(d)


def _jrel(path: str, root: str) -> str:
    """Journal form of a path: relative to the root when inside it, absolute otherwise
    (os.path.join(root, absolute) gives the absolute path back on undo)."""
    try:
        r = os.path.relpath(path, root)
    except ValueError:      # another drive
        return os.path.abspath(path)
    return os.path.abspath(path) if r.startswith("..") else r


class LibraryBusy(ApplyError):
    pass


LOCK_STALE_SECONDS = 30 * 60


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        k.CloseHandle(h)


@contextmanager
def library_lock(root: str, who: str = "the desktop app"):
    """Only one program changes the library at a time (the desktop app and the Discord bot
    may both be running, even on different PCs through a shared folder)."""
    ensure_app_dir(root)
    path = os.path.join(root, APP_DIR_NAME, "busy.lock")
    me = {"who": who, "host": socket.gethostname(), "pid": os.getpid(), "time": time.time()}
    for attempt in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                with open(path, encoding="utf-8") as f:
                    other = json.load(f)
            except (OSError, ValueError):
                other = {}
            age = time.time() - float(other.get("time", 0) or 0)
            stale = age > LOCK_STALE_SECONDS or (
                other.get("host") == me["host"] and not _pid_alive(int(other.get("pid", 0) or 0)))
            if stale and attempt == 0:
                try:
                    os.remove(path)
                except OSError:
                    pass
                continue
            raise LibraryBusy(f"{other.get('who', 'Another program')} is changing the library right now. "
                              "Try again in a minute.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(me, f)
        break
    try:
        yield
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def apply_plan(plan: Plan, progress: ProgressFn | None = None) -> str:
    """Execute a plan under the library lock. Returns the journal id."""
    with library_lock(plan.root, "the Discord bot" if plan.source == "discord" else "the desktop app"):
        return _apply_plan(plan, progress)


def _apply_plan(plan: Plan, progress: ProgressFn | None = None) -> str:
    """Execute a plan. Returns the journal id. Stops at the first error (already-done ops stay journaled)."""
    problems = plan.validate()
    if problems:
        raise ApplyError("Plan failed validation:\n" + "\n".join(problems[:20]))
    ensure_app_dir(plan.root)
    jd = journal_dir(plan.root)
    os.makedirs(jd, exist_ok=True)
    jid = plan.session
    meta = {"id": jid, "title": plan.title, "created": _dt.datetime.now().isoformat(timespec="seconds"),
            "planned_ops": len(plan.ops), "counts": plan.counts(), "status": "running",
            "source": plan.source}
    meta_path = os.path.join(jd, f"{jid}.meta.json")
    jpath = os.path.join(jd, f"{jid}.jsonl")

    def write_meta():
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)

    write_meta()
    done = 0
    try:
        with open(jpath, "a", encoding="utf-8") as jf:
            for i, o in enumerate(plan.ops):
                if progress:
                    progress(i + 1, len(plan.ops), o.describe())
                rec = {"kind": o.kind, "dst": _jrel(o.dst, plan.root), "category": o.category}
                if o.kind == "move":
                    _move_no_overwrite(o.src, o.dst)
                    rec["src"] = _jrel(o.src, plan.root)
                elif o.kind == "write":
                    _write_no_overwrite(o.dst, o.data or b"")
                    rec["sha1"] = _sha1(o.data or b"")
                elif o.kind == "mkdir":
                    os.makedirs(long_path(o.dst), exist_ok=False)
                elif o.kind == "rmdir":
                    os.rmdir(long_path(o.dst))  # only succeeds when empty
                jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                jf.flush()
                os.fsync(jf.fileno())
                done += 1
        meta["status"] = "applied"
    except Exception as e:
        meta["status"] = "partial"
        meta["error"] = f"{type(e).__name__}: {e}"
        raise ApplyError(f"Stopped after {done} of {len(plan.ops)} operations: {e}\n"
                         f"Everything done so far is in the undo log ({jid}).") from e
    finally:
        meta["applied_ops"] = done
        write_meta()
    return jid


def list_journals(root: str) -> list[dict]:
    jd = journal_dir(root)
    out = []
    if not os.path.isdir(jd):
        return out
    for fn in os.listdir(jd):
        if fn.endswith(".meta.json"):
            try:
                with open(os.path.join(jd, fn), encoding="utf-8") as f:
                    out.append(json.load(f))
            except (OSError, ValueError):
                pass
    out.sort(key=lambda m: m.get("id", ""), reverse=True)
    return out


def undo_journal(root: str, jid: str, progress: ProgressFn | None = None, who: str = "the desktop app") -> list[str]:
    """Reverse a journal, newest op first. Returns a list of problems (ops it could not reverse)."""
    with library_lock(root, who):
        return _undo_journal(root, jid, progress)


def _undo_journal(root: str, jid: str, progress: ProgressFn | None = None) -> list[str]:
    jd = journal_dir(root)
    jpath = os.path.join(jd, f"{jid}.jsonl")
    with open(jpath, encoding="utf-8") as f:
        recs = [json.loads(l) for l in f if l.strip()]
    problems: list[str] = []
    undo_q = f"undo-{jid}"
    for i, r in enumerate(reversed(recs)):
        if progress:
            progress(i + 1, len(recs), f"undo {r['kind']} {r['dst']}")
        dst = os.path.join(root, r["dst"])
        try:
            if r["kind"] == "move":
                src = os.path.join(root, r["src"])
                if not os.path.lexists(long_path(dst)):
                    problems.append(f"cannot move back, file is gone: {dst}")
                    continue
                if os.path.lexists(long_path(src)):
                    problems.append(f"cannot move back, something is already at {src}")
                    continue
                _move_no_overwrite(dst, src)
                if r.get("category") == "quarantine":
                    _remove_empty_parents(dst, quarantine_root(root))
                elif r.get("category") in ("import", "consolidate"):
                    _remove_empty_parents(dst, root)   # drop now-empty Library\Artist\Album folders
            elif r["kind"] == "write":
                if not os.path.exists(long_path(dst)):
                    continue
                with open(long_path(dst), "rb") as f:
                    same = _sha1(f.read()) == r.get("sha1")
                if same:
                    os.remove(long_path(dst))   # a file this app generated, unchanged since
                else:  # edited after we wrote it: keep it, but out of the way
                    _move_no_overwrite(dst, quarantine_target(root, undo_q, dst))
            elif r["kind"] == "mkdir":
                try:
                    os.rmdir(long_path(dst))
                except OSError:
                    pass
            elif r["kind"] == "rmdir":
                os.makedirs(long_path(dst), exist_ok=True)
        except Exception as e:
            problems.append(f"{r['kind']} {dst}: {e}")
    meta_path = os.path.join(jd, f"{jid}.meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        meta = {"id": jid}
    meta["status"] = "undone" if not problems else "undo-partial"
    meta["undo_problems"] = problems[:50]
    meta["undone_at"] = _dt.datetime.now().isoformat(timespec="seconds")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    return problems


# ---------------------------------------------------------------- quarantine
@dataclass
class QuarantineItem:
    session: str
    qpath: str        # where it is now
    original: str     # where it came from
    size: int


def list_quarantine(root: str) -> list[QuarantineItem]:
    """Every file in the quarantine, with its original location (from the journals)."""
    qroot = quarantine_root(root)
    if not os.path.isdir(qroot):
        return []
    origin: dict[str, str] = {}
    jd = journal_dir(root)
    if os.path.isdir(jd):
        for fn in os.listdir(jd):
            if fn.endswith(".jsonl"):
                with open(os.path.join(jd, fn), encoding="utf-8") as f:
                    for l in f:
                        try:
                            r = json.loads(l)
                        except ValueError:
                            continue
                        if r.get("kind") == "move" and r.get("category") == "quarantine":
                            origin[norm_path(os.path.join(root, r["dst"]))] = os.path.join(root, r["src"])
    items = []
    for session in sorted(os.listdir(qroot)):
        sdir = os.path.join(qroot, session)
        if not os.path.isdir(sdir):
            continue
        for dp, _, files in os.walk(sdir):
            for fn in files:
                q = os.path.join(dp, fn)
                orig = origin.get(norm_path(q)) or os.path.join(root, os.path.relpath(q, sdir))
                try:
                    size = os.path.getsize(long_path(q))
                except OSError:
                    size = 0
                items.append(QuarantineItem(session, q, orig, size))
    return items


def restore_plan(root: str, items: list[QuarantineItem]) -> Plan:
    plan = Plan(title=f"Restore {len(items)} file(s) from quarantine", root=root)
    taken: set[str] = set()
    for it in items:
        dst = it.original
        base, ext = os.path.splitext(dst)
        n = 1
        while os.path.lexists(long_path(dst)) or norm_path(dst) in taken:
            n += 1
            dst = f"{base} (restored {n}){ext}"
        taken.add(norm_path(dst))
        plan.move(it.qpath, dst, "restore",
                  note="" if dst == it.original else "original location is taken; restored next to it")
    return plan


def empty_quarantine(root: str, items: list[QuarantineItem], to_recycle_bin: bool = True) -> list[str]:
    """Delete quarantined files. Recycle Bin by default. Caller must have asked the user."""
    problems = []
    send2trash = None
    if to_recycle_bin:
        from send2trash import send2trash
    for it in items:
        try:
            if send2trash:
                send2trash(it.qpath)
            else:
                os.remove(long_path(it.qpath))
            _remove_empty_parents(it.qpath, quarantine_root(root))
        except Exception as e:
            problems.append(f"{it.qpath}: {e}")
    return problems
