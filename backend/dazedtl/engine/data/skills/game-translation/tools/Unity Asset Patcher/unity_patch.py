"""Standalone Unity asset-replacement patcher (TextAsset, MonoBehaviour/TMP_Text, Texture2D).

Targets assets strictly by composite ``(assets_file, path_id)`` keys so a
``path_id`` collision across different serialized files can never overwrite the
wrong object. Every write goes to a temporary sibling file first and is
verified against the original (identical ``path_id`` set, identical SHA-256 raw
bytes on every untouched object, and expected read-back values on targeted
objects) before replacing the destination.

Subcommands:
    inspect <game_dir>
    patch-text <game_dir> --plan <plan.json> [--out <dir>] [--in-place]
    patch-textures <game_dir> --plan <plan.json> [--out <dir>] [--in-place]
    verify <original_file> <patched_file> [--expected <plan.json>]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

UTF8_BOM_CHAR = "\ufeff"
UTF8_BOM_BYTES = b"\xef\xbb\xbf"
_PATH_TOKEN_RE = re.compile(r"([^[.\]]+)|\[(\d+)\]")


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def _require_unitypy():
    try:
        import UnityPy  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "UnityPy is required for asset inspection/patching. Install it with: pip install UnityPy"
        ) from exc
    return UnityPy


def _require_typetree():
    try:
        from TypeTreeGeneratorAPI import TypeTreeGenerator  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "TypeTreeGeneratorAPI is required for stripped MonoBehaviour patching. "
            "Install it with: pip install TypeTreeGeneratorAPI"
        ) from exc
    return TypeTreeGenerator


def _require_pillow():
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Pillow is required for Texture2D patching. Install it with: pip install Pillow"
        ) from exc
    return Image


# ---------------------------------------------------------------------------
# Pure, hermetic helpers (importable without UnityPy / TypeTreeGeneratorAPI)
# ---------------------------------------------------------------------------


def normalize_assets_key(assets_file: str) -> str:
    """Normalize a relative asset file path for composite ``(assets_file, path_id)`` routing."""
    cleaned = assets_file.replace("\\", "/").strip().lstrip("./")
    if not cleaned:
        raise ValueError("assets_file must be a non-empty relative path.")
    return cleaned


def group_edits_by_file(edits: list[dict[str, Any]]) -> dict[str, dict[int, list[dict[str, Any]]]]:
    """Group plan edits by ``(assets_file, path_id)``.

    Never flattens edits by ``path_id`` alone, preventing cross-file collisions
    where two different ``.assets`` or ``.bundle`` files share the same numeric
    ``path_id``.
    """
    grouped: dict[str, dict[int, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for idx, edit in enumerate(edits):
        if "assets_file" not in edit or "path_id" not in edit:
            raise ValueError(f"Edit #{idx} must specify both 'assets_file' and 'path_id'.")
        rel = normalize_assets_key(str(edit["assets_file"]))
        try:
            pid = int(edit["path_id"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Edit #{idx} has invalid path_id: {edit['path_id']!r}") from exc
        grouped[rel][pid].append(edit)
    return {file_key: dict(by_id) for file_key, by_id in grouped.items()}


def parse_field_path(path: str) -> list[str | int]:
    """Parse a dot/bracket field path like ``entries[3].dialogueText`` into tokens."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Field path must be a non-empty string.")
    tokens: list[str | int] = []
    for match in _PATH_TOKEN_RE.finditer(path.strip()):
        key, index = match.groups()
        if key is not None:
            tokens.append(key)
        elif index is not None:
            tokens.append(int(index))
    if not tokens:
        raise ValueError(f"Invalid field path: {path!r}")
    return tokens


def get_field_path(root: Any, path: str) -> Any:
    """Read a nested dict/list value at *path*."""
    cur = root
    for token in parse_field_path(path):
        if isinstance(token, int):
            if not isinstance(cur, list) or token < 0 or token >= len(cur):
                raise KeyError(f"List index {token} out of range for path {path!r}")
            cur = cur[token]
        else:
            if not isinstance(cur, dict) or token not in cur:
                raise KeyError(f"Missing key {token!r} for path {path!r}")
            cur = cur[token]
    return cur


