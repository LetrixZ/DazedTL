# AliceSoft (`*.ald`, `*.ain`, `System40.exe` / `AliceStart.ini`)

## Detection & archives (`*.ald`, `*.ain`)

- **Indicators:** `System40.exe` / `AliceStart.ini`, `*A.ALD` / `*B.ALD` / `*M.ALD` sector-aligned resource archives, and `.ain` System 4 bytecode (`Alice.ain` / `<title>.ain`).
- **Tools:** `tools/C++/AliceSoft/alicesoft_tool.py`:
  - `unpack-ald` / `pack-ald`: reads and builds 256-byte sector-aligned `.ald` archives.
  - `inspect`, `extract-ain`, `patch-ain`: handles unencrypted `VERS` or zlib-wrapped `AI2\0` `.ain` containers and patches `STR0` (string constants) and `MSG0` (dialogue/UI messages).
- **Encrypted `AINI` or `MSG1` builds:** older `AINI` obfuscated binaries or rotated `MSG1` tables require decrypting/re-packing with external `AliceTools` (`alice ain dump` / `alice ain edit`) before feeding string tables to translation.

## String-table boundaries & runtime rules

- **Distinguish `STR0` code identifiers from player text:** `STR0` holds filenames (`cg/...`), struct keys, function tags, and UI labels together. Filter to player-visible JP strings and cross-check before translating ASCII identifiers.
- **Line wrapping & Shift-JIS (`cp932`):** stock Sys4 runtimes expect Shift-JIS byte strings (`--encoding cp932` default in `alicesoft_tool.py`) and measure box width against fixed pixel/half-width metrics inside `System40.ini` / message functions.
- **CG / UI sprites:** menus and buttons frequently sit inside QNT/AJP/PMS sprites unpacked from `*A.ALD` / `*C.ALD`.
