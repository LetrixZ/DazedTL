# Unity Mono

**Indicators:** `<Game>_Data/Managed/Assembly-CSharp.dll`, `MonoBleedingEdge/`. Managed DLLs are real .NET assemblies (unlike IL2CPP) - readable directly in dnSpy and patchable directly with `Mono.Cecil` / `dnlib`.

## Delivery order (prefer standalone patches over BepInEx)

Ship a **standalone asset/DLL patch** (modified `*_Data/` files only, no mod loader) unless a concrete technical blocker prevents it:

1. **Loose / `StreamingAssets` files** — edit directly when the game reads them at runtime.
2. **Official localization locked to `ja`** — patch serialized scene/asset `localizationSettings` (`unity_patch.py`) or `Assembly-CSharp.dll` IL (`Mono.Cecil` / `dnlib`) directly instead of installing BepInEx.
3. **Direct asset replacement + IL patching** — patch `TextAsset`, `MonoBehaviour`, `TMP_Text`/`UI.Text`, PlayMaker FSMs, and `Texture2D` in `.assets`/`.resS`/`level*`/`*.bundle` using `tools/Unity Asset Patcher/unity_patch.py` (or `AssetsTools.NET` when UnityPy cannot round-trip a stripped asset), and patch hardcoded strings in `Assembly-CSharp.dll` via `tools/Unity Asset Patcher/managed_patch.py` (which uses `dnlib` so replacements have no length limit; use raw `Mono.Cecil`/`dnlib` directly only for custom IL logic edits). Check `StreamingAssets/aa/catalog.json` or `catalog.bin` for Addressables CRC/size checks when modifying `.bundle` files.
4. **Direct `TMP_Text`/`RectTransform` layout edits in assets** — set `m_enableAutoSizing`, `m_fontSizeMin`, `m_fontSizeMax`, `m_enableWordWrapping`, `m_overflowMode` directly in the scene/prefab assets instead of shipping `VBV`.
5. **BepInEx 5 fallback only when genuinely blocked** — use BepInEx 5 + Harmony only if standalone patching is blocked by encrypted bundles with no repacker, runtime-synthesized strings with no static source, or runtime logic requiring Harmony hooks. **Record the concrete blocker in `status.md`.** Never install BepInEx solely for `WindowTitle.cs`, layout auto-sizing, or convenience.

