# Artemis Engine (`*.pfs`, `script/*.ast`)

## Detection & `.pfs` archives (`pf6` / `pf8`)

- **Indicators:** root `*.pfs` archives (`root.pfs`, `script.pfs`, `root.pfs.000`..) paired with a Lua-driven Artemis executable (`Artemis` / `system/` / `script/*.ast`).
- **Tools (`tools/C++/Artemis/artemis_tool.py`):**
  - `unpack` / `pack --version pf8|pf6`: extracts and packs `.pfs` archives, including `pf8`'s index SHA-1 cyclic 20-byte XOR payload key.
  - `extract-ast` / `patch-ast`: extracts speaker names (`name={...}`) and dialogue/selection text inside `ja={...}` / `select={...}` / `text={...}` blocks of `.ast` Lua scenario tables, and patches translations back with Lua escaping.

## Script tags, UI, & delivery gotchas

- **Multi-language & ruby tags inside `.ast`:** preserve embedded tags such as `{"rt2"}` / `[rt]` / ruby annotations (`ruby=...`) and control keys (`text=`, `vo=`) outside the `ja`/`text`/`select` string lines.
- **Loose override precedence:** Artemis builds commonly load loose `script/*.ast` or UI files from the game directory ahead of `*.pfs`, making a minimal loose override folder or a small patch `.pfs` easy to test and roll back.
- **Font & layout:** inspect `system/config` / Lua layout definitions for textbox pixel width, line count limits, and TTF font fallback.
