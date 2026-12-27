# Handoff: continue from here

For the next coding session. Written on 27 December 2026 at checkpoint 34. Follow `AGENTS.md` first. If this file and the code disagree, trust the code and correct this file.

## What we want to achieve

The owner types "group ride from behind in rain". Iksha finds the exact moments in a video library of several terabytes on a NAS. The owner plays them and saves them as clips. Everything runs on the owner's computer, and media files are never changed.

The owner parked the duplicate review on 27 December 2026: "Let's build the solution first. I can work on resolving duplicates later." Do not return to duplicates unless the owner asks.

## Start here

1. Work on the branch `claude/hopeful-ramanujan-e8auqz`. Draft pull request #1 belongs to it. `main` holds only the original documents, so a new clone has to switch branches first.
2. Run `git status`, `git pull --ff-only` and `git log -5 --oneline`. Compare with `.iksha/checkpoint.json`.
3. Find out where you are:
   - **On the owner's computer (Windows):** follow "Local sessions" in `AGENTS.md`. The owner's catalogue may belong to another clone, so `..\state` can be missing. The file `Iksha.cmd` on the desktop names the right folder after `--state`. Check that it holds `catalogue.iksha.db`, and use that folder in the commands below. If you cannot find it, ask. Never create a second catalogue by mistake.
   - **In the cloud:** use generated files only. The library cannot be reached from there.
4. Run the tests: `uv run pytest`. On Windows some tests are skipped because they need another system.
5. Continue with "Next steps".

## Where things stand

| Part | State |
| --- | --- |
| Scan, resume, rescan, history | Works on the owner's library over SMB |
| Dates, cameras, events (Library page) | Works on the owner's library. Nobody has checked the dates by eye |
| Duplicates | Works on the owner's library. Fully compared, nothing deleted. Parked |
| Desktop icon, Add folder | The icon works on Windows. The Browse window was not confirmed |
| Clips with labels | Built and tested with generated videos |
| Review page (dark, blurry, still, very short videos) | Built. Not tried on real videos |
| Find by words | Works on the owner's library: first search 6 s, later ones under 0.5 s |
| Find by what videos show | Works with SigLIP 2 on the whole library: 18,876 videos, 281 hours. First search 6 s, later ones 1 s. Quality was judged only on cycling videos |
| Find by what is said | Runs with a real model, but the words are not usable yet: the model guesses the wrong language. Switched off in the owner's settings |
| Windows folder (`tools/windows`) | Built and checked on the owner's computer too, with an own desktop folder and an empty catalogue |

## Next steps, in order

### Speech: the language comes first

The plan of 27 December 2026 is carried out, and the run over the whole library is finished. The turbo model is downloaded, next to the state folder, and its entry is in `providers.json`. It is not selected under `use`, so that nobody starts a long run with it.

**What was found:** `speech_model.py` lets the model guess the language for every piece. In 26 samples from the owner's library it never guessed Telugu, although there is Telugu speech. It then writes English or other words that nobody said. With the language fixed to Telugu, it writes Telugu letters and was sometimes much surer, but nobody has checked the words.

1. **The owner judges ten clips** on a private page next to the state folder (`speech-20261227`): the guess (A) against fixed Telugu (B). Read the answer first.
2. **Add a language setting** to the speech program and its provider entry. It must be part of the stage settings, so that results of different languages never mix. Test first.
3. **If B is mostly wrong, another model is needed. Ask before the download.** Looked up, not tried: `vasista22/whisper-telugu-medium` (Apache-2.0, 3.06 GB file, 9.5 % wrong words on read sentences by its own card). Its file has to be converted for faster-whisper, and it is a pickle file, so open it only with a loader that runs no code. `ai4bharat/indicconformer_stt_te_hybrid_ctc_rnnt_large` (MIT, 0.52 GB) needs an account and another program. Real talk in wind will be worse than read sentences.
4. **Think about how the owner types.** Telugu words are often typed in Latin letters. The search compares letters, so `vaana` does not find `వాన`. This needs a decision before a large run.
5. The 35 transcripts of the first trial belong to the old setting. They do no harm and stay hidden.
6. A run over the whole library would take more than a day on the processor. Estimate again with the final model, and look at the graphics card first.
7. Then ten searches for spoken words, judged by the owner.

### Then

- **V05:** hide moments that were already used in a project. Not started. It needs one owner decision: what counts as used.
- **`footage.py`:** FFmpeg can end without an error when the drive stops in the middle. `speech.py` checks for that, `footage.py` does not, so a measurement may be cut off. Found by reading, not tested.

### Later

