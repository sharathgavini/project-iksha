# Speech search and Windows setup: implementation plan

> **Closed.** The Windows folder is built. Speech search was built and then removed, because the owner does not need it (27 December 2026). Do not carry out the speech parts again.

> **For agentic workers:** the owner asked for parallel work. Give each track to its own subagent in its own worktree. Use superpowers:subagent-driven-development if it is installed; this plan also works without it. Tick the boxes as you go.

**Goal:** The owner finds moments by what people say, and can set up Iksha on Windows without typing commands.

**Architecture:** Speech follows the design of the picture search: a stage stores results per recording, a separate local program holds the model, and the Find page shows its results apart from facts. The Windows setup is a zip with its own Python, built by a script. It is never published by an agent.

**Tech stack:** Python 3.12 and 3.13 standard library, SQLite, FFmpeg, plain JavaScript. The speech program has its own environment.

**Spec:** `requirements.md`, sections 5 to 7, and tickets V04, A01, A02, O01 and O03.

## What the owner said

- "2 AND 3 yes, we should" (speech search and Windows installer), then: plan first, implement in parallel, start it in a cloud session.
- D01 is still **open**. The proposed sentence was not confirmed: "The first release finds moments in my own videos by words, pictures and speech, and saves them as clips. Duplicate review is included as it is now, but not developed further."

## Global constraints

- Cloud sessions use generated files only. No model weights are downloaded, and no real media or catalogue is used.
- Iksha itself keeps `dependencies = []`.
- Never publish, release, merge, or upload a build, not even as a workflow artifact. The repository is public, and O01 (name and licence) belongs to the owner.
- No private paths, names or pictures in the repository, tests or logs.
- Everything a model or a file says is untrusted: validate it, and show it as text only.
- If the drive does not answer, store nothing. `StageError` means that the file itself is bad.
- No change to the database format is needed. Results go into `stage_results`.
- Page texts are short and plain, and say why something is missing.

## Tracks and who owns which file

| Track | Owns | Needs |
| --- | --- | --- |
| A Speech in Iksha | `src/iksha/speech.py`, `find.py`, `jobs.py`, `src/iksha/web/*`, `tests/test_speech.py`, `tests/speech_model.py`, `tests/test_find.py` | nothing |
| B Speech program | `tools/speech_model/*` | the contract below, nothing from A |
| C Windows setup | `tools/windows/*`, `src/iksha/desktop.py`, `src/iksha/cli.py`, `tests/test_desktop.py`, `.github/workflows/tests.yml` | nothing |
| Coordinator, last | `HANDOFF.md`, `.iksha/*`, `docs/implementation-decisions.md` | A, B and C |

A, B and C can run at the same time. No track edits a file of another one. If it has to, it reports that to the coordinator instead.

**Contract between A and B** (exists as `TranscriptRequest` in `src/iksha/providers.py`; do not change it):
- Request, one line: `{"task": "transcription", "weights": PATH, "audio": BASE64_WAV}`, where the sound is WAV, 16 kHz, one channel, 16 bit.
- Answer, one line: `{"segments": [{"start": 1.2, "end": 3.4, "text": "..."}]}`, in seconds from the start of that sound. No speech gives an empty list.

## Review focus

Each line has its test in the named task.