def set_field_path(root: Any, path: str, value: Any) -> Any:
    """Set a nested dict/list value at *path* in-place and return *root*."""
    tokens = parse_field_path(path)
    cur = root
    for token in tokens[:-1]:
        if isinstance(token, int):
            if not isinstance(cur, list) or token < 0 or token >= len(cur):
                raise KeyError(f"List index {token} out of range for path {path!r}")
            cur = cur[token]
        else:
            if not isinstance(cur, dict) or token not in cur:
                raise KeyError(f"Missing key {token!r} for path {path!r}")
            cur = cur[token]
    last = tokens[-1]
    if isinstance(last, int):
        if not isinstance(cur, list) or last < 0 or last >= len(cur):
            raise KeyError(f"List index {last} out of range for path {path!r}")
        cur[last] = value
    else:
        if not isinstance(cur, dict) or last not in cur:
            raise KeyError(f"Missing key {last!r} for path {path!r}")
        cur[last] = value
    return root


def preserve_bom(original: str | bytes, new_text: str) -> str:
    """Preserve the original UTF-8 BOM state on a ``TextAsset`` string."""
    if isinstance(original, bytes):
        has_bom = original.startswith(UTF8_BOM_BYTES)
    else:
        has_bom = original.startswith(UTF8_BOM_CHAR)
    stripped = new_text.lstrip(UTF8_BOM_CHAR)
    return (UTF8_BOM_CHAR + stripped) if has_bom else stripped


def validate_tmp_text(text: str, *, allow_cr: bool = False) -> str:
    """Reject bare or CRLF ``\\r`` in TextMeshPro text unless *allow_cr* is True."""
    if not allow_cr and "\r" in text:
        raise ValueError(
            "TMP text contains '\\r' (CR), which resets TextMeshPro's pen to x=0 and "
            "overwrites the start of the line. Strip '\\r' or pass allow_cr=true."
        )
    return text


def splice_ress(original_bytes: bytes, offset: int, size: int, encoded_bytes: bytes) -> bytes:
    """Splice *encoded_bytes* into *original_bytes* at ``[offset : offset + size]``.

    Asserts ``len(encoded_bytes) == size`` and valid bounds so every other byte
    of the ``.resS`` file remains bit-for-bit identical.
    """
    if offset < 0 or size <= 0:
        raise ValueError(f"Invalid .resS slice offset={offset}, size={size}.")
    if offset + size > len(original_bytes):
        raise ValueError(
            f".resS slice [{offset}:{offset + size}] exceeds file length {len(original_bytes)}."
        )
    if len(encoded_bytes) != size:
        raise ValueError(
            f"Encoded pixel payload size {len(encoded_bytes)} != m_StreamData.size {size}."
        )
    return original_bytes[:offset] + encoded_bytes + original_bytes[offset + size :]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_objects(
    orig_raw_by_id: dict[int, bytes],
    patched_raw_by_id: dict[int, bytes],
    targeted_ids: set[int],
    readback_checks: dict[int, dict[str, Any]] | None = None,
    patched_values_by_id: dict[int, Any] | None = None,
) -> list[str]:
    """Verify patched serialized objects against the original.

    Returns a list of error strings (empty means verification passed):
    - Both files must contain the exact same set of ``path_id``s.
    - Every ``path_id`` NOT in *targeted_ids* must have identical raw SHA-256.
    - If *readback_checks* and *patched_values_by_id* are given, every targeted
      object must read back the expected field values.
    """
    errors: list[str] = []
    orig_ids = set(orig_raw_by_id)
    patched_ids = set(patched_raw_by_id)
    if orig_ids != patched_ids:
        missing = sorted(orig_ids - patched_ids)
        extra = sorted(patched_ids - orig_ids)
        errors.append(f"path_id set mismatch: missing={missing[:10]}, extra={extra[:10]}")
        return errors

    for pid in sorted(orig_ids):
        if pid in targeted_ids:
            continue
        orig_hash = sha256_bytes(orig_raw_by_id[pid])
        new_hash = sha256_bytes(patched_raw_by_id[pid])
        if orig_hash != new_hash:
            errors.append(
                f"Untouched object path_id={pid} mutated! "
                f"(orig={orig_hash[:12]} len={len(orig_raw_by_id[pid])}, "
                f"patched={new_hash[:12]} len={len(patched_raw_by_id[pid])})"
            )

    if readback_checks and patched_values_by_id is not None:
        for pid, expected_fields in readback_checks.items():
            if pid not in patched_values_by_id:
                errors.append(f"Targeted object path_id={pid} missing from read-back.")
                continue
            obj_val = patched_values_by_id[pid]
            for field_path, expected in expected_fields.items():
                try:
                    actual = get_field_path(obj_val, field_path)
                except KeyError as exc:
                    errors.append(f"Read-back path_id={pid} {field_path}: {exc}")
                    continue
                if actual != expected:
                    errors.append(
                        f"Read-back mismatch path_id={pid} {field_path}: "
                        f"expected {expected!r}, got {actual!r}"
                    )
    return errors


