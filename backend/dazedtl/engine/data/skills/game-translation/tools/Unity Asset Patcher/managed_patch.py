"""Standalone Unity Mono managed assembly string patcher (Assembly-CSharp.dll).

Uses ``dnlib`` (via ``managed/ManagedPatcher.csproj``) to list ``ldstr`` literals
with their IL stack sinks and site addresses (``<MDTokenHex>:<ILOffsetHex>``),
and to patch string literals of arbitrary length by rebuilding the ``#US`` heap
and metadata tokens cleanly — avoiding the N-character limit of raw in-place
``#US`` byte edits. Every write goes to a ``.tmp`` sibling file first and is
re-loaded with ``dnlib`` to verify identical type/method structure and
untouched IL instructions before replacing the destination.

Subcommands:
    list <game_or_dll> [--dll Assembly-CSharp.dll] [--jp-only] [--out literals.json]
    patch <game_or_dll> --plan <plan.json> [--dll Assembly-CSharp.dll] [--out <dir>] [--in-place]
    patch-glyphs <game_or_dll> --spec <glyphs.json> [--dll Assembly-CSharp.dll] [--out <dir>] [--in-place] [--report <report.json>]
    verify <original_dll> <patched_dll> [--expected <plan.json>]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

JP_TEXT_RE = re.compile(
    r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF"
    r"\u3001-\u3006\u3008-\u303F"
    r"\uFF01-\uFF5D\uFF5F-\uFF9F"
    r"\u2025\u2026\u22EF"
    r"\u2500\u2501]"
)

MANAGED_PROJ_DIR = Path(__file__).resolve().parent / "managed"
MANAGED_CSPROJ = MANAGED_PROJ_DIR / "ManagedPatcher.csproj"
MANAGED_PROGRAM = MANAGED_PROJ_DIR / "Program.cs"


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Pure, hermetic helpers (importable without dotnet)
# ---------------------------------------------------------------------------


def default_cache_dir() -> Path:
    """Return a writable cache directory outside the DazedTL skill folder."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return base / "DazedTL" / "managed-patcher"


def normalize_dll_key(dll_name: str) -> str:
    """Normalize a managed DLL name or relative path for plan grouping."""
    cleaned = dll_name.replace("\\", "/").strip().lstrip("./")
    if not cleaned:
        raise ValueError("dll name must be non-empty.")
    return cleaned


def validate_managed_target(text: str, *, allow_cr: bool = False) -> str:
    """Reject carriage returns in target strings unless *allow_cr* is True."""
    if not allow_cr and "\r" in text:
        raise ValueError(
            "Target string contains '\\r' (CR), which causes TMP overdraw. "
            "Strip '\\r' or set 'allow_cr': true on the edit."
        )
    return text


def normalize_managed_plan(
    plan: list[dict[str, Any]] | dict[str, Any],
    *,
    default_dll: str = "Assembly-CSharp.dll",
) -> dict[str, list[dict[str, str]]]:
    """Normalize a JSON plan into ``{dll_key: [{source, target, at?}]}`` rules."""
    raw_edits = plan.get("edits", plan) if isinstance(plan, dict) else plan
    if not isinstance(raw_edits, list):
        raise ValueError("Plan must be a list of edits or an object with an 'edits' list.")

    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for idx, edit in enumerate(raw_edits):
        if not isinstance(edit, dict):
            raise ValueError(f"Edit #{idx} must be an object.")
        src = edit.get("source")
        if src is None:
            src = edit.get("old")
        dst = edit.get("target")
        if dst is None:
            dst = edit.get("new")
        if not isinstance(src, str) or not src:
            raise ValueError(f"Edit #{idx} must specify a non-empty 'source' string.")
        if not isinstance(dst, str):
            raise ValueError(f"Edit #{idx} must specify a 'target' string.")
        validate_managed_target(dst, allow_cr=bool(edit.get("allow_cr", False)))

        dll_key = normalize_dll_key(str(edit.get("dll") or default_dll))
        rule: dict[str, str] = {"source": src, "target": dst}
        at_val = edit.get("at")
        if isinstance(at_val, list):
            sites = [str(s).strip() for s in at_val if str(s).strip()]
            if sites:
                rule["at"] = ",".join(sites)
        elif isinstance(at_val, str) and at_val.strip():
            rule["at"] = at_val.strip()
        grouped[dll_key].append(rule)
    return dict(grouped)