1. Wind and engine noise, the normal sound of a ride: the result is empty, not invented words (B1; real quality only on the owner's computer).
2. A word at the border between two pieces of sound is found once, not lost or doubled (A1).
3. Scripts with vowel signs, such as Hindi: a word stays one word in the search (A2).
4. The NAS drops out in the middle of a recording: no failed and no partial result (A1).
5. A setup folder with spaces and accents, and a computer without FFmpeg or internet (C1).

---

### Task A1: A stage that writes down what is said

**Files:** create `src/iksha/speech.py`, `tests/speech_model.py`, `tests/test_speech.py`; modify `src/iksha/jobs.py`.

**Interfaces**
- Consumes: `ask`, `Provider`, `TranscriptRequest`; `Stage`, `StageInput`; `tool_output`, `media_input`, `VIDEO_DETAILS`.
- Produces: `PIECE = 300.0`, `OVERLAP = 5.0`; `sound(path: str, start: float, length: float) -> bytes`; `stage(provider: Provider) -> Stage` with the name `"speech"`, version `"1"`, kinds video and audio, `needs=("metadata",)`, `slow=True`; `stages(provider) -> list[Stage]`; job kind `"hear"` in `jobs.KINDS`.
- Stored result: `{"segments": [{"start", "end", "text"}], "duration": float}`, with times from the start of the recording. A recording without sound stores an empty list and never asks the model.

**Decided**
- Pieces start every 300 seconds and are read with 5 seconds more on both sides, limited to the recording. A segment is kept by the piece that contains its middle (start included, end excluded).
- `sound` runs FFmpeg with `-ss START -t LENGTH`, `media_input(path)`, `-map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le -f s16le`, and adds the WAV header with the module `wave`. A header that FFmpeg writes to a pipe has a wrong length. `run_tool` allows only 4 MB, but 310 seconds are 9.92 MB. So read from `tool_output` with a limit of 10 MB in `speech.py`, and leave `media.py` as it is.
- If a piece fails: open the file again, so that a lost drive raises `OSError`, then try once more, as `moments.stage` does. If it fails again, the recording fails. A transcript with a silent hole must never be stored.
- `tests/speech_model.py` is a stand-in without a model. It answers one segment for each stretch of loud sound, with the text `tone`.

- [ ] Write the failing tests:
  - `test_speech_is_stored_with_times_of_the_recording`: a generated video with a tone from 2 to 4 s gives one segment, with start and end within 0.2 s.
  - `test_a_word_at_the_border_of_two_pieces_is_found_once`: set `PIECE` to 4 and `OVERLAP` to 1, with a tone from 3.5 to 4.5 s. Exactly one segment is stored.
  - `test_no_sound_asks_no_model`: a video without sound stores `[]`, and a counting provider was called 0 times.
  - `test_a_drive_that_drops_out_leaves_no_transcript`: use the pattern of `test_a_drive_that_drops_out_leaves_no_failed_or_incomplete_video`. There is no row, and the next run stores a complete result.
  - `test_copies_share_one_transcript`: two copies lead to one series of calls.
- [ ] Run `uv run pytest tests/test_speech.py`. Expected: they fail because `iksha.speech` does not exist.
- [ ] Implement `speech.py` and the job. Run the tests again. Expected: they pass.
- [ ] Commit: `V04.1: store what is said in a recording`.

### Task A2: Search in what was said

**Files:** modify `src/iksha/speech.py`, `src/iksha/find.py`; test `tests/test_speech.py`, `tests/test_find.py`.

**Interfaces**
- Produces: `speech.search(db, provider: Provider, text: str, only: set[int] | None = None, limit: int = 40) -> dict` with `{"moments": [{"content_id", "start", "end", "best", "text"}], "partial": bool}`. `best` is the start of the first segment that matches.

**Decided**
- It uses `find.words` and the same matching as the word search: the beginning of a word is enough.
- All words must occur in one segment, or in two neighbours that are at most 10 seconds apart. If nothing has all words, the results with most of them are shown and `partial` is true.
- Order: more matching words first, then the newest recording, then time.
- Only results of the selected model and settings, and only recordings that are present.
- `find.plain` keeps the vowel signs of scripts such as Hindi (Unicode categories Mc and Mn) but still removes the accents of Latin letters, so that `Café` stays findable as `cafe`.

- [ ] Write the failing tests:
  - `test_words_in_scripts_with_vowel_signs_stay_whole`: `find.words("बारिश में")` has 2 entries, and `find.plain("Café") == "cafe"`.
  - `test_speech_is_found_across_two_segments`: "turn left" and "at the bridge", 3 s apart, are found by `left bridge` as one moment. 60 s apart they are not one moment, and `partial` is true.
  - `test_speech_search_respects_filters_and_missing_files`.
- [ ] Run them (they fail), implement, run them again (they pass), and run `uv run pytest tests/test_find.py`, because `plain` is shared.
- [ ] Commit: `V04.2: find moments by what is said`.

### Task A3: The Find page

**Files:** modify `src/iksha/web/__init__.py`, `app.js`; test `tests/test_speech.py`.

**Interfaces**
- Produces: `GET /api/find/speech` with `{"ready", "reason", "model", "destination", "heard", "partial", "moments": [..., "file"]}`; `GET /api/hear/places`; `ReviewServer.model(capability: str) -> Provider`, which replaces `picture_model()` and keeps one loaded provider per capability.

**Decided**
- A section "Said in the video" after "Seen in the picture". It shows the quoted text and the time, opens the recording there, and has "Save as clip" without a label.
- Without a model it says: "Not possible yet: REASON. The search by names, places and labels works without it."
- Button "Let Iksha hear videos". Card: title "Let Iksha hear videos", text "The selected model writes down what people say.", note "Files are only read. Words can be wrong, above all with wind or music.", start button "Start". Job title: "Writing down what people say".
- A slow or failing speech search must not hold up the other two sections.

- [ ] Write the failing tests:
  - `test_page_finds_speech_with_a_model_and_explains_without_one`: without a provider `ready` is false and the reason is given. After the job `heard` is right and the moment has its file.
  - `test_what_is_said_is_only_text`: a transcript with `<img src=x onerror=alert(1)>` arrives unchanged in JSON, and `app.js` puts it on the page only as a text child of `el`.
- [ ] Implement, run `uv run pytest tests/test_speech.py tests/test_find.py tests/test_review.py`, then check the page in a real browser: narrow and wide, no script errors, keyboard use, and that hostile transcript shown as plain text.
- [ ] Commit: `V04.3: show what is said on the Find page`.

### Task B1: The speech program

**Files:** create `tools/speech_model/pyproject.toml`, `uv.lock`, `speech_model.py`, `check.py`, `test_speech_model.py`. Use `tools/picture_model` as the example.

**Interfaces**
- Produces: `Model(folder: Path)` with `answer(request: dict) -> dict`, following the contract above.

**Decided**
- `faster-whisper`, because it runs Whisper models well on an ordinary processor and has a filter for parts without speech. First version: processor only, `compute_type="int8"`. The graphics card is a later step on the owner's computer.
- `vad_filter=True`, `condition_on_previous_text=False` (less repeating of invented text), `beam_size=5`, and the language is detected for every piece. Leave out segments with `no_speech_prob > 0.6` and `avg_logprob < -1.0` together.
- The model is opened from the given folder with `local_files_only=True`. Limit the times to the length of the sound, because the contract refuses others.
- `check.py WEIGHTS_FOLDER SOUND_FILE EXPECTED_WORDS...` is for the owner's computer. It checks a sound with known words, silence and noise, and prints seconds of work per minute of sound.
- `test_speech_model.py` replaces `WhisperModel` with a stand-in. It runs in the environment of this program, not in Iksha's test suite.

- [ ] Write the failing tests:
  - `test_answer_has_the_agreed_form`.
  - `test_silence_and_noise_give_an_empty_list`: a stand-in segment with `no_speech_prob=0.9` and `avg_logprob=-1.5` is left out.
  - `test_times_stay_inside_the_sound`: an end at 5.4 s for a sound of 5.0 s becomes 5.0.
  - `test_nothing_is_downloaded`: a missing folder ends in an error, and the library is never called with a model name instead of a folder.
- [ ] Implement. Run `uv run --project tools/speech_model --group test pytest tools/speech_model`. Expected: 4 passed.
- [ ] Find the facts for the owner's download decision without downloading: source, revision, licence and exact size of `Systran/faster-whisper-small` and of one larger model. Give them to the coordinator.
- [ ] Commit: `V04.4: a local program for speech`.

### Task C1: A folder that starts Iksha without installing anything

**Files:** create `tools/windows/build.py`, `tools/windows/Setup.cmd`; modify `src/iksha/cli.py`, `src/iksha/desktop.py`, `.github/workflows/tests.yml`; test `tests/test_desktop.py`.

**Interfaces**
- Produces: `python tools/windows/build.py OUT_FOLDER` makes `iksha-windows/` and a zip of it. `iksha shortcut --new` makes the icon even if there is no catalogue yet, and creates an empty one in the state folder.

**Decided**
- Content: a Python 3.12 of its own from `uv python install` (it has tkinter, which "Browse…" needs), Iksha installed into it from a wheel, `Setup.cmd`, `LICENSE`, and the licence of Python.
- `Setup.cmd` runs `iksha shortcut --new` with that Python and says in plain words what it did. It needs no administrator rights, changes no system setting and downloads nothing. The state folder is `default_state_dir()`. An existing catalogue is never replaced.
- FFmpeg is not included, because its licence needs a decision of the owner. `Setup.cmd` says if it is missing, and what then does not work.
- No signing, so Windows may warn about an unknown publisher. Tell the owner.
- The workflow builds the folder on `windows-latest`, moves it to a path with a space and an accent, and tests it there. It uploads nothing.

- [ ] Write the failing tests in `tests/test_desktop.py`:
  - `test_a_new_icon_needs_no_catalogue`: `shortcut --new` creates one and the icon points to it.
  - `test_a_new_icon_keeps_an_existing_catalogue`: the number of rows stays the same.
  - `test_without_new_a_missing_catalogue_is_still_an_error`.
- [ ] Implement `--new`. Run `uv run pytest tests/test_desktop.py`. Expected: they pass.
- [ ] Write `build.py`, `Setup.cmd` and a workflow job `windows-setup`: build, move, run `Setup.cmd` with a desktop folder of its own and without FFmpeg in `PATH`, start the icon's command, and run `iksha demo` from the moved folder. Expected: the job is green on GitHub.
- [ ] Commit: `O03.1: a Windows folder with its own Python`.

### Task D: Join and hand over (coordinator)

- [ ] Merge A, B and C into the working branch. Run all tests on Python 3.12 and 3.13 and `tools/check_ledger.py`. The GitHub jobs must be green for the pushed commit.
- [ ] Update the evidence of V04.1 to V04.4 and O03.1. V04 and O03 stay open, because they need the owner.
- [ ] Add to `docs/implementation-decisions.md`: why speech is shown apart, pieces of five minutes, faster-whisper against whisper.cpp and against the ONNX runtime, and a folder with its own Python against an installer.
- [ ] Update `HANDOFF.md` and the checkpoint. Push, compare the remote SHA, and update draft pull request 1.
- [ ] Report to the owner in plain words: what works, what is not proven, one important piece of code, one design question, and one decision: which speech model may be downloaded.

## Only on the owner's computer, afterwards

1. Ask once for the download, with the facts from B1. Then run `check.py`.
2. Measure one small folder over the network: seconds per hour of video, and how much is read. FFmpeg should skip the pictures of MP4 files, but that is not proven here. If it reads whole files, the library would take many hours.
3. Let the owner judge ten searches for spoken words before any large run.
4. Try the Windows folder on the owner's computer, with a new state folder.
