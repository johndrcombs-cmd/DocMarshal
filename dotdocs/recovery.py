"""Self-contained state snapshots. Application code never restores over a live profile."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import getpass
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import sys
import traceback

from backup_dot_pilot import create_backup, _sha256, _validate_jsonl
from .onboarding import integrations
from .review import load_review_session

VERSION = (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip()
REQUIRED = {"fleet.db", "config.json"}
ALLOWED = REQUIRED | {"manual_assets.json", "active_review.json", "audit.jsonl", "docmarshal.local.json", "activity.jsonl"}


def backup_folder(config_path, prefs):
    config_path = Path(config_path).resolve()
    root = Path(prefs["backup_root"] or config_path.parent / "Backups")
    # Never expire a different profile's snapshots when a shared folder is chosen.
    key = hashlib.sha256(str(config_path).casefold().encode()).hexdigest()[:12]
    return root / ("DocMarshal-" + key)


def read_manifest(folder):
    path = folder / "manifest.json"
    if path.is_symlink() or folder.is_symlink() or folder.resolve() != folder.parent.resolve() / folder.name:
        raise ValueError("Choose a regular snapshot directory.")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("application") != "DocMarshal" or manifest.get("schema_version") != 1 or manifest.get("status") != "complete":
        raise ValueError("Not a complete DocMarshal snapshot.")
    if not isinstance(manifest.get("files"), dict) or not REQUIRED <= set(manifest["files"]) <= ALLOWED:
        raise ValueError("Invalid snapshot file list.")
    datetime.fromisoformat(manifest["created_at"])
    return manifest


def snapshots(config_path, prefs):
    root = backup_folder(config_path, prefs)
    rows = []
    if not root.is_dir():
        return rows
    for folder in root.iterdir():
        try:
            if not folder.is_dir() or folder.name.startswith("."):
                continue
            manifest = read_manifest(folder)
            rows.append((manifest["created_at"][:19].replace("T", "  "), folder.name, "State snapshot", folder))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return sorted(rows, reverse=True)


def backup(config_path, config, prefs, *, daily=False):
    root = backup_folder(config_path, prefs)
    review = Path(config["scan_review"])
    if not review.is_dir():
        raise FileNotFoundError("Review directory unavailable. Check storage before backing up.")
    if daily:
        previous = snapshots(config_path, prefs)
        if previous and previous[0][0][:10] == date.today().isoformat():
            verify_snapshot(previous[0][-1])
            return previous[0][-1]
    db = Path(config["fleet_database"])
    paths = {"manual_assets.json": Path(config.get("manual_assets_registry") or db.with_name("manual_assets.json")),
             "docmarshal.local.json": Path(config_path).with_name("docmarshal.local.json"),
             "active_review.json": review / "active_review.json"}
    logs = {key: review / key for key in ("audit.jsonl", "activity.jsonl")}
    if paths["active_review.json"].exists():
        load_review_session(paths["active_review.json"])
    if not db.is_file():
        raise FileNotFoundError("Database unavailable")
    folder = create_backup(backup_root=root, json_files={"config.json": config_path, **{
        name: path for name, path in paths.items() if path.is_file()}},
        jsonl_files={name: path for name, path in logs.items() if path.is_file()},
        sqlite_files={"fleet.db": db}, retention_days=int(prefs["retention_days"]))
    verify_snapshot(folder)
    return folder


def check_db(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed.")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("The database contains broken references.")
        db.execute("SELECT normalized_unit FROM units LIMIT 1")
    return "Database integrity and foreign keys verified."


def verify_snapshot(folder):
    folder = Path(folder)
    files = read_manifest(folder)["files"]
    for name, info in files.items():
        path = folder / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size != info["size"] or _sha256(path) != info["sha256"]:
            raise ValueError(f"Snapshot verification failed for {name}")
        if name == "fleet.db":
            check_db(path)
        elif name == "active_review.json":
            load_review_session(path)
        elif name.endswith(".jsonl"):
            _validate_jsonl(path.read_bytes(), path)
        else:
            json.loads(path.read_text(encoding="utf-8-sig"))
    return files


def restore_copy(snapshot, destination):
    """Extract verified bytes into an unused directory. Keep source paths inert."""
    snapshot, destination = Path(snapshot), Path(destination)
    if destination.exists():
        raise FileExistsError("Choose a new recovery folder.")
    files = verify_snapshot(snapshot)
    with TemporaryDirectory(dir=destination.parent, prefix=".restore-") as tmp:
        folder = Path(tmp)
        for name, info in files.items():
            output = folder / ("original-config.json" if name == "config.json" else name)
            shutil.copyfile(snapshot / name, output)
            if _sha256(output) != info["sha256"]:
                raise ValueError(f"Restore verification failed for {name}")
        check_db(folder / "fleet.db")
        folder.rename(destination)
    return destination


def activity(review, action, detail=""):
    event = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "user": getpass.getuser(),
             "action": action, "detail": detail}
    with (Path(review) / "activity.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event) + "\n")


def error_record(review, error):
    """Store only exception types and code locations, excluding values or document names."""
    try:
        target = Path(review) / "errors.jsonl"
        report = {"at": datetime.now(timezone.utc).isoformat(), "error": type(error).__name__,
                  "frames": [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(error.__traceback__)]}
        with target.open("a", encoding="utf-8") as file:
            file.write(json.dumps(report) + "\n")
    except OSError:
        pass


def diagnostics(review):
    report = {"version": VERSION, "platform": platform.system(), "release": platform.release(),
              "python": platform.python_version(), "packaged": bool(getattr(sys, "frozen", False)),
              "integrations": integrations(), "errors": []}
    path = Path(review) / "errors.jsonl"
    if path.is_file():
        from collections import deque
        with path.open(encoding="utf-8") as file:
            for line in deque(file, maxlen=30):
                try:
                    record = json.loads(line)
                    report["errors"].append({key: record[key] for key in ("at", "error", "frames")})
                except (TypeError, ValueError, KeyError):
                    continue
    return report
