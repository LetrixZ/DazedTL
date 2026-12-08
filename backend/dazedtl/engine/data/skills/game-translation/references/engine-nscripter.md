# NScripter / ONScripter (`0.txt`, `nscript.dat`, `*.nsa`, `*.sar`)

## Detection & script decryption (`nscript.dat` / `0.txt`)

- **Indicators:** `nscript.dat` (XOR `0x84`-obfuscated single script) or plain `0.txt`–`99.txt` scripts alongside `arc.nsa` / `arc.sar` archives (`arc1.nsa`, etc.).
- **Tools (`tools/C++/NScripter/nscripter_tool.py`):**
  - `decode-dat` / `encode-dat`: symmetric XOR `0x84` codec between `nscript.dat` (`cp932` by default) and plain UTF-8 script text.
  - `unpack`, `pack-sar`, `pack-nsa`: pure-Python `.sar` and stored `.nsa` reader/writer. If an entry uses `.nsa` LZSS/SPB/NBZ compression flags, extract with `nsadec` / `sarconv` first.
  - `extract` / `patch`: extracts non-command dialogue lines and `select "..." ,*label` menu choices while keeping label names (`*start`) and control commands untouched.

## Wrapping, half-width text, & line endings

- **Two-byte vs one-byte English mode:** classic Japanese `nscripter.exe` wraps strictly on **full-width (2-byte CP932) boundaries** unless enabled for English/half-width text (`!` / `\` commands or ONScripter `-en` / `english` mode). Verify how the shipped executable handles ASCII spaces and word wrap on screen before shipping; otherwise spaces mid-byte cause awkward mid-word line breaks.
- **Preserve inline wait/speed codes:** keep `\`, `@`, `/`, `!w...`, `!s...`, `!d...`, `_` pause markers, and speaker brackets (`【Name】` / `[Name]`) aligned with voice clips and lip-sync waits.
- **Loose override:** loose `0.txt` often overrides `nscript.dat` only if `nscript.dat` is moved aside (stock `nscripter.exe` loads `nscript.dat` first if present!).
