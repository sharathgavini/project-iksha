# Handoff: continue from here

For the next coding session. Written on 27 December 2026 at checkpoint 44, updated on 2 January 2027 at checkpoint 48. Follow `AGENTS.md` first. If this file and the code disagree, trust the code and correct this file.

## What we want to achieve

The owner types "group ride from behind in rain". Iksha finds the exact moments in a video library of several terabytes on a NAS. The owner plays them and saves them as clips. Everything runs on the owner's computer, and media files are never changed.

**The goal since 2 January 2027, in the owner's words:** "if I have 30 minutes of clip, i need recommendations for 30 sec to 1 min clips that can be extracted from them, the analysis has to be intelligent. For social media. so that should be our goal." Also: "there should be no compromise in quality and no footage should be left over", "Duplicates should be left as is", and "No clip should ever be deleted automatically."

The owner parked the duplicate review on 27 December 2026: "Let's build the solution first. I can work on resolving duplicates later." Do not return to duplicates unless the owner asks.

## Start here

1. Work on the branch `claude/hopeful-ramanujan-e8auqz`. Draft pull request #1 belongs to it. `main` holds only the original documents, so a new clone has to switch branches first.
2. Run `git status`, `git pull --ff-only` and `git log -5 --oneline`. Compare with `.iksha/checkpoint.json`.
3. Find out where you are:
   - **On the owner's computer (Windows):** follow "Local sessions" in `AGENTS.md`. The owner's catalogue may belong to another clone, so `..\state` can be missing. The file `Project Iksha.cmd` on the desktop names the right folder after `--state`. Check that it holds `catalogue.iksha.db`, and use that folder in the commands below. If you cannot find it, ask. Never create a second catalogue by mistake.
   - **In the cloud:** use generated files only. The library cannot be reached from there.
4. Run the tests: `uv run pytest`. On Windows some tests are skipped because they need another system.
5. Continue with "Next steps".

## Where things stand

| Part | State |
| --- | --- |
| Scan, resume, rescan, history | Works on the owner's library over SMB |
| Dates, cameras, events (Library page) | Works on the owner's library. Dates agree with the file names for 99.7 % of 12,096 files that have both. 18 % of the files have no date |
| Duplicates | Works on the owner's library. Fully compared, nothing deleted. Parked |
| Desktop icon, Add folder | The icon works on Windows. The Browse window was not confirmed. The Mac icon is checked only by tests |
| Clips with labels | Tried with three real videos on a copy of the catalogue. They stay the same after a new scan |
| Review page (dark, blurry, still, very short videos) | Built. Not tried on real videos |
| New page (light, dark, clips by dragging, 360 in its app) | Built. Tried only with generated videos in Chromium |
| Clip suggestions of 30 to 60 s for social media, from one video or a whole event | Built in `highlights.py`. Tried only with generated videos and a stand-in model, so nothing shows yet how good they are on real footage |
| Clips as new MP4 files, outside the library | Built in `export.py`. Tried only with generated videos, also HDR, 5.3K and turned ones |
| Find by words | Works on the owner's library: first search 6 s, later ones under 0.5 s |
| Find by what videos show | Works with SigLIP 2 on the whole library: 18,876 videos, 281 hours. First search 6 s, later ones 1 s. Quality was judged only on cycling videos |
| One-command install (`install.ps1`, `install.sh`) | Windows: works on a clean GitHub machine at `4870aab`, where the installed Iksha listed, saw and found three generated videos. Mac: works on a clean GitHub machine with an Apple chip at `99f6946`, with update and removal. Not tried on a person's own Mac |
| Windows folder (`tools/windows`) | Built and checked on the owner's computer too, with an own desktop folder and an empty catalogue |

## Next steps, in order

### Dropped: speech search

On 27 December 2026 the owner said: "I don't need that capability altogether." It was removed. On 2 January 2027 the owner wrote "Speed search is needed", right after a list that named speech search as dropped. It may mean speech search or a fast search. Ask before building or proposing it. The code is in the Git history up to `8d152e8`. `requirements.md` still names transcripts as a filter. That is the owner's document, so it was left as it is.

### Next

- **First release (D01), decided by the owner on 27 December 2026:** "The first release finds moments in my own videos by words and pictures, and saves them as clips. Duplicate review is included as it is now, but not developed further." It includes an easy setup for the picture model. Not included: clip export. The owner asked for it on 2 January 2027 ("Build clip export"), and it is built.
- **Installing, decided by the owner on 27 December 2026:** a standalone setup with one command, for Windows (`install.ps1`) and Mac (`install.sh`). No Docker, and no zip. Do not propose them again. Everything goes into one folder. `iksha setup` (`src/iksha/setup.py`) gets FFmpeg and the picture model after asking. The `install` job on GitHub runs both files on clean machines. `install.*` name this branch as their source, and also show the address of `uninstall.*` on this branch. Change both to `main` after the merge.
- **FFmpeg:** the owner chose on 27 December 2026 that the same setup downloads it, with a fixed version and its own question. Built and tried with the real download. It goes next to the catalogue, and an installed FFmpeg is always used first.
- **Approval:** go through the finished tickets with the owner in small groups, first those that the owner uses every day. The owner chose this on 27 December 2026. Accepted: listing the library (I02, I03, I04), duplicates (C01 to C04), Library page and clips (H01, R02), models and privacy (A01, A02, A05, A06, T01). Listing and reuse (I01, I05 to I10) were accepted too. They stay open until D02 to D04 and D07 are decided. Not accepted yet: the Review page (R03).
- **V05 is skipped:** the owner does not want to hide used moments now. Do not propose it again.
- **In the cloud, 27 December 2026 (checkpoint 43):**
  1. Mac jobs: all nine GitHub jobs passed at `ff28808`, three of them on Macs. GitHub often has no free Mac and cancels such jobs after 15 minutes. Then the next push starts them again. An Intel Mac (`macos-15-intel`) is no way out: installing FFmpeg took more than 10 minutes there. Homebrew's FFmpeg cannot write Vorbis sound, so the generated video uses Opus.
  2. Done: `footage.py` reads a video again if its end is missing, and stores nothing if the two readings differ.
  3. Done: the Find page says when the processor does the work.
  4. Done: `uninstall.ps1` and `uninstall.sh`. The installation shows how to update and how to remove at its end. The `install` job on GitHub now also updates and removes Iksha (`tools/check_remove.py`). Passed on a Mac at `99f6946` and on Windows at `b052a44`.
  5. Done: the owner accepted I01 and I05 to I10 on 27 December 2026. The cloud list is finished.
