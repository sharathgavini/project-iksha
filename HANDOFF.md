# Handoff: continue from here

For the next coding session. Written on 27 December 2026 at checkpoint 24. Follow `AGENTS.md` first. If this file and the code disagree, trust the code and correct this file.

## What we want to achieve

The owner types "group ride from behind in rain". Iksha finds the exact moments in a video library of several terabytes on a NAS. The owner plays them and saves them as clips. Everything runs on the owner's computer, and media files are never changed.

The owner parked the duplicate review on 27 December 2026: "Let's build the solution first. I can work on resolving duplicates later." Do not return to duplicates unless the owner asks.

## Start here

1. Work on the branch `claude/hopeful-ramanujan-e8auqz`. Draft pull request #1 belongs to it. `main` holds only the original documents, so a new clone has to switch branches first.
2. Run `git status`, `git pull --ff-only` and `git log -5 --oneline`. Compare with `.iksha/checkpoint.json`.
3. Find out where you are:
   - **On the owner's computer (Windows):** follow "Local sessions" in `AGENTS.md`. The owner's catalogue is expected in a folder named `state` next to the repository folder, so `..\state`. Check that it holds `catalogue.iksha.db`. If it is not there, ask. Never create a second catalogue by mistake.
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
| Find by words | Built at checkpoint 23. Not tried on the real library |
| Find by what videos show | Built at checkpoint 23. Tested only with a stand-in that knows three colours. **No real model is connected** |
| Speech search, Windows installer | Not started |

## Next steps, in order

1. **Try Find by words on the real library.** Make a backup first (see "Commands"). Start Iksha, search for words that occur in folder names, and check that results, pictures, filters and playback work. Measure how long the first and second search take. The first one builds the index.
2. **Look at the computer.** Find the graphics card, its memory, the free disk space and the Python version. Tell the owner in plain words what this means for models.
3. **Connect the first real picture model.** The suggestion is CLIP ViT-B/32 in ONNX format, about 600 MB. It also runs without a graphics card. **The owner has not agreed to a download yet.** Ask once, with source, size, licence and target folder. After a yes:
   - Write a small worker program that reads one JSON line per request and writes one JSON line per answer. `tests/colour_model.py` is a working example of the contract, and `PictureRequest` in `src/iksha/providers.py` defines it.
   - Give the worker its own environment, so that Iksha itself keeps having no dependencies.
   - Keep the weights outside the repository and outside all scanned folders. Record source, licence and SHA-256.
   - Select it in `providers.json` in the state folder. `select_model` in `tests/test_find.py` shows the format.
   - Test the worker with a few pictures whose content is known, before any large run.
4. **Let it see one small folder.** Use "Let Iksha see videos" on the Find page. Report seconds per hour of video, and let the owner judge the results. Do not start with the whole library.
5. **Tune with the owner.** Ask for about ten searches and which results were right. Then decide on the time between pictures (`EVERY` in `src/iksha/moments.py`), a stronger model, or fixed labels.
6. **After that:** search what people say (the transcription contract exists, nothing uses it), filter out moments that were already used (V05), and a Windows installer (O03).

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
- The owner's catalogue took many hours to build. Make a backup before the first run of code that changes the database format.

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

- May the first model be downloaded, and which one?
- Which ten searches matter most?
- D01 to D05 and D07 are still open. The prototype's choices are not approvals.
