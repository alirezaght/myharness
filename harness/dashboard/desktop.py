"""Task-owned Claude preview entries and same-URL external fallback."""

import argparse
import hashlib
import json
import math
import os
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from harness.dashboard.launch import _open


def _unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON keys are unsupported")
        result[key] = value
    return result


def _reject_constant(value: str):
    raise ValueError(f"non-JSON numeric constant {value}")


def _preserved_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or Decimal(str(number)) != Decimal(value):
        raise ValueError("JSON number cannot be preserved by this helper")
    return number


def loopback_url(value: str, *, origin_only: bool = False) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise ValueError("invalid dashboard URL") from error
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or not port
        or parsed.username is not None
        or parsed.password is not None
        or "#" in value
        or (origin_only and (parsed.path not in ("", "/") or "?" in value))
        or any(ord(char) < 33 for char in value)
    ):
        raise ValueError("expected observed http://127.0.0.1:<port> dashboard URL")
    return f"http://127.0.0.1:{port}" if origin_only else value


@contextmanager
def _configuration(project: Path, *, create: bool):
    root = project.resolve(strict=True)
    directory = root / ".claude"
    if directory.is_symlink():
        raise ValueError("refusing symlinked .claude directory")
    if create:
        directory.mkdir(exist_ok=True)
    path = directory / "launch.json"
    if not directory.is_dir():
        raise ValueError("preview configuration directory is missing")
    lock = directory / ".harness-preview.lock"
    if lock.exists() or lock.is_symlink():
        raise ValueError("another preview helper lock exists; leaving it intact")
    if path.is_symlink():
        raise ValueError("refusing symlinked launch.json")
    if path.exists() and not path.is_file():
        raise ValueError("launch.json is not a regular file")
    raw = path.read_bytes() if path.exists() else None
    try:
        data = (
            json.loads(
                raw,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
                parse_float=_preserved_float,
            )
            if raw is not None
            else {"version": "0.0.1", "configurations": []}
        )
    except (ValueError, UnicodeError) as error:
        raise ValueError("launch.json is unsupported or malformed; leaving it intact") from error
    if isinstance(data, dict):
        data.setdefault("configurations", [])
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("configurations"), list)
        or not all(isinstance(item, dict) for item in data["configurations"])
    ):
        raise ValueError("unsupported launch.json configuration shape")
    yield path, raw, data


def _secure(path: Path, mode: int) -> None:
    """Clear inherited ACLs before any configuration bytes enter private storage."""
    if sys.platform == "darwin":
        result = subprocess.run(["/bin/chmod", "-N", str(path)], capture_output=True, check=False)
        if result.returncode:
            raise OSError("cannot clear preview storage ACL; leaving configuration intact")
    elif sys.platform.startswith("linux"):
        for attribute in ("system.posix_acl_access", "system.posix_acl_default"):
            if attribute in os.listxattr(path):
                os.removexattr(path, attribute)
        if any(name.startswith("system.posix_acl_") for name in os.listxattr(path)):
            raise OSError("cannot clear preview storage ACL; leaving configuration intact")
    else:
        raise OSError("unsupported preview storage access metadata; use external fallback")
    os.chmod(path, mode)
    metadata = path.stat()
    if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != mode:
        raise OSError("cannot restrict preview storage to its owner")


def _publish(path: Path, before: bytes | None, payload: bytes | None) -> Path | None:
    """Capture the actual displaced inode and never replace a competing name.

    Captures remain private: another editor may write to that inode after its
    rename. Such edits are recoverable there, not merged into the active config.
    """
    if before is not None and path.lstat().st_uid != os.geteuid():
        raise ValueError("refusing to transform configuration owned by another user")
    directory = Path(tempfile.mkdtemp(prefix="harness-preview-recovery-"))
    captured = None
    temporary = directory / "payload.json"
    try:
        _secure(directory, 0o700)
        if directory.stat().st_dev != path.parent.stat().st_dev:
            raise ValueError("private recovery storage is on another filesystem; config unchanged")
        if payload is not None:
            descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                _secure(temporary, 0o600)
                handle.write(payload)
        if before is not None:
            displaced = directory / "launch.json"
            os.rename(path, displaced)
            captured = displaced  # Set only after the actual rename succeeded.
            if (
                captured.is_symlink()
                or not captured.is_file()
                or captured.lstat().st_uid != os.geteuid()
                or captured.read_bytes() != before
            ):
                raise ValueError("launch.json changed during preview update")
        if payload is not None:
            os.link(temporary, path)  # Atomic no-clobber publication.
        return captured
    except (OSError, ValueError) as error:
        if captured is not None:
            try:
                os.link(captured, path, follow_symlinks=False)
            except OSError:
                pass  # Never replace a winner; the actual captured inode remains recoverable.
            raise ValueError(
                f"{error}; displaced configuration retained privately at {captured}"
            ) from error
        raise
    finally:
        if temporary.exists():
            temporary.unlink()
        if captured is None:
            directory.rmdir()