**Reference implementations:**
- `RP/Unity Mono (NTR Soccer)/` - Unity 2022.3, BepInEx 5.4.23, Pixel Crushers Dialogue System. The **official-localization-locked-to-ja** case (step 3). Mod at `.\mod\NTRSoccerEnglish\`.
- `RP/Unity Mono PlayMaker (CoinPussy)/` - Unity 2022.3, BepInEx 5.4.23, **no localization system and no strings in Assembly-CSharp at all**: everything is PlayMaker FSMs plus CSV TextAssets. Claude batch + live drivers, box-fitting (`reflow`/`shorten`), sha1-keyed CSV swap. See "PlayMaker games" below.

(`RP/` = `tools/Reference Pipelines/`.)

## Step 1 - extract with AssetRipper

`tools/.NET/AssetRipper/AssetRipper.GUI.Free.exe` (a download, see `tools/THIRD-PARTY.md`) → export the game to an `ExportedProject/`. This gives you decompiled `Assets/Scripts/Assembly-CSharp/*.cs` (readable) and all serialized assets as YAML (`.unity`, `.prefab`, `.asset`, `MonoBehaviour/*.asset`).

For DazedTL's census, `tools/Unity Text Dump/unity_dump.py` dumps every TextAsset and MonoBehaviour as text or JSON on Linux or Windows; `TypeTreeGeneratorAPI` rebuilds stripped type trees from `Managed/*.dll`, so no MonoBehaviour is left as raw bytes.

## Step 2 - find where the JP text lives

Search the export for untranslated text with the `JP_TEXT` class in `SKILL.md` ("What counts as untranslated text"), which counts Japanese punctuation as well as kana and kanji. It is almost never in `.cs` code - it's in serialized assets. The usual homes:
- **A dialogue database** - Pixel Crushers Dialogue System stores everything in one big `MonoBehaviour/*.asset` YAML (NTR Soccer: `Dialogue Database.asset`, 8 MB). Entries have base + per-language fields (`Dialogue Text` / `ja` / `zh` / `ko`).
- **A UI text table** - `MonoBehaviour/UI Localization Text Table.asset` (Pixel Crushers TextTable): `m_languageKeys` + `m_fieldValues`, each field with a value per language.
- **TextMeshPro components** in scenes/prefabs - `m_text:` fields (dominant. NTR Soccer had 79 TMP prefabs, 0 legacy `UI.Text`).
- **PlayMaker FSMs** - `stringParams` (plaintext YAML) and hex `byteData` blobs. Decode byteData as UTF-8/UTF-16LE and scan. Usually noise **but sometimes the entire script** - see below.
- **TextAssets** - `TextAsset/*.txt|.csv|.json` in the export, or `m_Script` inside `resources.assets`. CSV script tables live here.
- **StreamingAssets Addressables bundles** (`*.bundle`) - binary. Only if the YAML export is incomplete.

If a full JP sweep of the export finds nothing in `.cs` **and** nothing in a
localization asset, the game is almost certainly FSM-driven. Do not conclude the
text is encrypted - look at PlayMaker and TextAssets before reaching for a runtime
harvest.

Robust YAML field extraction: parse `- title: X` / `value: Y` pairs, join Unity's wrapped multi-line scalars (folds line-wraps as single spaces), handle single-quote `''` escaping. See `tools/Reference Pipelines/Unity Mono (NTR Soccer)/scripts/extract_text.py`.

## Step 3 - CHECK FOR AN OFFICIAL LOCALIZATION AND A MOD FOLDER FIRST

**Some games read loose text files themselves.** List the file paths in `Assembly-CSharp.dll`'s user strings (UTF-16LE) before building a plugin.
One game exports its CSV tables to `../CSV/` on first launch and reads them back, with per-language overrides in `CSV/Language/<name>/`; a translation ships as loose CSV files with no BepInEx at all.

**Many Japanese Unity games ship an official English localization, complete or partial, that is simply locked to `ja`.** Translation tables keyed by the Japanese text (`ニューゲーム,New Game`) count toward it. Before building any dictionary, check:
- Dialogue DB entries have non-empty English base fields (`Dialogue Text`) with `ja` as the variant.
- Scenes hard-code `localizationSettings: { language: ja }`.
- A TextTable has an English `Default`/`en` column.

If so, the entire job is **flipping the language** — first patch the serialized `localizationSettings` asset (`unity_patch.py`) or the language-selection method in `Assembly-CSharp.dll` via `Mono.Cecil` / `dnlib` so the patch ships standalone with zero mod loader. NTR Soccer was 2,590/2,595 strings already in official English; only 5 needed Mistral.

### Force-locale fallback mod (BepInEx, only when direct asset/DLL patching is blocked)
Harmony prefixes that rewrite the language to base/English on every entry point:
```csharp
// DialogueSystemController.SetLanguage(string language)  -> language = ""
// UILocalizationManager.set_currentLanguage(string value) -> value = ""
// Localization.set_language(string value)                 -> value = ""
// TextTable.set_currentLanguageID(int value)              -> value = 0   (0 = Default = EN)
```
Also clear the saved choice: `PlayerPrefs.SetString("Language", "")`. With language `""`, `Field.LookupLocalizedValue` returns base (English) fields and `TextTable.GetFieldTextForLanguage` falls back to the Default column (and for blank Defaults, to the field name, which is usually English too).

Adapt the entry points to the game's localization framework (Unity Localization `LocalizationSettings.SelectedLocale`, I2 Localization `LocalizationManager.CurrentLanguage`, or a custom manager - find it in the decompiled scripts).

## PlayMaker games (no localization, no strings in Assembly-CSharp)

Indicator: `PlayMaker.dll` in `Managed/`, thousands of `Fsm`/`actionData` blocks in
the YAML, and a JP sweep of `Assets/Scripts/` that comes back empty.

### Decoding `actionData`

PlayMaker serialises action parameters into parallel arrays. Each entry has a
`paramDataType` code selecting which typed column its value lives in
(`stringParams`, `intParams`, `fsmStrings`, …). **The codes are build-specific - do
not hardcode a table.** Derive it and prove it:

1. Sweep every `actionData` block, recording each `(paramDataType, column lengths)`.
2. Solve for the assignment where every column is consumed **exactly**.
3. Assert zero saturation violations. A wrong mapping silently reads the wrong
   column and you extract garbage that looks plausible.

Reference: `RP/Unity Mono PlayMaker (CoinPussy)/scripts/unitytl/pmparams.py`
(`tl.py derive` - run once per export, prints the solved table and the proof).

### Separating display text from engine keys

FSM strings are a mix of dialogue and machinery: state names, animator triggers
(`H_M字ピース`), `StringSwitch` comparison values. Translating a key breaks the game
logic silently. Classify by **site**, not by content:

- A string read by a text-setting action (`setTextmeshProUGUIText`, `UiTextSetText`) → display.
- A string used by `StringSwitch` / `StringCompare` / `SetAnimatorTrigger` → key. Denylist it.
- A string that is **both** (a name-box label that is also a switch value - `支配人`,
  `バニー`, `終了`) → translate it, because the dictionary hook runs on the text
  setter, *after* every FSM comparison has already happened. Exclude these from the
  denylist explicitly or they never translate.

Ship the denylist with the plugin: it also stops the untranslated-text log filling
with animator names.

### CSV script tables - standalone `TextAsset` patch first, chokepoint hook as fallback

Scripted dialogue often lives in `TextAsset` CSVs parsed through PlayMaker's DataMaker addon (`HutongGames.PlayMaker.Ecosystem.DataMaker.CSV.CsvReader.LoadFromString(string file_contents, bool, char)`).

- **Preferred (standalone):** patch the `TextAsset` `m_Script` and PlayMaker FSM `actionData` directly inside `.assets`/`.bundle` via `tools/Unity Asset Patcher/unity_patch.py patch-text`, preserving UTF-8 BOM state verbatim.
- **Fallback (BepInEx, only when standalone asset patching is blocked):** one Harmony prefix on `CsvReader.LoadFromString` swaps the whole file for a translated copy - every row at once, no per-cell ambiguity, no repack. Resolve it by name via
`AccessTools.Method("Namespace.Type:Method")` so the plugin still builds if the game
updates, and match the Harmony parameter name (`file_contents`) exactly.

**Key the swap on SHA-1 of the original file, not its name or header.** A CSV the
pipeline never saw then simply does not match and stays Japanese, which rules out
the one failure mode that is invisible in play: a stale translation silently
substituted for content it was not built from. Log the unrecognised file's header
and what to re-run. Ship a `DumpLoadedCsv` debug option that writes every CSV the
game parses - that is how you catch one the extractor missed after an update.

### BOM discipline

`TextAsset.text` **keeps** the UTF-8 BOM on Unity 2022.3. Two consequences:

- The first CSV field is a column key the FSMs look up by name. Adding or removing a
  BOM silently renames it. Preserve the caller's BOM state exactly - strip it for
  hashing, re-attach it if the input had one.
- Strings reaching the UI can carry one too. **`String.Trim()` does not treat U+FEFF
  as whitespace in .NET**, so a dictionary key without the BOM never matches one
  with it. Strip U+FEFF explicitly in your normaliser.

## Step 4a - standalone asset & `Assembly-CSharp.dll` patching (preferred)

1. **Inspect containers & fonts** with `tools/Unity Asset Patcher/unity_patch.py inspect <game_dir>` (lists `.assets`, `level*`, `.resS`, `.bundle` and flags `StreamingAssets/aa/catalog.json` / `catalog.bin`) and `unity_patch.py font-check <game_dir> [--plan <plan.json>]` (checks every `TMP_FontAsset` `m_CharacterTable` for missing ASCII or target characters).
2. **Patch `TextAsset`, `MonoBehaviour`, `TMP_Text`, and `UI.Text`** with `unity_patch.py patch-text <game_dir> --plan <plan.json> [--out <dir> | --in-place]`:
   - Always target by composite `(assets_file, path_id)`, never `path_id` alone.
   - Preserve `TextAsset` UTF-8 BOM state verbatim; strip `\r` (CR) from all TMP English strings (`unity_patch.py` rejects `\r` by default).
   - When a patched `.bundle` changes CRC, `unity_patch.py` updates `catalog.bin` / `catalog.json` CRCs automatically (or run `unity_patch.py catalog-crc <game_dir> --bundle <rel>` after external `.bundle` edits).
   - For stripped `MonoBehaviour`s where UnityPy cannot round-trip, fall back to `AssetsTools.NET` rather than switching to BepInEx.
3. **Patch hardcoded strings and sprite-font chains in `Assembly-CSharp.dll`** with `tools/Unity Asset Patcher/managed_patch.py`:
   - `list <game_dir> --jp-only --out literals.json` dumps every `ldstr` literal with local `sinks`, cross-method/field `deepSinks`, and `<MDToken>:<ILOffset>` site addresses (`siteGroups` when one literal feeds both UI and key/log sites).
   - `patch <game_dir> --plan <plan.json> [--out <dir> | --in-place]` uses `dnlib` (`managed/ManagedPatcher.csproj`) to mutate `ldstr` operands and rebuild the `#US` heap and metadata tokens cleanly with **no character/byte-length limit** (never patch `#US` bytes in-place, which caps replacements at the Japanese byte length). Pass `"at"` in a rule to patch only specific display sites.
   - `patch-glyphs <game_dir> --spec <glyphs.json> [--out <dir> | --in-place]` extends hardcoded `if (arg == "x") return sprites[n];` sprite-font chains with an `IndexOf` lookup block when adding characters to a custom sprite atlas.
   - `verify <orig_dll> <patched_dll> --expected <plan.json>` confirms identical type/method structure and untouched non-target IL instructions.
4. **Verify every patched file** (`unity_patch.py verify <orig> <patched> --expected <plan.json>`): every untouched `path_id` must have identical raw SHA-256 bytes, and every targeted `path_id` must read back its new value.
5. **Copy-only Visual QA probe (never shipped):** `visual-qa tour` / `tools/Screen Proof/Unity/proof.py` uses `managed_patch.py inject-probe` on the isolated copy's `Assembly-CSharp.dll` (no BepInEx); see `references/screen-proof.md` (`### Unity Mono`).

## Step 4b - BepInEx 5 dictionary hook (fallback only when standalone patching is blocked)

Only when standalone patching is genuinely blocked (document the blocker in `status.md`), build a BepInEx 5 plugin that hooks text setters and swaps JP→EN from a bundled JSON dict.
Reference: `tools/Reference Pipelines/Unity Mono (NTR Soccer)/mod/NTRSoccerEnglish/` (ported from `tools/Unity BepInEx Translation Plugin Template/SheepClickerTL/`, which is IL2CPP - for Mono, target `BaseUnityPlugin`/`Awake` not `BasePlugin`/`Load`, and reference the real `TMP_Text`/`Text` types directly).

Hooks (two coverage layers):
```
Prefix  TMP_Text.set_text(ref string value)             -> translate in place
Prefix  TMP_Text.SetText(ref string sourceText, bool)
Prefix  UnityEngine.UI.Text.set_text(ref string value)
Postfix TextMeshProUGUI.Awake / OnEnable (TMP_Text __instance)  -> refresh deserialized labels
Postfix TextMeshPro.Awake / OnEnable
Postfix UI.Text.OnEnable
```
The Awake/OnEnable postfixes catch text Unity wrote directly to the `m_text` backing field during scene deserialization (never goes through the setter). Re-assigning `t.text` there routes through the setter prefix.

`TranslationStore` (dict lookup): exact match, newline-normalized match (`\\n`/CRLF/trim), `{0}`-format-pattern matching (compile JP `得点 {0}/{1}` → regex, splice captures into EN template, **slot-aware** so `{1}は{0}`→`{0} is {1}` maps correctly), and a compose walk for concatenated strings.
**A key with a format placeholder is a pattern whatever kind of unit it came from**, so a per-game builder or store must decide by the key, as the template's `LoadAll` does, never by the unit's kind.
Labyrinth City Asylum's `GuildQuest.RewardPlayer` runs `string.Format` on a serialized dialogue line, `クエストクリア！\r\n報酬{0}ゴールドをもらった。`, before the typewriter shows it; its builder filed dialogue units as whole lines, so the key held a literal `{0}` and every reward amount stayed Japanese.
Match patterns with CRs removed from both the key and the game's text, as the template does, so the CRLF a scene serializes and the LF a script writes meet the same key.
**Test coverage with every placeholder filled** (`報酬101ゴールド`, not `報酬{0}ゴールド`): that game's in-game sweep looked up the unfilled template, which matched the literal key, so it reported full coverage while the dialogue box showed Japanese; Step 6's probes fill them for you.
**No English value holds a CR**, bare or in CRLF: TextMeshPro sets the pen back to the line's left edge on one (`if (charCode == 13) m_xAdvance = 0 + tag_Indent` in Unity 2022.3's `TextMeshProUGUI`), so the rest of the line draws over its start.
The same builder joined each dialogue translation into one paragraph by replacing LF only, and the source's CRLF left a CR in 13 English lines (`Quest Clear!\r Received a reward of 2000 gold.`); the template's store drops CRs from every value it loads, and a per-game builder must not write them.
**Give the store one `IsUntranslated` predicate built from `SKILL.md`'s `JP_TEXT` class**, and use it for the lookup gate, the untranslated log and the coverage test alike.
A gate on kana and kanji alone never looks up a punctuation-only line: Labyrinth City Asylum's dictionary had `……。` -> `...`, but its `HasJapanese` gate let 586 lines such as `……。` and `────!!!` through as Japanese, and its log and self-test sweep used the same check, so nothing reported them.
The predicate is true for `……。` and false for `...` and `♡`, so the English the store returns is never looked up again; leave out only the marks this game's English keeps on purpose.
**Gate the compose/pattern paths behind that predicate** and **reject a compose result that leaves any of it in the passthrough** - otherwise a 2-char key like `ん？` corrupts novel strings mid-word (`さん？`→`さHm?`).
Cap the hit/miss caches (dynamic timers/counters grow them unbounded).
Log every string the predicate matches but the store cannot translate to `untranslated.txt` for the QA loop.
Hand-rolled flat JSON parser (`{ "<jp>": "<en>" }`) - no external deps.

## Step 5 - build & install

Compile against the game's own DLLs (`<Game>_Data/Managed/`) + BepInEx core. Csc from VS is fine. **add `netstandard.dll` from the game's Managed folder** as a reference or you get `CS0012: type 'Object' ... netstandard`:
```powershell
csc /target:library /out:Mod.dll `
  /r:"$Managed\mscorlib.dll" /r:"$Managed\netstandard.dll" `
  /r:"$Managed\UnityEngine.CoreModule.dll" /r:"$Managed\UnityEngine.UI.dll" `
  /r:"$Managed\Unity.TextMeshPro.dll" /r:"$Managed\Assembly-CSharp-firstpass.dll" `
  /r:"$Core\BepInEx.dll" /r:"$Core\0Harmony.dll" *.cs
```
Install to `BepInEx/plugins/<ModName>/` with a `translations/` subfolder for the dict. Verify by launching 30s and reading `BepInEx/LogOutput.log` for "N plugins to load" and your hook count.

**Log your verbose swaps at Info, not Debug.** BepInEx's default disk `LogLevels`
excludes `Debug`, so a `LogDebug` line makes `VerboseLogging = true` look broken
unless the user also edits `BepInEx.cfg`.

## Step 6 - the coverage A-test

With the untranslated logger on, play a pass and diff what reached a text component
against what you extracted. On a real run this was **131 of 132 already extracted**,
and the one exception was built at runtime by joining two FSM variables - both of
which *were* extracted separately, and which the store's compose fallback splices.
So coverage was effectively total, and the test proved it rather than assuming it.

For a patch that carries a BepInEx plugin, run the plugin's coverage self-test before packaging, which DazedTL feeds and judges:

1. Run the project helper's `hook-probes` after each export: it writes every exported line as the game shows it, each `{0}`-style item and placeholder token filled with a number no line holds, to `.dazedtl/len-method/work/hook-probes.jsonl`.
2. Start the game once with the plugin installed. Copy `CoverageSelfTest.cs` from the template or NTR Soccer's mod and call `CoverageSelfTest.Run(Paths.GameRootPath)` once the store loads: it looks each probe up through the store the hooks use and writes what the game would show to `hook-results.jsonl` beside the list. If the game's own hooks gate or rewrite text before the store, do the same in it.
   A `launch-check` look that starts the game is such a start: its `probes` says whether the self-test wrote answers during it and for how many probes, so you need no start of your own.
3. Run `hook-probes --check`, with `--keep` and the marks this game's English keeps on purpose, if any (`SKILL.md`, "What counts as untranslated text"). It names each line that misses, keeps Japanese by `SKILL.md`'s class, holds a carriage return or drops its filled value; fix the store, start the game again and check again.
4. Go on once every line is clean or you could not fix the rest, and report plainly what the check found, each line you could not fix, or why it could not be judged.

Nothing waits for it: its result is a fact, which `state`'s probes and the patch's record hold and no screen shows, so your report is how the user learns of it. It is out of date once the export or the plugin's files change, so check again after either.
Any DLL in the patch's `BepInEx/plugins/` counts, a layout plugin's too: a game whose English is in its own files has nothing for the self-test to look up, so say that in your report and go on.

The logger uses the store's predicate, so punctuation-only lines reach the diff; check that at least one seen in the game, such as `……。`, shows up as translated.

Normalise both sides before diffing (unescape the logger's `\n`, strip BOM and CRLF)
or you will chase phantom misses. That same diff is what surfaced the U+FEFF bug.

## Step 7 - fit the text to its boxes

TMP renders CJK already, so EN needs no font work - but it will overflow boxes
authored for full-width glyphs, and **matching the source's line count does not
prevent it**. Measure the box and wrap to it: `references/text-fitting.md`, toolkit
at `tools/Text Fitting/layout.py`. For standalone patches, edit `TMP_Text` /
`RectTransform` layout fields (`m_enableAutoSizing`, `m_fontSizeMin`,
`m_fontSizeMax`, `m_enableWordWrapping`, `m_overflowMode`) directly in the
scene/prefab assets via `unity_patch.py`. Auto-sizing via BepInEx
(`tools/Unity BepInEx Text Layout Plugin/VBV`) is only a fallback when building a
BepInEx patch, never a reason to add BepInEx to a standalone patch.

## Images held in `.assets` and `.resS`

The Images steps read and write loose PNGs, so for Unity they run on the folder you exported the textures to (`images --scan --root <folder>`).
The game never reads that folder: an image Images reports applied is in the folder only, and its `install` says so, until you write it back into the serialized file the game loads.

Use **`tools/Unity Asset Patcher/unity_patch.py patch-textures`** (which implements every rule below):

- Name each exported texture by its assets file and path ID, and write it back by both `(assets_file, path_id)`.
  A path ID is unique only within one file, so another file can hold a different texture under the same ID; in Kaikanko Osawari Densha, a repack keyed on the ID alone painted 7 textures into the wrong file.
- Write only the pixels.
  A `Texture2D` whose `m_StreamData` names a `.resS` file keeps its pixels at that offset and size: encode the edit in the texture's own format and size and splice those bytes at `[offset : offset + size]`, leaving `.assets` and every other byte of `.resS` alone.
- Never save a whole serialized file you loaded to change one object.
  In Kono Mesugaki Kakugou Shiro, saving `sharedassets*.assets` with UnityPy wrote every unchanged object back empty, and the file fell from 4.18 MB to 547 KB.
- Read back what you wrote: `unity_patch.py` reloads the file, verifies every untouched object's raw SHA-256 against the original, and decodes targeted objects before replacing the destination.
- Pack the written files into the patch's runtime manifest, and check each image in the game before you package.

## Game updates: keep unit IDs stable

organize reuses an earlier translation only for a unit whose ID and source text are both unchanged (`direct-workflow.md`).
Unity path IDs and CSV row numbers shift between releases, so build unit IDs from what stays: the asset or table name with the row's own key or field, never a path ID or row number.

## Step 8 - ship it: a build for players, not for you

### Standalone asset-replacement release (preferred)
- Ship **only** the modified `*_Data/` files (`.assets`, `level*`, `.resS`, `.bundle`, `Managed/Assembly-CSharp.dll`, `StreamingAssets/`), translated readme files, and `GameUpdate` (if enabled), laid out to extract over a clean matching game copy.
- **Skip runtime window-title hooking** on standalone patches — never install BepInEx solely for `WindowTitle.cs`, and still **never** modify `productName` or `companyName` (which name the save folder).
- Exclude `tools/`, the AssetRipper export, `__pycache__`, and any `*.bak`/`*.tmp` files. Test installation over a clean matching game copy before packaging.

### BepInEx release (only when BepInEx fallback was used)
The dev install logs everything on purpose. A release must not, or the first thing
a player sees is a console window full of Harmony chatter.

```
BepInEx.cfg   [Logging.Console] Enabled = false     # no console window
              [Logging.Disk]    Enabled = false     # no LogOutput.log
plugin cfg    VerboseLogging   = false
              LogUntranslated  = false              # no untranslated.txt
              DumpLoadedCsv    = false
```

Several sections of `BepInEx.cfg` share the key name `Enabled`, so edit
**section-aware** - a blind `Enabled = true -> false` also disables the chainloader
and the patch silently stops loading.

Exclude from the copy: your `tools/`, the AssetRipper export, `BepInEx/cache/`
(machine-specific, regenerates), `LogOutput.log`, `untranslated.txt`, `__pycache__`.
Keep `winhttp.dll`, `doorstop_config.ini` and `.doorstop_version` - drop those and
BepInEx never loads, and the game just runs in Japanese with no error.

Title the window with the project helper's `window-title` text.
Unity titles it with `productName`, which with `companyName` names the save folder (`persistentDataPath`), so never change either: set the window's own text with `WindowTitle.cs` from `tools/Unity BepInEx Translation Plugin Template/SheepClickerTL`, called from the plugin's `Awake`, its `Title` the helper's text.
It calls `SetWindowTextW` on this process's visible `UnityWndClass` window and checks it every second, so the title lands once the window exists and returns if the game resets it.
Labyrinth City Asylum (Unity 2022.3 Mono, BepInEx 5) ran the same calls from a hidden `DontDestroyOnLoad` object's coroutine, because coroutines on BepInEx's manager object never ran there; the template's timer needs no Unity object at all.
Read the title from the running window before shipping.

Ship **two** artefacts. The patch-only archive (plugin + `translations/` + config +
readme, laid out to extract over a game folder) is a couple of hundred KB and is the
one you can hand out. A full repack is the game itself and a licensing question, not
a technical one.

**Key the translated readme files by file name, never by position**, and give the extractor and the builder one list of them that names the files it leaves out.
Labyrinth City Asylum's tools numbered readme units by position among the game folder's sorted `*.txt` files; the publish step then wrote `repo-description.txt` beside the game, which sorts first, so a plain rebuild would have written the cheat readme's English into it and the credits' English into the cheat readme.
Have the builder stop before writing anything when a readme line lands on no line with text.

Verify by running the distribution copy and confirming no `LogOutput.log` and no
`untranslated.txt` appear. The general release discipline, including what a
release archive holds, is in `playtesting-and-release.md`.

**Windows gotcha:** `[` and `]` are wildcards to PowerShell's path parser, so a
folder like `Game [English v1.0]` makes `Copy-Item`/`Compress-Archive` match nothing
and succeed silently - producing an empty archive with no error. Use `-LiteralPath`,
or build the archive from a language that does not glob.