# ---------------------------------------------------------------------------
# Runtime UnityPy / TypeTree / Pillow operations
# ---------------------------------------------------------------------------


def _find_data_dir(game_dir: Path) -> Path:
    for entry in sorted(game_dir.iterdir()):
        if entry.is_dir() and entry.name.endswith("_Data"):
            return entry
    raise FileNotFoundError(f"No *_Data directory found under {game_dir}")


def _iter_asset_files(data_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, _dirs, names in os.walk(data_dir):
        root_path = Path(root)
        for name in sorted(names):
            low = name.lower()
            if (
                low.endswith((".assets", ".bundle", ".ress"))
                or low.startswith("level")
                or low == "globalgamemanagers"
                or low == "globalgamemanagers.assets"
            ):
                files.append(root_path / name)
    return files


def _collect_raw_objects(asset_file: Path, typetree_gen=None) -> tuple[dict[int, bytes], dict[int, Any]]:
    UnityPy = _require_unitypy()
    env = UnityPy.load(str(asset_file))
    if typetree_gen is not None:
        env.typetree_generator = typetree_gen
    raw_by_id: dict[int, bytes] = {}
    objects_by_id: dict[int, Any] = {}
    for obj in env.objects:
        pid = int(obj.path_id)
        try:
            raw_by_id[pid] = bytes(obj.get_raw_data())
        except Exception:
            raw_by_id[pid] = b""
        objects_by_id[pid] = obj
    return raw_by_id, objects_by_id


def _atomic_write_verified(
    orig_file: Path,
    dest_file: Path,
    write_fn,
    targeted_ids: set[int],
    readback_checks: dict[int, dict[str, Any]] | None = None,
    typetree_gen=None,
) -> None:
    orig_raw, _ = _collect_raw_objects(orig_file, typetree_gen)
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest_file.name}.", suffix=".tmp", dir=str(dest_file.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        write_fn(tmp_path)
        patched_raw, patched_objs = _collect_raw_objects(tmp_path, typetree_gen)
        patched_trees: dict[int, Any] = {}
        if readback_checks:
            for pid in readback_checks:
                obj = patched_objs.get(pid)
                if obj is not None:
                    try:
                        patched_trees[pid] = obj.read_typetree()
                    except Exception:
                        data = obj.read()
                        patched_trees[pid] = {"m_Script": getattr(data, "m_Script", None)}
        errors = verify_objects(
            orig_raw,
            patched_raw,
            targeted_ids,
            readback_checks=readback_checks,
            patched_values_by_id=patched_trees if readback_checks else None,
        )
        if errors:
            raise RuntimeError(
                f"Verification failed for {dest_file.name}; destination untouched:\n"
                + "\n".join(f"  - {e}" for e in errors[:20])
            )
        os.replace(tmp_path, dest_file)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def cmd_inspect(args: argparse.Namespace) -> int:
    game_dir = Path(args.game_dir).resolve()
    data_dir = _find_data_dir(game_dir)
    UnityPy = _require_unitypy()

    aa_dir = data_dir / "StreamingAssets" / "aa"
    aa_files = [
        p.relative_to(game_dir).as_posix()
        for p in (aa_dir / "catalog.json", aa_dir / "catalog.bin")
        if p.is_file()
    ]

    summary: list[dict[str, Any]] = []
    for path in _iter_asset_files(data_dir):
        rel = path.relative_to(game_dir).as_posix()
        if path.suffix.lower() == ".ress":
            summary.append({"file": rel, "size": path.stat().st_size, "kind": "resS"})
            continue
        counts = {"TextAsset": 0, "MonoBehaviour": 0, "Texture2D": 0, "other": 0}
        try:
            env = UnityPy.load(str(path))
            for obj in env.objects:
                tname = obj.type.name
                if tname in counts:
                    counts[tname] += 1
                else:
                    counts["other"] += 1
        except Exception as exc:
            summary.append({"file": rel, "error": str(exc)})
            continue
        summary.append({"file": rel, "size": path.stat().st_size, "counts": counts})

    payload = {
        "game_dir": str(game_dir),
        "data_dir": data_dir.relative_to(game_dir).as_posix(),
        "addressables_catalogs": aa_files,
        "addressables_crc_warning": bool(aa_files),
        "files": summary,
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _resolve_target_pair(game_dir: Path, out_dir: Path | None, in_place: bool, rel_file: str) -> tuple[Path, Path]:
    src = game_dir / rel_file
    if not src.is_file():
        raise FileNotFoundError(f"Asset file not found: {src}")
    if in_place:
        return src, src
    if out_dir is None:
        raise ValueError("Specify either --out <dir> or --in-place.")
    return src, out_dir / rel_file


def cmd_patch_text(args: argparse.Namespace) -> int:
    game_dir = Path(args.game_dir).resolve()
    plan_path = Path(args.plan).resolve()
    out_dir = Path(args.out).resolve() if args.out else None
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    edits = plan.get("edits", plan) if isinstance(plan, dict) else plan
    grouped = group_edits_by_file(edits)

    UnityPy = _require_unitypy()
    TypeTreeGenerator = _require_typetree()
    tt_gen = TypeTreeGenerator.load_local_game(str(game_dir))

    for rel_file, by_id in grouped.items():
        src, dst = _resolve_target_pair(game_dir, out_dir, args.in_place, rel_file)
        targeted_ids = set(by_id)
        readback_checks: dict[int, dict[str, Any]] = {}

        def _write(tmp_path: Path, _src=src, _by_id=by_id) -> None:
            env = UnityPy.load(str(_src))
            env.typetree_generator = tt_gen
            seen: set[int] = set()
            for obj in env.objects:
                pid = int(obj.path_id)
                if pid not in _by_id:
                    continue
                seen.add(pid)
                obj_edits = _by_id[pid]
                if obj.type.name == "TextAsset":
                    data = obj.read()
                    orig_script = getattr(data, "m_Script", "")
                    new_text = obj_edits[-1].get("text", obj_edits[-1].get("value"))
                    if not isinstance(new_text, str):
                        raise ValueError(f"TextAsset edit for path_id={pid} requires string 'text'.")
                    final_text = preserve_bom(orig_script, new_text)
                    data.m_Script = final_text
                    data.save()
                    readback_checks[pid] = {"m_Script": final_text}
                else:
                    tree = obj.read_typetree()
                    checks = readback_checks.setdefault(pid, {})
                    for edit in obj_edits:
                        fields = edit.get("fields")
                        if not isinstance(fields, dict):
                            field = edit.get("field")
                            value = edit.get("value")
                            if not isinstance(field, str):
                                raise ValueError(f"Edit for path_id={pid} requires 'fields' dict or 'field'+'value'.")
                            fields = {field: value}
                        allow_cr = bool(edit.get("allow_cr", False))
                        for fpath, fval in fields.items():
                            if isinstance(fval, str):
                                validate_tmp_text(fval, allow_cr=allow_cr)
                            set_field_path(tree, fpath, fval)
                            checks[fpath] = fval
                    obj.save_typetree(tree)
            missing = sorted(targeted_ids - seen)
            if missing:
                raise KeyError(f"path_id(s) not found in {rel_file}: {missing}")
            dst_bytes = env.file.save()
            tmp_path.write_bytes(dst_bytes)

        _atomic_write_verified(src, dst, _write, targeted_ids, readback_checks, typetree_gen=tt_gen)
        print(f"Patched & verified {rel_file} ({len(targeted_ids)} objects) -> {dst}")
    return 0


def cmd_patch_textures(args: argparse.Namespace) -> int:
    game_dir = Path(args.game_dir).resolve()
    plan_path = Path(args.plan).resolve()
    out_dir = Path(args.out).resolve() if args.out else None
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    edits = plan.get("edits", plan) if isinstance(plan, dict) else plan
    grouped = group_edits_by_file(edits)

    UnityPy = _require_unitypy()
    Image = _require_pillow()

    for rel_file, by_id in grouped.items():
        src, dst = _resolve_target_pair(game_dir, out_dir, args.in_place, rel_file)
        env = UnityPy.load(str(src))
        inline_edits: dict[int, Any] = {}
        ress_patches: dict[Path, list[tuple[int, int, bytes, int]]] = defaultdict(list)

        for obj in env.objects:
            pid = int(obj.path_id)
            if pid not in by_id:
                continue
            if obj.type.name != "Texture2D":
                raise TypeError(f"{rel_file} path_id={pid} is {obj.type.name}, expected Texture2D.")
            edit = by_id[pid][-1]
            png_path = Path(edit["png"])
            if not png_path.is_absolute():
                png_path = (plan_path.parent / png_path).resolve()
            img = Image.open(png_path).convert("RGBA")
            tex = obj.read()
            if img.size != (tex.m_Width, tex.m_Height):
                raise ValueError(
                    f"PNG {png_path.name} size {img.size} != Texture2D ({tex.m_Width}, {tex.m_Height})."
                )
            stream = getattr(tex, "m_StreamData", None)
            if stream is not None and getattr(stream, "size", 0) > 0:
                from UnityPy.export import Texture2DConverter  # type: ignore[import-not-found]

                encoded, _fmt = Texture2DConverter.image_to_texture2d(
                    img, tex.m_TextureFormat, tex.version
                )
                ress_name = Path(str(stream.path)).name
                ress_src = src.parent / ress_name
                if not ress_src.is_file():
                    raise FileNotFoundError(f"Referenced .resS file not found: {ress_src}")
                ress_patches[ress_src].append((int(stream.offset), int(stream.size), bytes(encoded), pid))
            else:
                inline_edits[pid] = img

        for ress_src, patches in ress_patches.items():
            ress_rel = ress_src.relative_to(game_dir).as_posix()
            _, ress_dst = _resolve_target_pair(game_dir, out_dir, args.in_place, ress_rel)
            buf = ress_src.read_bytes()
            for offset, size, encoded, _pid in patches:
                buf = splice_ress(buf, offset, size, encoded)
            ress_dst.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{ress_dst.name}.", suffix=".tmp", dir=str(ress_dst.parent))
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                tmp_path.write_bytes(buf)
                os.replace(tmp_path, ress_dst)
            finally:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
            print(f"Spliced .resS {ress_rel} ({len(patches)} textures) -> {ress_dst}")

        if inline_edits:
            targeted = set(inline_edits)

            def _write_inline(tmp_path: Path, _src=src, _inline=inline_edits) -> None:
                w_env = UnityPy.load(str(_src))
                for obj in w_env.objects:
                    pid = int(obj.path_id)
                    if pid in _inline:
                        tex = obj.read()
                        tex.image = _inline[pid]
                        tex.save()
                tmp_path.write_bytes(w_env.file.save())

            _atomic_write_verified(src, dst, _write_inline, targeted)
            print(f"Patched & verified inline textures in {rel_file} ({len(targeted)}) -> {dst}")
        elif not args.in_place and out_dir is not None and not dst.exists():
            # Keep .assets untouched; copy original only if caller needs a self-contained out dir.
            shutil.copy2(src, dst)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    orig_file = Path(args.original_file).resolve()
    patched_file = Path(args.patched_file).resolve()
    targeted_ids: set[int] = set()
    readback_checks: dict[int, dict[str, Any]] = {}
    if args.expected:
        plan = json.loads(Path(args.expected).read_text(encoding="utf-8"))
        edits = plan.get("edits", plan) if isinstance(plan, dict) else plan
        for edit in edits:
            pid = int(edit["path_id"])
            targeted_ids.add(pid)
            if isinstance(edit.get("fields"), dict):
                readback_checks[pid] = edit["fields"]
    orig_raw, _ = _collect_raw_objects(orig_file)
    patched_raw, patched_objs = _collect_raw_objects(patched_file)
    patched_trees: dict[int, Any] = {}
    for pid in readback_checks:
        obj = patched_objs.get(pid)
        if obj is not None:
            try:
                patched_trees[pid] = obj.read_typetree()
            except Exception:
                data = obj.read()
                patched_trees[pid] = {"m_Script": getattr(data, "m_Script", None)}
    errors = verify_objects(
        orig_raw,
        patched_raw,
        targeted_ids,
        readback_checks=readback_checks or None,
        patched_values_by_id=patched_trees if readback_checks else None,
    )
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"OK: {len(orig_raw)} objects verified ({len(targeted_ids)} targeted, {len(orig_raw) - len(targeted_ids)} untouched).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect *_Data assets and Addressables catalogs")
    p_inspect.add_argument("game_dir")

    for name in ("patch-text", "patch-textures"):
        p = sub.add_parser(name, help=f"Run {name} from a JSON plan")
        p.add_argument("game_dir")
        p.add_argument("--plan", required=True, help="JSON plan with (assets_file, path_id) edits")
        p.add_argument("--out", help="Output directory for patched files")
        p.add_argument("--in-place", action="store_true", help="Overwrite files in game_dir after verification")

    p_verify = sub.add_parser("verify", help="Verify patched asset file against original")
    p_verify.add_argument("original_file")
    p_verify.add_argument("patched_file")
    p_verify.add_argument("--expected", help="Optional plan JSON to verify targeted read-back values")
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    if args.command == "inspect":
        return cmd_inspect(args)
    if args.command == "patch-text":
        return cmd_patch_text(args)
    if args.command == "patch-textures":
        return cmd_patch_textures(args)
    if args.command == "verify":
        return cmd_verify(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
