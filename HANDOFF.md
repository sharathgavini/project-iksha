# Handoff: continue from here

For the next coding session. Written on 27 December 2026 at checkpoint 26. Follow `AGENTS.md` first. If this file and the code disagree, trust the code and correct this file.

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
| Find by what videos show | Two real models work, CLIP and SigLIP 2. Compared on one ride with a copy of the catalogue. **The owner has not judged the results yet**, and the owner's own catalogue has no model selected |
| Speech search, Windows installer | Not started |

## Next steps, in order

1. **Choose the model with the owner.** The owner agreed to download both on 27 December 2026. They are in a folder named `models` next to the owner's `state` folder, each with a `SOURCE.json`, and `models/environment` holds the packages for `tools/picture_model`. The page `compare-20261227/index.html`, also next to `state`, shows ten searches without saying which model is which. Ask for the line at its end.
2. **Set it up for the owner.** Write `providers.json` in the state folder: `command` is the Python of `models/environment`, `-P` and the full path of `picture_model.py`; `weights` is the folder of the model; `revision` is in `SOURCE.json`. Update the owner's clone first. The whole library may take about 10 hours, so ask before that, and check how long a search takes with 280,000 pictures.
3. **Tune with the owner.** Ask for about ten searches and which results were right. Then decide on the time between pictures (`EVERY` in `src/iksha/moments.py`), a stronger model, or fixed labels.
4. **After that:** search what people say (the transcription contract exists, nothing uses it), filter out moments that were already used (V05), and a Windows installer (O03).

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
| `src/iksha/find.py`, `moments.py` | Search by words and by pictures |
| `src/iksha/providers.py` | Contracts for models, local programs and endpoints |
| `src/iksha/web/` | The review page: one Python server, one script, one style sheet |
| `docs/implementation-decisions.md` | Every decision with alternatives and costs. The owner asked for it, so keep it current |
| `.iksha/tasks.json` | The only tracker. `tools/check_ledger.py` checks it |

## Learned the hard way

- Fast on a small test is not fast on this library. Try new pages with about 150,000 generated entries.
- The network drive can stop answering for a short time. Say so on the page, and never treat it as "nothing there".
- Pages must not redraw while the owner uses a form. Cards open in the `#card` slot without a redraw.
- Text on the page has to explain why something is missing. A number that shrinks without a reason looks like data loss.
- Check pages in a real browser, not only with tests. Look at narrow windows and at script errors too.
- Try every command before you give it to the owner.

## How the owner likes to work

- Plain, simple language and short answers. Say what is proven and what is not.
- Run commands yourself where you can. If the owner has to run something, give text that can be pasted into PowerShell, with full paths and no variables.
- Decide small things yourself, record them in the decisions file, and keep pushing. Ask only about real decisions, one at a time.
- Do not send work to other paid tools or sessions.

## Open questions for the owner

- Which of the two models finds better moments?
- Which ten searches matter most?
- D01 to D05 and D07 are still open. The prototype's choices are not approvals.