def _write(path: Path, before: bytes | None, data: dict) -> tuple[bytes, Path | None]:
    payload = (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    return payload, _publish(path, before, payload)


def prepare_preview(project: Path, task: str, origin: str) -> dict:
    origin = loopback_url(origin, origin_only=True)
    if not task.strip():
        raise ValueError("task identity is required")
    name = "harness-dashboard-" + hashlib.sha256(task.encode()).hexdigest()[:16]
    entry = {"name": name, "url": origin}
    with _configuration(project, create=True) as (path, raw, data):
        matches = [item for item in data["configurations"] if item.get("name") == name]
        if matches and matches != [entry]:
            raise ValueError("preview name belongs to a different configuration; leaving it intact")
        if not matches:
            data["configurations"].append(entry)
            written, captured = _write(path, raw, data)
        else:
            written, captured = raw, None
        return {
            "project": str(project.resolve()),
            "entry": entry,
            "added": not matches,
            "preserved_config": str(captured) if captured else None,
            "created_file_sha256": hashlib.sha256(written).hexdigest() if raw is None else None,
        }


def remove_preview(receipt: dict) -> tuple[bool, Path | None]:
    entry = receipt["entry"]
    if not receipt["added"]:
        return False, None
    if (
        set(entry) != {"name", "url"}
        or not entry["name"].startswith("harness-dashboard-")
        or loopback_url(entry["url"], origin_only=True) != entry["url"]
    ):
        raise ValueError("invalid owned preview receipt")
    with _configuration(Path(receipt["project"]), create=False) as (path, raw, data):
        matches = [item for item in data["configurations"] if item.get("name") == entry["name"]]
        if matches != [entry]:
            return False, None
        data["configurations"].remove(entry)
        if receipt.get("created_file_sha256") == hashlib.sha256(raw).hexdigest():
            captured = _publish(path, raw, None)
        else:
            _, captured = _write(path, raw, data)
        return True, captured


def add_desktop_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "dashboard-desktop", help="prepare preview or open an observed URL"
    )
    actions = parser.add_subparsers(dest="desktop_action", required=True)
    prepare = actions.add_parser("prepare-claude", help="add task-owned URL-only preview entry")
    prepare.add_argument("--project", type=Path, required=True)
    prepare.add_argument("--task", required=True)
    prepare.add_argument("--origin", required=True)
    cleanup = actions.add_parser("cleanup-claude", help="remove only the unchanged owned entry")
    cleanup.add_argument("--receipt", type=Path, required=True)
    external = actions.add_parser("external", help="open the same dashboard URL in a local browser")
    external.add_argument("url")
    external.add_argument(
        "--remote", action="store_true", help="report inaccessible remote loopback"
    )
    external.add_argument(
        "--no-browser", action="store_true", help="preserve explicit no-browser choice"
    )
    parser.set_defaults(handler=cmd_desktop)


def cmd_desktop(args: argparse.Namespace) -> int:
    try:
        if args.desktop_action == "prepare-claude":
            print(json.dumps(prepare_preview(args.project, args.task, args.origin)))
        elif args.desktop_action == "cleanup-claude":
            removed, captured = remove_preview(json.loads(args.receipt.read_text()))
            print("preview entry removed" if removed else "preview entry changed; left intact")
            if captured is not None:
                print(f"displaced configuration retained privately at {captured}")
        else:
            url = loopback_url(args.url)
            if args.no_browser:
                print(f"browser opening disabled; dashboard: {url}")
            elif args.remote:
                print("remote loopback is not accessible on your desktop; continue with the CLI")
                return 1
            elif not _open(url):
                print(f"could not open a browser; open {url} yourself")
                return 1
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"dashboard desktop unavailable: {error}")
        return 1