def filter_jp_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter ``list`` records to literals matching DazedTL's ``JP_TEXT`` class."""
    return [rec for rec in records if isinstance(rec.get("text"), str) and JP_TEXT_RE.search(rec["text"])]


def resolve_managed_dll(target: Path, dll_key: str = "Assembly-CSharp.dll") -> tuple[Path, Path | None, Path]:
    """Resolve ``(dll_path, game_root, relative_to_root)`` from a DLL or game folder."""
    resolved = target.resolve()
    if resolved.is_file():
        return resolved, None, Path(resolved.name)

    if not resolved.is_dir():
        raise FileNotFoundError(f"Target path does not exist: {resolved}")

    normalized = normalize_dll_key(dll_key)
    direct = resolved / normalized
    if direct.is_file():
        return direct, resolved, Path(normalized)

    if (resolved / normalized).suffix.lower() != ".dll":
        raise ValueError(f"Expected a .dll path or name, got: {dll_key}")

    matches = sorted(resolved.glob(f"*_Data/Managed/{Path(normalized).name}"))
    if not matches and resolved.name.lower() == "managed":
        candidate = resolved / Path(normalized).name
        if candidate.is_file():
            matches = [candidate]
    if not matches:
        raise FileNotFoundError(f"Could not find {normalized} under {resolved}")
    if len(matches) > 1:
        raise ValueError(f"Multiple {normalized} files found under {resolved}: {matches}")
    dll_path = matches[0]
    return dll_path, resolved, dll_path.relative_to(resolved)


