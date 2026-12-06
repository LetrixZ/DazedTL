"""Cross-platform SaveGuard: snapshots and restores declared external save
paths and HKCU registry keys around a Visual QA / screen-proof tour.

Refuses filesystem roots, user home root, system directories, symlinks, and
any registry hive or shallow key above ``HKCU\\Software\\<Vendor>\\<App>``.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dazedtl import system

BACKUP_ROOT = "screen-proof/save-backups"
MANIFEST = "manifest.json"
VERSION = 1

_SYSTEM_DIRS_WIN = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "system volume information",
    "users",
}
_SYSTEM_ROOTS_POSIX = {
    "/",
    "/bin",
    "/boot",
    "/dev",
    "/etc",
    "/home",
    "/lib",
    "/lib64",
    "/opt",
    "/proc",
    "/root",
    "/run",
    "/sbin",
    "/srv",
    "/sys",
    "/tmp",
    "/usr",
    "/var",
}
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def _safe_id(value: str, label: str) -> str:
    if (
        not isinstance(value, str)
        or not _SAFE_SEGMENT_RE.fullmatch(value)
        or value in {".", ".."}
    ):
        raise ValueError(f"Unsafe {label}: {value!r}")
    return value


def validate_save_path(raw: str | Path) -> Path:
    """Validate and resolve a declared external save file or directory path.

    Refuses roots, user home root, system directories, and symlinks.
    """
    text = str(raw).strip()
    if not text or "\0" in text:
        raise ValueError("Declared save path is empty or invalid.")
    expanded = Path(os.path.expandvars(os.path.expanduser(text)))
    if not expanded.is_absolute():
        raise ValueError(f"Declared save path must be absolute: {raw!r}")
    if expanded.is_symlink():
        raise ValueError(f"Declared save path cannot be a symlink: {expanded}")
    resolved = Path(os.path.realpath(expanded))

    # Refuse filesystem root (e.g. "/" or "C:\\").
    if resolved == resolved.parent:
        raise ValueError(f"Refusing filesystem root as save path: {resolved}")

    # Refuse user home root itself.
    home = Path(os.path.realpath(Path.home()))
    if os.path.normcase(str(resolved)) == os.path.normcase(str(home)):
        raise ValueError(f"Refusing user home root as save path: {resolved}")

    # Refuse temp root itself.
    tmp = Path(os.path.realpath(tempfile.gettempdir()))
    if os.path.normcase(str(resolved)) == os.path.normcase(str(tmp)):
        raise ValueError(f"Refusing temp root as save path: {resolved}")

    if os.name == "nt":
        parts = resolved.parts  # ('C:\\', 'Users', 'Name', ...)
        if len(parts) == 2 and parts[1].casefold() in _SYSTEM_DIRS_WIN:
            raise ValueError(
                f"Refusing Windows system directory as save path: {resolved}"
            )
        if len(parts) >= 2 and parts[1].casefold() == "windows":
            raise ValueError(f"Refusing Windows directory as save path: {resolved}")
    else:
        pos = resolved.as_posix()
        if pos in _SYSTEM_ROOTS_POSIX:
            raise ValueError(f"Refusing system directory as save path: {resolved}")

    return resolved


def validate_registry_key(raw: str) -> str:
    """Validate a Windows registry key, requiring ``HKCU\\Software\\<Vendor>\\<App>``."""
    text = str(raw).strip().replace("/", "\\")
    if not text or "\0" in text:
        raise ValueError("Declared registry key is empty or invalid.")
    if text.upper().startswith("HKEY_CURRENT_USER\\"):
        text = "HKCU\\" + text[len("HKEY_CURRENT_USER\\") :]
    parts = [p for p in text.split("\\") if p]
    if (
        len(parts) < 4
        or parts[0].upper() != "HKCU"
        or parts[1].casefold() != "software"
    ):
        raise ValueError(
            f"Registry key must be under HKCU\\Software\\<Vendor>\\<App>: {raw!r}"
        )
    if any(p in {".", ".."} for p in parts):
        raise ValueError(f"Registry key contains invalid segment: {raw!r}")
    return "\\".join(["HKCU", "Software", *parts[2:]])


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with system.open_read(path) as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _snapshot_tree(src: Path, dst: Path) -> dict[str, str]:
    """Copy directory *src* to *dst* and return ``{rel_posix: sha256}``."""
    hashes: dict[str, str] = {}
    dst.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src):
        here = Path(root)
        dirs[:] = [d for d in dirs if not (here / d).is_symlink()]
        rel_dir = here.relative_to(src)
        (dst / rel_dir).mkdir(parents=True, exist_ok=True)
        for name in files:
            s_file = here / name
            if s_file.is_symlink() or not s_file.is_file():
                continue
            d_file = dst / rel_dir / name
            shutil.copy2(s_file, d_file)
            rel_posix = (rel_dir / name).as_posix()
            hashes[rel_posix] = _sha256_file(s_file)
    return hashes


def _export_winreg_key(subkey_path: str) -> dict[str, Any] | None:
    """Recursively export an HKCU subkey, or None if it does not exist."""
    if os.name != "nt":
        return None
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey_path, 0, winreg.KEY_READ)
    except FileNotFoundError:
        return None

    with key:
        values: list[dict[str, Any]] = []
        idx = 0
        while True:
            try:
                name, val, vtype = winreg.EnumValue(key, idx)
                if isinstance(val, bytes):
                    encoded: Any = base64.b64encode(val).decode("ascii")
                    is_bytes = True
                else:
                    encoded = val
                    is_bytes = False
                values.append(
                    {"name": name, "type": vtype, "value": encoded, "bytes": is_bytes}
                )
                idx += 1
            except OSError:
                break
        subkeys: dict[str, Any] = {}
        idx = 0
        while True:
            try:
                sub = winreg.EnumKey(key, idx)
                child = _export_winreg_key(f"{subkey_path}\\{sub}")
                if child is not None:
                    subkeys[sub] = child
                idx += 1
            except OSError:
                break
    return {"values": values, "subkeys": subkeys}


def _delete_winreg_tree(subkey_path: str) -> None:
    if os.name != "nt":
        return
    import winreg

    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            subkey_path,
            0,
            winreg.KEY_READ | winreg.KEY_WRITE,
        )
    except FileNotFoundError:
        return

    with key:
        while True:
            try:
                sub = winreg.EnumKey(key, 0)
            except OSError:
                break
            _delete_winreg_tree(f"{subkey_path}\\{sub}")
    parent, _, leaf = subkey_path.rpartition("\\")
    with (
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, parent, 0, winreg.KEY_WRITE) as pkey,
        contextlib.suppress(FileNotFoundError),
    ):
        winreg.DeleteKey(pkey, leaf)


def _import_winreg_tree(subkey_path: str, data: dict[str, Any]) -> None:
    if os.name != "nt":
        return
    import winreg

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, subkey_path, 0, winreg.KEY_WRITE
    ) as key:
        for item in data.get("values") or []:
            val = (
                base64.b64decode(item["value"]) if item.get("bytes") else item["value"]
            )
            winreg.SetValueEx(key, item["name"], 0, item["type"], val)
    for sub_name, sub_data in (data.get("subkeys") or {}).items():
        _import_winreg_tree(f"{subkey_path}\\{sub_name}", sub_data)


class SaveGuard:
    """Snapshots and restores declared external save paths and HKCU keys."""

    @staticmethod
    def snapshot(
        workspace: str | Path,
        project_id: str,
        run_id: str,
        paths: Sequence[str | Path] = (),
        registry_keys: Sequence[str] = (),
    ) -> Path:
        """Snapshot declared *paths* and *registry_keys* into *workspace*."""
        pid = _safe_id(project_id, "project_id")
        rid = _safe_id(run_id, "run_id")
        validated_paths = [validate_save_path(p) for p in paths]
        validated_regs = [validate_registry_key(k) for k in registry_keys]

        backup_dir = Path(workspace) / BACKUP_ROOT / pid / rid
        backup_dir.mkdir(parents=True, exist_ok=True)
        files_root = backup_dir / "files"
        files_root.mkdir(exist_ok=True)

        path_entries: list[dict[str, Any]] = []
        for idx, target in enumerate(validated_paths):
            slot = files_root / str(idx)
            if target.is_dir():
                hashes = _snapshot_tree(target, slot)
                path_entries.append(
                    {
                        "path": str(target),
                        "kind": "dir",
                        "existed": True,
                        "hashes": hashes,
                    }
                )
            elif target.is_file():
                slot.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, slot / target.name)
                path_entries.append(
                    {
                        "path": str(target),
                        "kind": "file",
                        "existed": True,
                        "sha256": _sha256_file(target),
                    }
                )
            else:
                path_entries.append(
                    {"path": str(target), "kind": "missing", "existed": False}
                )

        reg_entries: list[dict[str, Any]] = []
        for full_key in validated_regs:
            subkey = full_key[len("HKCU\\") :]
            exported = _export_winreg_key(subkey)
            reg_entries.append(
                {
                    "key": full_key,
                    "subkey": subkey,
                    "existed": exported is not None,
                    "data": exported,
                }
            )

        manifest = {
            "version": VERSION,
            "project_id": pid,
            "run_id": rid,
            "paths": path_entries,
            "registry": reg_entries,
        }
        system.write_json(backup_dir / MANIFEST, manifest)
        return backup_dir

    @staticmethod
    def restore(backup_dir: str | Path) -> bool:
        """Restore a snapshot from *backup_dir*, verifying before removing backup.

        Returns True if a manifest was found and restored cleanly.
        """
        bdir = Path(backup_dir)
        manifest_path = bdir / MANIFEST
        if not manifest_path.is_file():
            return False

        manifest = json.loads(system.read_bytes(manifest_path).decode("utf-8"))
        if not isinstance(manifest, dict) or manifest.get("version") != VERSION:
            raise ValueError(f"Invalid SaveGuard manifest: {manifest_path}")

        files_root = bdir / "files"
        for idx, entry in enumerate(manifest.get("paths") or []):
            target = validate_save_path(entry["path"])
            existed = bool(entry.get("existed"))
            kind = entry.get("kind")
            slot = files_root / str(idx)

            if not existed:
                if target.is_dir():
                    system.remove_tree(target, ignore_errors=False)
                elif target.is_file() or target.is_symlink():
                    system.unlink(target, missing_ok=True)
                continue

            if kind == "file":
                src_file = slot / target.name
                expected_hash = entry.get("sha256")
                if target.is_dir():
                    system.remove_tree(target, ignore_errors=False)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, target)
                if expected_hash and _sha256_file(target) != expected_hash:
                    raise RuntimeError(
                        f"SaveGuard verification failed for restored file {target}"
                    )
            elif kind == "dir":
                if target.is_file():
                    system.unlink(target, missing_ok=True)
                elif target.is_dir():
                    system.remove_tree(target, ignore_errors=False)
                target.mkdir(parents=True, exist_ok=True)
                expected_hashes = entry.get("hashes") or {}
                for rel_posix, expected_hash in expected_hashes.items():
                    src_file = slot / rel_posix
                    dst_file = target / rel_posix
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_file, dst_file)
                    if _sha256_file(dst_file) != expected_hash:
                        raise RuntimeError(
                            f"SaveGuard verification failed for restored file {dst_file}"
                        )

        for reg in manifest.get("registry") or []:
            subkey = reg["subkey"]
            _delete_winreg_tree(subkey)
            if reg.get("existed") and reg.get("data") is not None:
                _import_winreg_tree(subkey, reg["data"])

        system.remove_tree(bdir, ignore_errors=True)
        return True

    @staticmethod
    def sweep(workspace: str | Path) -> list[str]:
        """Recover any interrupted SaveGuard snapshots left in *workspace*."""
        base = Path(workspace) / BACKUP_ROOT
        if not base.is_dir() or base.is_symlink():
            return []
        notes: list[str] = []
        for proj_dir in sorted(base.iterdir()):
            if not proj_dir.is_dir() or proj_dir.is_symlink():
                continue
            for run_dir in sorted(proj_dir.iterdir()):
                if not run_dir.is_dir() or run_dir.is_symlink():
                    continue
                try:
                    if SaveGuard.restore(run_dir):
                        notes.append(f"restored:{proj_dir.name}/{run_dir.name}")
                except (OSError, ValueError, RuntimeError) as exc:
                    notes.append(f"error:{proj_dir.name}/{run_dir.name}:{exc}")
            with contextlib.suppress(OSError):
                if not any(proj_dir.iterdir()):
                    system.rmdir(proj_dir, ignore_errors=True)
        return notes