- **New page, done on 2 January 2027:** the owner approved `design/mock.html` ("perfect, do it"). It is built as described in `design/spec.md`. The owner also said: "When I encounter a 360 video, I should be able to play it on insta 360 player from the browser, I don't care whether it runs in the browser or opens up in the PC." So every recording can be opened in its own program, and a 360 recording has that as its main button. Not tried with the real Insta360 Studio. A 360 player inside the page is not planned.
- **Clip suggestions, next steps:** try them on real videos of the owner and note which ones they would post. Then adjust the texts and weights in `highlights.py`, or try a model that understands whole scenes.
- **Only on the owner's computer:** scanning the library again (one new folder waits for it), updating the owner's own Iksha (it is still at `671bccb`), the Review page on real videos (R03), **the new page with real videos and the button for the 360 app**, and removing the trial folders. Ask before each.

### Later

- **Search by picture:** 57 of 80 first results fit on the cycling videos. "Group ride from behind in rain" had 0 of 8, but the owner has little or no such footage and called the search good enough. Steep climbs are weak (2 of 8).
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
| `src/iksha/export.py` | Makes a new video file from a clip |
| `src/iksha/highlights.py` | Suggests short clips from a long video or an event |
| `tools/windows/` | Builds and checks the Windows folder |
| `src/iksha/providers.py` | Contracts for models, local programs and endpoints |
| `src/iksha/web/` | The page and its server. `base.js`: helpers, pictures. `manage.js`: folders, jobs, duplicates, clocks. `player.js`: an open recording and clips. `app.js`: Find, Library, Clips, Review and the way between pages |
| `docs/implementation-decisions.md` | Every decision with alternatives and costs. The owner asked for it, so keep it current |
| `.iksha/tasks.json` | The only tracker. `tools/check_ledger.py` checks it |

## Learned the hard way

- A library can report its use even if it opens no connection itself. ONNX Runtime does this through Windows. Look for it before adding a library.
- Fast on a small test is not fast on this library. Try new pages with about 150,000 generated entries.
- The network drive can stop answering for a short time. Say so on the page, and never treat it as "nothing there".
- Pages must not redraw while the owner uses a form. Cards open in the `#card` slot without a redraw.
- Text on the page has to explain why something is missing. A number that shrinks without a reason looks like data loss.
- Check pages in a real browser, not only with tests. Look at narrow windows and at script errors too.
- Try every command before you give it to the owner.
- A graphics driver can end the whole model program, without a Python error. So setup tries the graphics card and the processor in separate starts.
- This repository uses SHA-256 commits. `uv tool install git+https://...` cannot read them. The address of GitHub's zip file works.
- On Windows, `ffmpeg` can be a small starter program (Chocolatey). Stopping only that one leaves the real FFmpeg running, and Iksha would wait forever. `media._stop` ends both.
- FFmpeg can end without an error when a network drive stops in the middle. Never take a short result for the end of a file. `footage._whole` shows how.
- Windows lets a folder be renamed while a program inside it runs, but not deleted. Look for the running program first.
- GitHub's Windows machines get the newest FFmpeg, Linux an old one. If only Windows fails, try the new FFmpeg first.
- Search by picture needs a whole scene. "Cycling in the rain" works, "rain" does not. Something is always shown as best, so test with footage that really contains it.

## How the owner likes to work

- Plain, simple language and short answers. Say what is proven and what is not.
- Run commands yourself where you can. If the owner has to run something, give text that can be pasted into PowerShell, with full paths and no variables.
- Decide small things yourself, record them in the decisions file, and keep pushing. Ask only about real decisions, one at a time.
- Do not send work to other paid tools or sessions. The owner starts cloud sessions personally. Subagents inside a session are fine if the owner asks for parallel work.
- At each checkpoint, show one important piece of code and ask one design question. The owner wants to learn from this project, and earlier sessions forgot it.

## Open questions for the owner

- A window of its own: on 27 December 2026 the owner asked whether Iksha has one or runs in a browser only. It runs in the browser. An own window is possible later. The owner has not said whether they want it, so do not build it unasked.
- The name (project-iksha) and the licence (Apache-2.0) were decided by the owner on 27 December 2026. People see it as "Project Iksha", without the hyphen. Only technical names, such as the repository, the package and the zip file, are `project-iksha`. The command and the Python module stay `iksha`. Do not ask again about the name. Contribution rules are still open (O01). Should LICENSE or a NOTICE file name the copyright owner? The owner writes that line.
- Which ten searches matter most?
- D02 to D05 and D07 are still open. The prototype's choices are not approvals.