- **Search by picture:** 57 of 80 first results fit on the cycling videos. "Group ride from behind in rain" had 0 of 8, but the owner has little or no such footage and called the search good enough. Steep climbs are weak (2 of 8).
- **Acceptance:** about 20 tickets wait for the owner's review. Go through them in small groups, first those that the owner uses every day.
- **A real test:** V01 and V02 ask for moments that are labelled before the test, on rides that were never used for tuning. Nothing shows yet what the search misses.

## Commands

Run them in the repository folder. `--state` comes before the command.

```powershell
uv run iksha --state "..\state" summary
uv run iksha --state "..\state" coverage
uv run iksha --state "..\state" providers
uv run iksha --state "..\state" backup "..\backup-YYYYMMDD"
uv run iksha --state "..\state" review
uv run pytest
uv run python tools/check_ledger.py
```

- `review` prints an address with a secret token and runs until it is stopped. Never post that address anywhere.
- `coverage` prints no file names, so its output can be shared. Most other commands print private paths.
- Only one long job can run at a time. Close the owner's Iksha window before you pull or start a job.
- Long jobs can be stopped and continued. Finished work is kept. Do not watch them all the time, because that uses the owner's allowance.
- The owner's catalogue took many hours to build. Make a backup before the first run of code that changes the database format. Only `backup` leaves an old format as it is; every other command upgrades it. To try something, use a copy of the catalogue.

## Where to find things

| File | Purpose |
| --- | --- |
| `src/iksha/scanner.py`, `enumerate.py` | Read folders and update the catalogue |
| `src/iksha/content.py`, `duplicates.py` | Identity of files, copies, main folders |
| `src/iksha/stages.py`, `jobs.py` | Analysis steps with stored results, long jobs |
| `src/iksha/library.py`, `exif.py`, `containers.py`, `media.py` | Dates, cameras, events, FFmpeg |
| `src/iksha/footage.py`, `suggest.py` | Measurements and hints for the Review page |
| `src/iksha/find.py`, `moments.py`, `columns.py` | Search by words and by pictures, and the fast comparison |
| `src/iksha/speech.py`, `tools/speech_model/` | Write down and find what is said, and the program that runs the model |
| `tools/windows/` | Builds and checks the Windows folder |
| `src/iksha/providers.py` | Contracts for models, local programs and endpoints |
| `src/iksha/web/` | The review page: one Python server, one script, one style sheet |
| `docs/implementation-decisions.md` | Every decision with alternatives and costs. The owner asked for it, so keep it current |
| `.iksha/tasks.json` | The only tracker. `tools/check_ledger.py` checks it |

## Learned the hard way

- Ask which languages people speak in the videos before choosing a speech model. A generated English voice proves nothing about them.
- `tools/speech_model/check.py` repeats one sound. Whisper retries repeated text, so the time that it prints is more than twice too high.
- Fast on a small test is not fast on this library. Try new pages with about 150,000 generated entries.
- The network drive can stop answering for a short time. Say so on the page, and never treat it as "nothing there".
- Pages must not redraw while the owner uses a form. Cards open in the `#card` slot without a redraw.
- Text on the page has to explain why something is missing. A number that shrinks without a reason looks like data loss.
- Check pages in a real browser, not only with tests. Look at narrow windows and at script errors too.
- Try every command before you give it to the owner.
- On Windows, `ffmpeg` can be a small starter program (Chocolatey). Stopping only that one leaves the real FFmpeg running, and Iksha would wait forever. `media._stop` ends both.
- GitHub's Windows machines get the newest FFmpeg, Linux an old one. If only Windows fails, try the new FFmpeg first.
- Search by picture needs a whole scene. "Cycling in the rain" works, "rain" does not. Something is always shown as best, so test with footage that really contains it.

## How the owner likes to work

- Plain, simple language and short answers. Say what is proven and what is not.
- Run commands yourself where you can. If the owner has to run something, give text that can be pasted into PowerShell, with full paths and no variables.
- Decide small things yourself, record them in the decisions file, and keep pushing. Ask only about real decisions, one at a time.
- Do not send work to other paid tools or sessions. The owner starts cloud sessions personally. Subagents inside a session are fine for the plan above.
- At each checkpoint, show one important piece of code and ask one design question. The owner wants to learn from this project, and earlier sessions forgot it.

## Open questions for the owner

- D01, scope of the first release. Proposed, **not confirmed**: "The first release finds moments in my own videos by words, pictures and speech, and saves them as clips. Duplicate review is included as it is now, but not developed further."
- May FFmpeg be part of the Windows folder? Its licence needs a decision. The name and licence of the project (O01) come before any release.
- V05: what counts as used, a saved clip or only one that the owner marks?
- Which ten searches matter most?
- D01 to D05 and D07 are still open. The prototype's choices are not approvals.
