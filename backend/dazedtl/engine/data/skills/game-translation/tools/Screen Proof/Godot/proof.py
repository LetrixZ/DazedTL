#!/usr/bin/env python3
"""Copy-only Godot 4 screen-proof / Visual QA driver installer and save detector.

    python -I proof.py install <copy> [--pck <rel>] [--exe <rel>]
    python -I proof.py saves <game_or_copy> [--pck <rel>] [--exe <rel>]

Only operates on a copy (for ``install``) or inspects unpacked metadata (for
``saves``). Never writes outside the target copy.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROBE_TEMPLATE = HERE / "probe.gd"
GODOT_TOOLS_DIR = HERE.parents[1] / "C++" / "Godot"
DAZEDTL_BACKEND_PARENT = HERE.parents[5]
AUTOLOAD_KEY = "autoload/DazedTLVisualQaProbe"
PROBE_RES_NAME = "_dazedtl_visual_qa_probe.gd"
AUTOLOAD_VALUE = f"*res://{PROBE_RES_NAME}"
ECFG_MAGIC = b"ECFG"
VARIANT_BOOL = 1
VARIANT_STRING = 4


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load module {name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _screen_proof():
    if str(DAZEDTL_BACKEND_PARENT) not in sys.path:
        sys.path.insert(0, str(DAZEDTL_BACKEND_PARENT))
    from dazedtl.translation import screen_proof

    return screen_proof


def _pck_tools():
    unpack_mod = _load_module("_dtl_unpack_godot_pck", GODOT_TOOLS_DIR / "unpack_godot_pck.py")
    pack_mod = _load_module("_dtl_pack_godot_pck", GODOT_TOOLS_DIR / "pack_godot_pck.py")
    return unpack_mod, pack_mod


# ---------------------------------------------------------------------------
# Godot ECFG (project.binary) & project.godot helpers
# ---------------------------------------------------------------------------


def parse_ecfg(data: bytes) -> list[tuple[str, bytes]]:
    """Parse Godot ``project.binary`` (ECFG) into ``[(key, raw_variant_bytes)]``."""
    if len(data) < 8 or data[:4] != ECFG_MAGIC:
        raise ValueError("Not a valid Godot ECFG (project.binary) file.")
    count = struct.unpack_from("<I", data, 4)[0]
    pos = 8
    entries: list[tuple[str, bytes]] = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise ValueError("Truncated ECFG key length.")
        key_len = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + key_len + 4 > len(data):
            raise ValueError("Truncated ECFG key/value header.")
        key = data[pos : pos + key_len].decode("utf-8")
        pos += key_len
        val_len = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + val_len > len(data):
            raise ValueError(f"Truncated ECFG value for {key!r}.")
        val_blob = data[pos : pos + val_len]
        pos += val_len
        entries.append((key, val_blob))
    return entries


def encode_ecfg(entries: list[tuple[str, bytes]]) -> bytes:
    """Serialize ``[(key, raw_variant_bytes)]`` back to Godot ECFG binary."""
    out = bytearray(ECFG_MAGIC + struct.pack("<I", len(entries)))
    for key, val_blob in entries:
        kb = key.encode("utf-8")
        out.extend(struct.pack("<I", len(kb)))
        out.extend(kb)
        out.extend(struct.pack("<I", len(val_blob)))
        out.extend(val_blob)
    return bytes(out)


def encode_ecfg_string(value: str) -> bytes:
    """Encode a Godot Variant STRING (type=4, 4-byte padded)."""
    raw = value.encode("utf-8")
    pad = (-len(raw)) % 4
    return struct.pack("<II", VARIANT_STRING, len(raw)) + raw + (b"\x00" * pad)


def decode_ecfg_variant(blob: bytes) -> Any:
    """Decode common Godot Variant types (bool, string) from an ECFG value blob."""
    if len(blob) < 4:
        return None
    vtype = struct.unpack_from("<I", blob, 0)[0] & 0xFFFF
    if vtype == VARIANT_BOOL and len(blob) >= 8:
        return bool(struct.unpack_from("<I", blob, 4)[0])
    if vtype == VARIANT_STRING and len(blob) >= 8:
        slen = struct.unpack_from("<I", blob, 4)[0]
        if 8 + slen <= len(blob):
            return blob[8 : 8 + slen].decode("utf-8", errors="replace")
    return None


def patch_ecfg_string(data: bytes, key: str, value: str) -> bytes:
    """Set or append a string property in ``project.binary`` preserving all other entries."""
    entries = parse_ecfg(data)
    encoded = encode_ecfg_string(value)
    updated: list[tuple[str, bytes]] = []
    replaced = False
    for k, v in entries:
        if k == key:
            updated.append((k, encoded))
            replaced = True
        else:
            updated.append((k, v))
    if not replaced:
        updated.append((key, encoded))
    return encode_ecfg(updated)


def patch_project_godot_text(text: str, key: str, value: str) -> str:
    """Set or add ``DazedTLVisualQaProbe`` under ``[autoload]`` in ``project.godot``."""
    section, _, name = key.partition("/")
    if not section or not name:
        raise ValueError(f"Expected section/key format, got {key!r}")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    line = f'{name}="{escaped}"'
    lines = text.splitlines()
    sec_hdr = f"[{section}]"
    out: list[str] = []
    in_sec = False
    found_sec = False
    wrote_key = False
    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_sec and not wrote_key:
                out.append(line)
                wrote_key = True
            in_sec = stripped == sec_hdr
            if in_sec:
                found_sec = True
            out.append(raw)
            continue
        if in_sec and re.match(rf"^{re.escape(name)}\s*=", stripped):
            out.append(line)
            wrote_key = True
            continue
        out.append(raw)
    if in_sec and not wrote_key:
        out.append(line)
        wrote_key = True
    if not found_sec:
        if out and out[-1].strip():
            out.append("")
        out.append(sec_hdr)
        out.append(line)
    return "\n".join(out) + "\n"


def _parse_project_godot_settings(text: str) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if "=" not in line or not section:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip()
        full = f"{section}/{k}"
        if v.startswith('"') and v.endswith('"') and len(v) >= 2:
            settings[full] = v[1:-1]
        elif v in ("true", "false"):
            settings[full] = v == "true"
    return settings


# ---------------------------------------------------------------------------
# PCK container discovery & saves detection
# ---------------------------------------------------------------------------


def find_godot_container(
    root: Path,
    *,
    pck_rel: str | None = None,
    exe_rel: str | None = None,
) -> tuple[Path, bool]:
    """Return ``(container_path, is_embedded)`` for a Godot game/copy."""
    unpack_mod, _ = _pck_tools()
    if pck_rel:
        candidate = (root / pck_rel).resolve()
        if not candidate.is_file():
            raise FileNotFoundError(f"Specified PCK not found: {candidate}")
        return candidate, False

    if exe_rel:
        exe_path = (root / exe_rel).resolve()
        sibling_pck = exe_path.with_suffix(".pck")
        if sibling_pck.is_file():
            return sibling_pck, False
        if exe_path.is_file():
            with exe_path.open("rb") as handle:
                size = exe_path.stat().st_size
                try:
                    pck_start, _ = unpack_mod.find_pck_region(handle, size)
                    return exe_path, pck_start > 0
                except ValueError:
                    pass

    top_pcks = sorted(root.glob("*.pck"))
    if len(top_pcks) == 1:
        return top_pcks[0], False
    for pck in top_pcks:
        if pck.with_suffix(".exe").is_file():
            return pck, False
    for exe in sorted(root.glob("*.exe")):
        with exe.open("rb") as handle:
            try:
                pck_start, _ = unpack_mod.find_pck_region(handle, exe.stat().st_size)
                return exe, pck_start > 0
            except ValueError:
                continue
    raise FileNotFoundError(f"No Godot PCK or embedded GDPC executable found in {root}")


def _validate_godot4_pck(header) -> None:
    unpack_mod, _ = _pck_tools()
    if header.engine_major != 4:
        raise ValueError(
            f"Godot {header.engine_major}.{header.engine_minor} is unsupported; copy-only driver targets Godot 4 only."
        )
    if header.flags & unpack_mod.PACK_FLAG_ENCRYPTED:
        raise ValueError("Encrypted Godot PCK is unsupported for copy-only probe injection.")


def detect_saves(
    root: Path,
    *,
    pck_rel: str | None = None,
    exe_rel: str | None = None,
) -> dict[str, Any]:
    """Read project metadata from a Godot 4 PCK/copy and return external save paths."""
    unpack_mod, _ = _pck_tools()
    container, _embedded = find_godot_container(root, pck_rel=pck_rel, exe_rel=exe_rel)
    size = container.stat().st_size
    settings: dict[str, Any] = {}
    with container.open("rb") as handle:
        header = unpack_mod.parse_header(handle, size)
        _validate_godot4_pck(header)
        entries = unpack_mod.parse_directory(handle, header, size)
        by_norm = {e.path.removeprefix("res://").lstrip("/"): e for e in entries}

        if "project.binary" in by_norm:
            entry = by_norm["project.binary"]
            handle.seek(entry.data_offset)
            raw = unpack_mod.read_exact(handle, entry.size)
            for k, blob in parse_ecfg(raw):
                val = decode_ecfg_variant(blob)
                if val is not None:
                    settings[k] = val
        elif "project.godot" in by_norm:
            entry = by_norm["project.godot"]
            handle.seek(entry.data_offset)
            raw = unpack_mod.read_exact(handle, entry.size)
            settings = _parse_project_godot_settings(raw.decode("utf-8", errors="replace"))

    app_name = str(settings.get("application/config/name") or container.stem).strip()
    custom = bool(settings.get("application/config/use_custom_user_dir"))
    custom_dir = str(settings.get("application/config/custom_user_dir_name") or "").strip()

    if os.name == "nt":
        appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        save_path = (appdata / custom_dir) if (custom and custom_dir) else (appdata / "Godot" / "app_userdata" / app_name)
    else:
        xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        save_path = (xdg_data / custom_dir) if (custom and custom_dir) else (xdg_data / "godot" / "app_userdata" / app_name)

    return {
        "engine": "godot",
        "project_name": app_name,
        "use_custom_user_dir": custom,
        "paths": [str(save_path)],
        "registry": [],
        "statement": (
            f"Godot 4 writes user:// saves and settings to {save_path} "
            f"(outside the copy), so SaveGuard snapshots and restores it."
        ),
    }


def render_probe_gd() -> str:
    """Render ``probe.gd`` with column headers from ``screen_proof.FILES``."""
    sp = _screen_proof()
    labels_hdr = "\\t".join(sp.label_columns(metrics=True))
    boxes_hdr = "\\t".join(sp.FILES["boxes.tsv"])
    text = PROBE_TEMPLATE.read_text(encoding="utf-8")
    return text.replace("__LABELS_HEADER__", labels_hdr).replace("__BOXES_HEADER__", boxes_hdr)


def install(
    copy_root: Path,
    *,
    pck_rel: str | None = None,
    exe_rel: str | None = None,
) -> dict[str, Any]:
    """Inject the copy-only Godot 4 Visual QA autoload probe into *copy_root*."""
    unpack_mod, pack_mod = _pck_tools()
    container, embedded = find_godot_container(copy_root, pck_rel=pck_rel, exe_rel=exe_rel)

    with tempfile.TemporaryDirectory(prefix="dtl-godot-probe-") as tmp_str:
        tmp_dir = Path(tmp_str)
        base_dir = tmp_dir / "base"
        overlay_dir = tmp_dir / "overlay"
        extra_dir = tmp_dir / "extra"
        base_dir.mkdir()
        overlay_dir.mkdir()
        extra_dir.mkdir()

        rc = unpack_mod.extract_archive(container, base_dir, verify=True)
        if rc != 0:
            raise RuntimeError(f"Unpacking {container.name} returned exit code {rc}.")

        manifest_path = base_dir / "_pck_manifest.json"
        manifest = pack_mod.load_manifest(manifest_path)
        hdr = manifest["header"]
        if int(hdr["engine_major"]) != 4:
            raise ValueError(
                f"Godot {hdr['engine_major']}.{hdr['engine_minor']} is unsupported; copy-only driver targets Godot 4 only."
            )
        if int(hdr["flags"]) & unpack_mod.PACK_FLAG_ENCRYPTED:
            raise ValueError("Encrypted Godot PCK is unsupported for copy-only probe injection.")

        entry_paths = [e["path"] for e in manifest["entries"]]
        use_res_prefix = any(p.startswith("res://") for p in entry_paths)
        norm_to_packed = {p.removeprefix("res://").lstrip("/"): p for p in entry_paths}

        patched_config = False
        if "project.binary" in norm_to_packed:
            raw_bin = (base_dir / "project.binary").read_bytes()
            patched_bin = patch_ecfg_string(raw_bin, AUTOLOAD_KEY, AUTOLOAD_VALUE)
            (overlay_dir / "project.binary").write_bytes(patched_bin)
            patched_config = True
        elif "project.godot" in norm_to_packed:
            raw_txt = (base_dir / "project.godot").read_text(encoding="utf-8")
            patched_txt = patch_project_godot_text(raw_txt, AUTOLOAD_KEY, AUTOLOAD_VALUE)
            (overlay_dir / "project.godot").write_text(patched_txt, encoding="utf-8")
            patched_config = True
        if not patched_config:
            raise RuntimeError(f"Neither project.binary nor project.godot found inside {container.name}.")

        probe_packed_path = f"res://{PROBE_RES_NAME}" if use_res_prefix else PROBE_RES_NAME
        probe_src = extra_dir / PROBE_RES_NAME
        probe_src.write_text(render_probe_gd(), encoding="utf-8")

        extra_files = None
        if PROBE_RES_NAME in norm_to_packed:
            (overlay_dir / PROBE_RES_NAME).write_text(render_probe_gd(), encoding="utf-8")
        else:
            extra_files = {probe_packed_path: probe_src}

        repacked_pck = tmp_dir / "repacked.pck"
        pack_mod.build_archive(manifest_path, base_dir, overlay_dir, repacked_pck, extra_files=extra_files)

        tmp_target = container.with_name(container.name + ".tmp")
        if embedded:
            pck_start = int(hdr.get("pck_start") or 0)
            exe_prefix = container.read_bytes()[:pck_start]
            pck_bytes = repacked_pck.read_bytes()
            with tmp_target.open("wb") as out:
                out.write(exe_prefix)
                out.write(pck_bytes)
                out.write(struct.pack("<Q", len(pck_bytes)))
                out.write(unpack_mod.PCK_MAGIC)
        else:
            shutil.copyfile(repacked_pck, tmp_target)

        os.replace(tmp_target, container)

        # Verify repacked archive reads cleanly with both probe script & config present.
        size = container.stat().st_size
        with container.open("rb") as verify_h:
            vhdr = unpack_mod.parse_header(verify_h, size)
            ventries = unpack_mod.parse_directory(verify_h, vhdr, size)
        vpaths = {e.path.removeprefix("res://").lstrip("/") for e in ventries}
        if PROBE_RES_NAME not in vpaths:
            raise RuntimeError("Repacked PCK verification failed: probe script missing from directory.")

    return {
        "engine": "godot",
        "container": str(container),
        "embedded": embedded,
        "autoload": f"{AUTOLOAD_KEY}={AUTOLOAD_VALUE}",
        "files_packed": len(ventries),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_inst = sub.add_parser("install", help="Install copy-only Godot 4 autoload probe into a copy.")
    p_inst.add_argument("copy", type=Path, help="Isolated copy directory.")
    p_inst.add_argument("--pck", default=None, help="Optional relative PCK path inside copy.")
    p_inst.add_argument("--exe", default=None, help="Optional relative executable path inside copy.")

    p_saves = sub.add_parser("saves", help="Inspect Godot 4 project user:// save paths.")
    p_saves.add_argument("target", type=Path, help="Game or copy directory.")
    p_saves.add_argument("--pck", default=None, help="Optional relative PCK path.")
    p_saves.add_argument("--exe", default=None, help="Optional relative executable path.")

    args = parser.parse_args(argv)
    if args.command == "install":
        res = install(args.copy.resolve(), pck_rel=args.pck, exe_rel=args.exe)
    else:
        res = detect_saves(args.target.resolve(), pck_rel=args.pck, exe_rel=args.exe)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
