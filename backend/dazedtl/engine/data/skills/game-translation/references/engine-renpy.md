# Ren'Py (`game/*.rpy`, `*.rpyc`, `*.rpa`)

## Detection & archives (`*.rpa`, `*.rpyc`, `renpy/`)

- **Indicators:** a `renpy/` engine runtime folder beside `game/`, which holds `.rpy` scripts, compiled `.rpyc` bytecode, or `.rpa` archives (`archive.rpa`, `scripts.rpa`, `images.rpa`). `renpy/` itself is the runtime — leave it alone.
- **Unpacking `.rpa`:** use `tools/RenPy/renpy_tool.py unpack <archive.rpa> <out>` (supports RPA-2.0 and RPA-3.0). Keep `renpy_tool.py pack <dir> <out.rpa>` for shipping a self-contained patch or modified archive if loose `.rpy`/`.rpyc` overrides are blocked.
- **Decompiling `.rpyc`:** a game shipping only `.rpyc` inside or outside `.rpa` needs `unrpyc` (`renpy_tool.py decompile <game_dir>` or external `unrpyc`). Remember loose `.rpy` next to `.rpyc` triggers recompilation at boot on stock Ren'Py builds — remove stale `.rpyc` when shipping edited `.rpy` unless the game ships bytecode-only with custom loaders.

## Script & string extraction (`renpy_tool.py`)

- **Census:** DazedTL reads loose `.rpy` scripts. Games that only ship `.rpyc` or `.rpa` need your decoded `.rpy` tree first.
- **Extract all player-visible layers:**
  1. **Say and menu statements** (`speaker "line"`, narration `"line"`, menu choices `"Choice":`).
  2. **Screen language (`screen ...:`)** keyword arguments (`text "..."`, `textbutton "..."`, `label "..."`, `tooltip "..."`) — preferences tabs, save slots, quick menu, and gallery labels sit here. In Kuri-seme Shoujo, walking dialogue statements alone missed 31 player-visible screen strings.
  3. **Python / `define` / `gui` strings**: character display names (`define c = Character("...")`) and custom notifications (`renpy.notify("...")`) need an explicit code scan when non-ASCII strings appear there.
- **`tools/RenPy/renpy_tool.py extract` & `patch`:** extracts dialogue, choices, `screen` keyword strings, and `translate <lang> strings:` entries into UTF-8 JSON keyed by file + line + kind, and patches edited lines back without corrupting indentation.

## Translation tables & runtime gotchas

- **Check existing `translate <language> strings:` tables after injecting:** Ren'Py passes shown UI strings through the active language's translation table (`old` -> `new`) even when script text is edited in place. In Kuri-seme Shoujo, the default language table reverted injected English screen labels back to Japanese until those `new "..."` entries were aligned.
- **Preserve interpolation & text tags intact:** keep `[variable]` / `[var!q]` substitutions and `{color=...}{/color}`, `{rb}`, `{w}`, `{nw}`, `{fast}`, `{{`, `[[` tags exact.
- **Layout & fonts:** inspect `game/gui.rpy` (`gui.text_size`, dialogue textbox width, choice button width) and replace missing glyph coverage if a Japanese bitmap/subset font lacks accented Latin characters.
- **Saves:** Ren'Py persistent data (`persistent`) and save slots pickle AST node hashes and label names — never rename `label` identifiers or alter script control flow when translating.