def _source_digest() -> str:
    h = hashlib.sha256()
    for path in (MANAGED_CSPROJ, MANAGED_PROGRAM):
        h.update(path.name.encode("utf-8"))
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def ensure_patcher(cache_dir: Path | None = None) -> Path:
    """Build ``managed-patcher`` into *cache_dir* when missing or out of date."""
    root = cache_dir or default_cache_dir()
    bin_dir = root / "bin"
    obj_dir = root / "obj"
    exe_name = "managed-patcher.exe" if os.name == "nt" else "managed-patcher"
    exe_path = bin_dir / exe_name
    stamp_path = root / "source.sha256"
    digest = _source_digest()

    if exe_path.is_file() and stamp_path.is_file():
        if stamp_path.read_text(encoding="utf-8").strip() == digest:
            return exe_path

    bin_dir.mkdir(parents=True, exist_ok=True)
    obj_dir.mkdir(parents=True, exist_ok=True)
    obj_arg = str(obj_dir) + os.sep
    cmd = [
        "dotnet",
        "build",
        str(MANAGED_CSPROJ),
        "-c",
        "Release",
        "-o",
        str(bin_dir),
        f"-p:BaseIntermediateOutputPath={obj_arg}",
        f"-p:MSBuildProjectExtensionsPath={obj_arg}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
    if res.returncode != 0 or not exe_path.is_file():
        raise RuntimeError(f"Failed to build ManagedPatcher ({res.returncode}):\n{res.stdout}\n{res.stderr}")
    stamp_path.write_text(digest, encoding="utf-8")
    return exe_path


def _run_patcher(args: list[str]) -> str:
    exe = ensure_patcher()
    res = subprocess.run([str(exe), *args], capture_output=True, text=True, encoding="utf-8", check=False)
    if res.returncode != 0:
        msg = (res.stderr or res.stdout).strip()
        raise RuntimeError(msg or f"managed-patcher failed with exit code {res.returncode}")
    return res.stdout.strip()


def cmd_list(args: argparse.Namespace) -> int:
    dll_path, _, _ = resolve_managed_dll(Path(args.target), args.dll)
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        tmp = Path(tf.name)
    try:
        _run_patcher(["list", str(dll_path), str(tmp)])
        records = json.loads(tmp.read_text(encoding="utf-8"))
    finally:
        tmp.unlink(missing_ok=True)

    if args.jp_only:
        records = filter_jp_records(records)

    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Wrote {len(records)} literal(s) from {dll_path.name} -> {out_path}")
    else:
        print(json.dumps(records, ensure_ascii=False, indent=2))
    return 0


def cmd_patch(args: argparse.Namespace) -> int:
    if not args.in_place and not args.out:
        raise ValueError("Specify either --out <dir> or --in-place.")
    if args.in_place and args.out:
        raise ValueError("Specify only one of --out or --in-place.")

    target_root = Path(args.target)
    plan_data = json.loads(Path(args.plan).resolve().read_text(encoding="utf-8-sig"))
    grouped = normalize_managed_plan(plan_data, default_dll=args.dll)
    if not grouped:
        print("No edits in plan; nothing to do.")
        return 0

    for dll_key, rules in grouped.items():
        src_dll, _game_root, rel_path = resolve_managed_dll(target_root, dll_key)
        dst_dll = src_dll if args.in_place else (Path(args.out).resolve() / rel_path)
        dst_dll.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
            json.dump(rules, tf, ensure_ascii=False, indent=2)
            rules_path = Path(tf.name)
        try:
            summary = _run_patcher(["apply", str(src_dll), str(rules_path), str(dst_dll)])
            print(f"{rel_path.as_posix()}: {summary}")
        finally:
            rules_path.unlink(missing_ok=True)
    return 0


def cmd_patch_glyphs(args: argparse.Namespace) -> int:
    if not args.in_place and not args.out:
        raise ValueError("Specify either --out <dir> or --in-place.")
    if args.in_place and args.out:
        raise ValueError("Specify only one of --out or --in-place.")

    src_dll, _game_root, rel_path = resolve_managed_dll(Path(args.target), args.dll)
    dst_dll = src_dll if args.in_place else (Path(args.out).resolve() / rel_path)
    dst_dll.parent.mkdir(parents=True, exist_ok=True)
    spec_path = Path(args.spec).resolve()
    cmd = ["patchglyphs", str(src_dll), str(spec_path), str(dst_dll)]
    if args.report:
        cmd.append(str(Path(args.report).resolve()))
    summary = _run_patcher(cmd)
    print(f"{rel_path.as_posix()}: {summary}")
    return 0


def cmd_inject_probe(args: argparse.Namespace) -> int:
    if not args.in_place and not args.out:
        raise ValueError("Specify either --out <dir> or --in-place.")
    if args.in_place and args.out:
        raise ValueError("Specify only one of --out or --in-place.")

    src_dll, _game_root, rel_path = resolve_managed_dll(Path(args.target), args.dll)
    dst_dll = src_dll if args.in_place else (Path(args.out).resolve() / rel_path)
    dst_dll.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["injectprobe", str(src_dll), str(Path(args.probe_dll).resolve()), str(dst_dll)]
    if args.hook:
        cmd.extend(["--hook", args.hook])
    if args.report:
        cmd.extend(["--report", str(Path(args.report).resolve())])
    summary = _run_patcher(cmd)
    print(f"{rel_path.as_posix()}: {summary}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    orig_dll = Path(args.original_dll).resolve()
    patched_dll = Path(args.patched_dll).resolve()
    if args.probe_report:
        print(
            _run_patcher(
                [
                    "verify",
                    str(orig_dll),
                    str(patched_dll),
                    "--probe-report",
                    str(Path(args.probe_report).resolve()),
                ]
            )
        )
        return 0
    if not args.expected:
        print(_run_patcher(["verify", str(orig_dll), str(patched_dll)]))
        return 0

    plan_data = json.loads(Path(args.expected).resolve().read_text(encoding="utf-8-sig"))
    grouped = normalize_managed_plan(plan_data, default_dll=orig_dll.name)
    rules = grouped.get(orig_dll.name)
    if rules is None:
        # Fall back to single-DLL plans keyed by relative path.
        if len(grouped) == 1:
            rules = next(iter(grouped.values()))
        else:
            raise ValueError(f"Expected plan contains no rules matching {orig_dll.name}.")

    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(rules, tf, ensure_ascii=False, indent=2)
        rules_path = Path(tf.name)
    try:
        print(_run_patcher(["verify", str(orig_dll), str(patched_dll), "--expected", str(rules_path)]))
    finally:
        rules_path.unlink(missing_ok=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List IL ldstr literals with stack sinks and site addresses")
    p_list.add_argument("target", help="Game directory or managed .dll path")
    p_list.add_argument("--dll", default="Assembly-CSharp.dll", help="Managed DLL name or relative path")
    p_list.add_argument("--jp-only", action="store_true", help="Filter to literals matching JP_TEXT")
    p_list.add_argument("--out", help="Output JSON path (prints to stdout when omitted)")

    p_patch = sub.add_parser("patch", help="Patch managed DLL literals via dnlib with arbitrary lengths")
    p_patch.add_argument("target", help="Game directory or managed .dll path")
    p_patch.add_argument("--plan", required=True, help="JSON plan with {source, target, at?, dll?} edits")
    p_patch.add_argument("--dll", default="Assembly-CSharp.dll", help="Default managed DLL name or relative path")
    p_patch.add_argument("--out", help="Output directory for patched DLL(s)")
    p_patch.add_argument("--in-place", action="store_true", help="Overwrite DLL in place after verification")

    p_glyphs = sub.add_parser("patch-glyphs", help="Extend hardcoded sprite-font glyph lookup chains via dnlib")
    p_glyphs.add_argument("target", help="Game directory or managed .dll path")
    p_glyphs.add_argument("--spec", required=True, help="JSON spec with glyphs and target methods")
    p_glyphs.add_argument("--dll", default="Assembly-CSharp.dll", help="Managed DLL name or relative path")
    p_glyphs.add_argument("--out", help="Output directory for patched DLL")
    p_glyphs.add_argument("--in-place", action="store_true", help="Overwrite DLL in place after verification")
    p_glyphs.add_argument("--report", help="Optional JSON report path")

    p_probe = sub.add_parser("inject-probe", help="Merge copy-only VisualQaProbe types and hook Awake/Start via dnlib")
    p_probe.add_argument("target", help="Game/copy directory or managed .dll path")
    p_probe.add_argument("--probe-dll", required=True, help="Compiled VisualQaProbe.dll path")
    p_probe.add_argument("--dll", default="Assembly-CSharp.dll", help="Default managed DLL name or relative path")
    p_probe.add_argument("--hook", help="Optional Type::Method hook target")
    p_probe.add_argument("--out", help="Output directory for patched DLL")
    p_probe.add_argument("--in-place", action="store_true", help="Overwrite DLL in place after verification")
    p_probe.add_argument("--report", help="Optional JSON report path for verify --probe-report")

    p_verify = sub.add_parser("verify", help="Verify patched DLL structure and IL against original")
    p_verify.add_argument("original_dll")
    p_verify.add_argument("patched_dll")
    p_verify.add_argument("--expected", help="Optional plan JSON to verify exact ldstr replacements")
    p_verify.add_argument("--probe-report", help="Optional probe injection report JSON to verify copy-only probe merge")
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "patch":
        return cmd_patch(args)
    if args.command == "patch-glyphs":
        return cmd_patch_glyphs(args)
    if args.command == "inject-probe":
        return cmd_inject_probe(args)
    if args.command == "verify":
        return cmd_verify(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
