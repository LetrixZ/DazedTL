<!-- The next release's notes; see docs/development.md#release-notes. -->

### Added

- **Workspace:** work on several games at once in separate Remote access browser tabs, with deduplicated alerts across all active projects.
- **Translation:** switch API connections and edit model settings, including thinking effort, directly from project translation options without leaving the game.
- **Project:** a game takes a **Rename** on its page, so games opened from a folder called "translation" are told apart; its folder keeps its name.
- **Translate:** an Assistant-led project can have its assistant only extract images, leaving investigating and translating them to you in the Images tab.
- **Settings > Remote access:** drive this install from another computer's browser, with a token and its own address and port.
- **Translate:** Assistant-led knows the SAS5 engine, with tools for its .sec5 text, .exe UI resources and .iar images, and keeps ASCII tildes.
- **Release:** while a ZIP build packs a large file, it now shows how much of that file is written.
- **Checkpoints:** your assistant can now correct a game version recorded wrong or as `initial-unversioned`, and every checkpoint stays as it was.
- **Lines:** a sidebar page lists every line of the game beside its translation, file by file, with search across files and a Not translated filter.
- **Lines:** a line not yet translated says why, such as a provider error or a refusal, and the open file sums its reasons.
- **Lines:** in Guided steps, click a translation to edit it; Save writes the game, and later runs, Apply and Text QA keep your edit.
- **Lines:** in Assistant-led and Manual too, click a translation to edit it; later runs keep your edit and never send its line again.
- **Lines:** in Guided steps, an MV or MZ map lists the game-code text Other event text translates after its command, counted apart.
- **Runs:** a run's status and buttons show beside the page title and on Lines; Checkpoints lists paid runs; Save diagnostics writes a bug-report file.
- **Window title:** a game with Forge installed adds its cheats key after your translator name, such as `| Cheats: F10`.
- **Images:** a picture the game holds as WebP is read and written as the game has it, instead of failing as a broken PNG.
- **App:** DazedTL keeps the computer awake while a run, an estimate or another operation is in progress, and lets it sleep once that ends.

- **Translate:** a Lines icon on each file row opens that file in Lines.
- **Project:** start DazedTL with a game folder path and optional project name to open or create it right away.
- **Remote access:** a browser tab whose game needs you marks its icon and title, so you find it among several open tabs.
- **Maps & events:** quest titles and descriptions hidden in comments now translate, with Comment text and Other event text on.

- **Translate (Unity):** extraction scans the game into units deterministically, reporting unreadable files, set-aside strings and missing glyphs.

### Changed

- **Translate:** an address term stays as it is used, "Onii-chan" as a pet name and "my older brother" as a relationship.
- **Translate:** every character is treated as fictional and of no age, and no line is softened over one.
- **Assistant-led:** your assistant now hands each part of the work, and in Assistant only the translation too, to subagents of its own.
- **Guided steps:** your assistant now hands each copied task, except Text QA and a thorough Names & glossary task, to a subagent of its own.
- **Projects:** the app answers faster while a translation runs in a project with a long history of saved runs.

### Removed

- **Project:** the History tab and Inspect run are gone; each run's buttons and cost are in Checkpoints > Runs.

### Fixed

- **Translate:** a provider failure now carries the provider's own reason, scrubbed, and leaves a diagnostics record.
- **Translate:** OpenRouter Batches can now be cancelled, ending their billing sooner.
- **Translate:** a launch check without `--text` now names the texts an earlier step named.
- **Translate (Unity):** a label's bracket span, such as a save slot's, is no longer a protected token.
- **Versions:** an update now says preparation is needed only if the first version was converted, with a copyable task.
- **Translate:** an OpenRouter Batch on a Google model no longer fails every request with "Invalid response_json_schema".
- **Translate:** a Batch run no longer stops with "status failed (HTTP 404)" over a batch OpenRouter had just accepted.
- **Translate:** a Batch run no longer fails with its sent requests unread when the glossary or guidance is edited while it waits.
- **Translate:** an Assistant-led run no longer fails a whole request over one line that broke a code, and says how many lines it kept untranslated.
- **Translate:** accepting a batch now rejects speaker-name echoes and one-line shifts instead of passing them.
- **Translate:** stale-file refusals name the changed files and point corrections on an older run to the latest organized run.
- **Text QA:** applying corrections no longer stops with "Recover that run first" for lines an earlier run translated.
- **Text QA:** ordinary Japanese-to-English lines are no longer flagged for an unusual length, nor "Scene 1" as a number mismatch.
- **Release:** the playtest plays common-event stops, skips battles a game ships no enemy art for, and accepts a censor mask Text QA keeps.
- **Release:** the playtest's fixes reach the game when nothing new breaks, even beside a problem no fix removes.
- **Release:** the playtest no longer lists MZ's splash screen as a plugin screen, nor blames Game End on a title started from pictures.
- **Release:** a game whose text is all in its images can be packaged.
- **Release:** the assistant's patch no longer leaves out a file it translated without saying so.
- **Images:** an image applied to a decoded folder no longer reads as in the game, nor as changed when its report is read again.
- **Images:** an image task names each variant family once, so copying a big game's investigation task no longer fails as too large.
- **Release:** the assistant's patch waits for a GameUpdate repository instead of shipping the updater without one, or builds once GameUpdate is off.
- **Translate:** a file left at Needs review with lines in Japanese, such as a question or narration, sends them instead of saying Nothing to translate.
- **Event text:** CBR_eroStatus report lines translated with the `_subject=` pattern now keep quotes, underscores and equals signs without breaking the game's script.
- **Speaker names:** a speaker scan saved before numbered portrait codes were read now asks to be scanned again, so its names list includes those speakers.
- **Speaker names:** names shown in 【】 or the name box that hold marks such as ？ or ！ are found and translated in a Batch.
- **Assistant-led and Text QA:** read `\N[2]` or ？？？ before speech as names and coloured notices as text, like Guided; reviews in progress need preparing again.
- **Images:** an Assistant-led project set to extract images only finishes its Images phase once the scan indexes them, without asking to investigate or translate.
- **Translate:** an assistant's request now carries its `request_sha256` directly, and a receipt mismatch names the expected fingerprint.
- **Text QA:** parallel workers on Windows no longer fail with `[Errno 36] Resource deadlock avoided` on the task lock.
- **Text QA:** status now names open questions, blocked bundles needing a new reviewer name, and finished stages ready to advance.
- **Release:** the playtest bounds overflow and room checks by the message contents bitmap size, and advances splash or pretitle scenes before choosing New Game.
- **Assistant-led Progress:** after you approve a translation run, "Needs you: Approve" no longer stays when your assistant reports the wait again before it notices.
- **Visual QA:** tours now start without a bounded-text error, and orchestrate and checks finish no longer fail once a Visual QA report exists.
- **Text QA:** correcting a reused line after raising its character limit and re-organizing now checks against the new limit instead of the old one.
- **Assistant-led Progress:** reporting a phase change without naming the text export now inherits the saved export instead of failing over an unknown text total.
- **Assistant-led patch:** packaging now lists every unmet check and the GameUpdate repository gate in one refusal instead of one at a time.
- **Assistant-led Progress:** a progress report leaving a phase out keeps its last state instead of resetting it to pending.
- **Visual QA:** a tour whose captures are all blank now reports a coverage gap instead of game faults, and names the missing IL2CPP probe.
- **GameUpdate:** players without PowerShell 7 can update from GitGud again, including on Windows 10; recreate the game's GameUpdate files and push to pass it on.
