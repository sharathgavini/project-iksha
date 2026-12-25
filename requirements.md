# Project Iksha · Product and engineering requirements

Working specification for implementation and owner review • 25 December 2026

Iksha helps photographers and filmmakers find useful moments in long recordings, organise scattered imports and review storage waste. It is an open-source, local-first application. A creator can scan one folder today and a different folder next month. The second scan benefits from everything already learned about verified content.

## Delivery priorities

1. **First runnable checkpoint** — generate a known media tree, scan a selected folder read-only, persist its inventory and display a repeatable summary after reopening the catalogue. No GPU, model server, account or NAS required.
2. **First usable release** — resume interrupted scans, reconcile folders safely, recognise identical copies globally, reuse completed work and review duplicate evidence through a local interface. Include a CLI for automation. A partial scan must never masquerade as complete.
3. **Creator pilot** — find, play, adjust and label useful intervals inside one long recording. Use an actual local model for at least one capability before calling the pilot AI-enabled. Keep manual browsing available without models.
4. **Later work** — investigate partial matches, physical organisation and optional exports. User-approved storage changes require a separate design. No operation in the current release may mutate source media.

The release sequence is a proposal for scoping. Treat undecided architecture as reversible experiments. The smaller January target is a tested catalogue with duplicate review. The creator pilot can proceed as capacity permits.

## User workflows and acceptance rules

### 1. Choose scope and preserve scan history

- Register local folders, external drives, mapped drives and Windows UNC shares. Allow one or several roots, an optional comparison folder, recursion, exclusions and explicit full verification. Display exactly which roots will be read. Source and target are read-only comparison scopes.
- Refresh each selected tree on every run, even if the same target was used yesterday. Discover new files in the target too. Merge identical or nested scopes for traversal while retaining each selection's report. Never emit self-matches or reversed pairs.
- A single selected directory still queries all previously indexed eligible content. Do not enumerate unrelated roots. If a match needs fresh proof outside the allowed scope, show its historical status and offer explicit verification. A disconnected path is never evidence of a currently accessible second copy.
- Persist a navigable folder map with last attempt, last complete scan, exclusions, counts, logical bytes, per-stage progress, errors and last successful observation. Distinguish unscanned, pending, running, paused, partial, complete and offline. Show both current inventory and changes since the previous comparable scan.
- Handle Unicode, long names, case rules per filesystem, Windows drive changes, symlinks, junctions, loops, hard links, hidden files and permission errors. Default to skipping links and reparse points with recorded reasons. Never follow a path outside a registered root. Exclude application state, caches and snapshots from recursive discovery by default.
- Inventory photos, videos, audio, RAW files, sidecars and unknown files. Keep unsupported files visible. Separate classification by extension from verified format and successful decoding.

### 2. Separate locations, bytes and analysis

A location records a path under a storage root, its observations and availability. A content record represents a version of file bytes. A recording can group several related files. A derived result belongs to a specific operation and its inputs. Several paths may share results while retaining different folder, import and backup histories.

- Names, sizes, timestamps and sample fingerprints narrow candidates. They cannot alone establish equality. Use a versioned full-content digest and byte comparison for confirmed exact duplicates. Guard against files changing during reads. Retry unstable reads within bounds, then report uncertainty. Offer deep verification for changes invisible to metadata checks.
- Establish a reusable fingerprint for previously unique media before expensive analysis. Use global candidate lookup before scheduling that analysis. Distinguish rescan, move, hard-link alias, independent copy, changed file and unresolved history. A match to unavailable content stays provisional until verified. Do not charge it to potential savings.
- Reuse valid stages across folders, sessions and renames. Deduplicate concurrent work with durable uniqueness and atomic claims. Key each result by input identity, dependent inputs, operation version and relevant model or settings. Sidecar-dependent and path-dependent outputs must retain that context. Recompute downstream results only where inputs changed. Preserve independent transcripts when replacing a visual tagger.
- Exact duplicates, visual similarity, burst groups, alternate encodes and partial matches have separate labels and evidence. Only confirmed independent exact copies qualify for the initial excess-byte calculation. Show uncertainty and verification date. Exclude protected backups, aliases and incomplete recording groups. Count each extra copy once. Logical excess is an estimate. Snapshots and shared blocks can change physical recovery.

### 3. Run unattended and recover safely

- Use durable scan IDs, bounded work queues and resumable directory or file checkpoints. Commit results and job completion atomically. Recover abandoned jobs on restart. Retried work must converge to the same catalogue as one uninterrupted run. Avoid claiming exactly-once execution after a crash.
- Support pause, resume, cancel and retry. Retain completed results. Show throughput, bytes read, remaining work where knowable, cache reuse and actionable failures. Back off on disconnected storage and avoid infinite retries.
- Mark a path missing only after a successful enumeration of its exact scope. Excluded, interrupted or inaccessible subtrees retain last-known state. Never erase historical results on disconnect.
- Keep database, models, previews and temporary data on configurable local storage outside source roots. Cap cache size, concurrency and bandwidth. Check free space and pause cleanly when low. Evict regenerable previews before persistent decisions. Support long runs over 1 GbE with other NAS services active. Measure before choosing defaults.

### 4. Browse, organise and review

Provide a local dashboard, scan setup, folder explorer, job details, duplicate groups, review queue and clip results as features land. Show loading, empty, partial, offline and error states. Make filters and selection keyboard accessible. Provide machine-readable CLI summaries with stable fields and distinguish success, partial completion and failure.

- Show camera, capture date and provenance, lens, duration, resolution, codec, orientation, HDR and available location metadata. Preserve timezone uncertainty. Keep private metadata local by default. Generate bounded previews and label unsupported codecs or inaccurate colour previews.
- Offer a virtual Year / Event / Camera hierarchy, alternative browsing by folder and tags, and an Unclassified view. A file may appear in many collections without copying source bytes. Preview naming collisions and editor-link impact before considering physical reorganisation.
- Protect RAW/JPEG pairs, Live Photos, camera XML, proxy files and Insta360 multipart recordings. Preserve relationships. Unknown group completeness blocks cleanup recommendations. Flag corrupt or incomplete files for recovery review.
- Each duplicate group shows all known locations, comparison method, verification status, protected copies, suggested keeper with reason and estimated excess. Offer keep, protect, dismiss and revisit decisions stored in the catalogue. No delete, move, overwrite or quarantine actions.

### 5. Find moments within footage

- Use source-relative start-inclusive, end-exclusive intervals, respecting presentation timestamps and variable frame rate. Allow overlapping labels and editable boundaries. Seek directly to a matching moment and play a range with optional handles. Store virtual clips as references to a source version. A replaced source requires review before relinking.
- Separate measured observations, inferred labels, recommendations and owner decisions. Track analysed coverage and uncertain intervals. Combine scene boundaries, visual sampling, motion, sharpness, exposure and audio where supported. Compare sampling strategies on short events. Preserve speech and meaningful sound even when the image is unremarkable.
- Distinguish blur, vibration, obstruction, darkness and long static stretches from confirmed lack of value. Rank recordings for review with reasons and timestamps. Preserve mixed or incomplete recordings. A suggested interval reclaims zero bytes. Never infer permission to delete from a score.
- Support custom multi-label categories. Cycling examples include group, solo, face visible, rear view, POV, rain, wet road, sunrise, sprint and mechanical close-up. A wet road does not prove current rain. One visible cyclist does not prove a solo ride. Allow unknown and owner corrections.
- Combine folder, time, camera, tag, transcript, semantic and prior-use filters. A search for “group ride from behind in rain” should return playable ranges, evidence and source links. Save favourites, reusable collections and project usage by interval. Manual edits survive model changes. Keep partial matches distinct from user-confirmed reuse.

### 6. Bring your own inference

D06 is accepted. Users may mix providers independently for vision, transcription, embeddings and reasoning. Local-only is the default. Inventory, duplicate verification and manual review remain usable without inference.

- The strict local profile uses installed weights in-process or through local child processes and pipes. No inference endpoints, telemetry, runtime downloads, external assets or silent fallback. Permit only selected storage access and local application UI communication. Missing weights produce a visible unavailable state.
- Other profiles may explicitly select local servers, self-hosted endpoints, cloud services or custom adapters. Show what data would leave the machine, destination and affected capability. Enforce library policy before transmission. Send only authorised fields. Protect credentials outside source control and logs. Fail closed when configuration is invalid. Use mock endpoints during development.
- Define typed inputs, outputs, capability checks, cancellation, timeouts, resource limits and structured failures. Validate model output as untrusted data. Inference cannot issue commands or file operations. Unsupported models require compatible adapters. Keep model loading explicit.
- Record provider, model revision, weight identity when available, preprocessing, parameters, prompt version and evidence. Separate embedding indexes by compatible space. Allow side-by-side evaluation without erasing previous results. A fake provider proves wiring only.

### 7. Validation and future scope

Use generated fixtures in cloud work. Reserve real Windows, SMB, GPU and private-media tests for the owner's environment. Benchmark cold and warm runs, bytes per scan, peak RAM and VRAM, cache growth, retries, inference calls and seconds per media hour. Report machine, sample and limitations. No fabricated performance or accuracy claims.

For the pilot, label important moments before testing. Hold out entire recordings. Include fleeting action, silence, speech over blocked video, ordinary static scenes and misleading weather. Report precision and recall by label, missed highlights, false discard recommendations, timestamp error and time to find a shot. Agree on acceptance thresholds with the owner before evaluation.

Later candidates include verified SD-card ingestion, safe export with handles, cross-camera alignment, optional FIT correlation, editing integrations and content suggestions. Keep these outside the initial build. Research RES-09 separately. Publishing, licensing and destructive operations remain owner decisions.

## Backlog imported from the planning board

The 45 IDs below are stable. Status is the planning snapshot, not evidence of repository implementation. P01 refers to the original planning board. D01–D05 and D07 remain open for owner review. Keep design, documentation and hardware validation tickets open until their own evidence exists. Work on reversible prototypes in parallel with pending decisions where useful.

| ID | State | Work | Depends on | Evidence to close |
|---|---|---|---|---|
| P01 | Done | Draft roadmap, design and board | — | This document contains all three |
| P02 | Active | Choose the first user outcome | P01 | Record the chosen demo, exclusions and reason in D01 |
| P03 | Planned | Decide where scanning runs | P02 | D02 compares deployment, read volume and restart behaviour |
| P04 | Planned | Define file identity and consistency | P02 | D03 covers rename, copy, replacement and incomplete reads |
| P05 | Planned | Select runtime and persistence | P03, P04 | D04 compares two stacks and sketches one transaction |
| I01 | Planned | Build a synthetic camera dump | P05 | Manifest lists expected counts, sizes, duplicates and sidecars |
| I02 | Planned | Enumerate allowed folders read-only | I01 | Counts match fixture, unreadable folders reported, links cannot escape scope |
| I03 | Planned | Persist and resume scan jobs | I02 | Kill the worker mid-scan, resume and compare with a clean run |
| I04 | Planned | Reconcile changes on rescan | I03 | Rename, replace and disconnect tests pass without false removals |
| I05 | Planned | Benchmark a small read-only SMB sample | I04 | Record files/s, bytes read, failures and repeat-scan cost |
| I06 | Planned | Maintain a persistent scan map | I04 | After restart show directory coverage, last successful scan, file status and outstanding analysis. Partial scans leave unrelated folders unchanged |
| I07 | Planned | Select source and comparison target independently | I06 | Refresh both trees on every run. Add a file only to the previously selected target and verify it appears. Show all current results plus changes |
| I08 | Planned | Handle identical and overlapping roots | I07 | Scan shared paths once. Report distinct duplicate paths within the same folder, exclude self-matches and repeated pairs. Flag inaccessible targets as incomplete |
| I09 | Planned | Match new files against the whole catalogue before scheduling analysis | I06, C01 | Scan A, restart, then scan B alone. A verified copy in B links to A’s content and shows as a duplicate with zero repeat inference. Same metadata with different bytes stays separate. Missing or offline originals remain unconfirmed |
| I10 | Planned | Reuse valid results per content and stage | I09 | Concurrent copies share one job per stage and input version. Run only missing or invalidated stages. Keep path metadata separate and distinguish rescans, moves and aliases from extra copies |
| H01 | Planned | Compare virtual and physical organisation | I04 | Browse one event across cameras. Preview path collisions, missing dates and broken editor links without moving files |
| H02 | Planned | Specify optional physical organisation | H01 | Owner chooses whether to support moves. If so, test a reversible plan on synthetic media with companion files and interrupted moves |
| R01 | Planned | Define discard and keep examples | P02 | Owner labels valuable audio, static shots, accidental recordings and uncertain cases |
| R02 | Planned | Generate editable virtual clips | I04, R01 | Seek to suggested boundaries and persist corrections across rescans |
| R03 | Planned | Rank recordings for human review | R02 | Protect mixed recordings, incomplete analysis and uncertain audio. Show duration and reasons separately from whole-file bytes |
| R04 | Planned | Demo the pilot | H01, R03, V03, T01 | Reproduce the pilot offline and report errors on a held-out ride |
| T01 | Planned | Verify the offline boundary | I03 | Run inventory, inference and preview with internet blocked and model servers absent. Audit connections, allow only configured SMB access and test missing weights |
| C01 | Planned | Group by size and verify candidates | I04 | Equal-size different files stay separate, changes mid-read cause retry |
| C02 | Planned | Protect camera groups and backups | C01 | RAW pairs, sidecars, linked files and multi-part recordings excluded from standalone cleanup |
| C03 | Planned | Rank groups by potential savings | C02 | Three independent identical 1 GB imports count as 2 GB excess. Backups excluded |
| C04 | Planned | Demo duplicate review | C03, I05 | Show match evidence, exclusions and errors offline. Verify source tree unchanged |
| RES-09 | Planned | Trace exported clips to their source recording and time range | — | Compare audio and visual fingerprinting with Video Duplicate Finder on known excerpts, including a 15-second clip from a two-hour recording. Test re-encoded, cropped, muted and unrelated clips. Report source accuracy, timestamp error, false matches and runtime. Keep partial matches separate from exact duplicates and deletion suggestions. |
| V01 | Planned | Define clip intervals and category rules | R02 | One ride has multiple overlapping labels, including uncertain cases |
| V02 | Planned | Build a private evaluation set | V01 | Annotate timestamps and reserve entire unseen rides for testing |
| V03 | Planned | Compare two local analysis strategies | V02, A02 | Report precision, recall, missed short events, GPU memory and time per media hour |
| V04 | Planned | Search and preview clips | V03 | Search for group ride + rear view + rain and play from the matching timestamp |
| V05 | Planned | Save corrections and reuse history | V04 | Corrections survive reindexing and used segments can be filtered out |
| A01 | Planned | Define task contracts with worked examples | P05 | Show how tagging, transcription and embeddings differ. Reject an incompatible model before a long scan |
| A02 | Planned | Implement offline model selection | A01 | Swap two compatible visual models by configuration and run the same clip through both without editing the workflow. Test missing weights and invalid output |
| A03 | Planned | Keep results reproducible | A02 | Switching taggers preserves corrections and transcripts. Conflicting embedding spaces never mix |
| A04 | Planned | Write and test an adapter guide | A03 | A contributor adds a local adapter using the documented contract and passes offline fixture tests |
| A05 | Planned | Support an explicitly selected inference endpoint | A01 | Run a fixture through a mock endpoint. Verify only authorised input goes to the selected provider. Never switch providers silently |
| A06 | Planned | Check local mode isolation | A05, T01 | With a remote provider configured, force a local model failure. Verify zero endpoint calls and a visible failure |
| O01 | Planned | Choose name, licence and contribution rules | P02 | Owner approves licence and project identity. Document dependency review |
| O02 | Planned | Prepare a public development diary | P02 | Draft first post with synthetic screen captures and one design trade-off |
| O03 | Planned | Prepare reproducible Windows release | O01, I05 | Clean install completes an offline fixture scan. Review sample data, logs and repository history for private details |
| O04 | Planned | Review optional AI distribution | O03, V04, T01 | Document model licences, installation, offline test and limits on lower-end hardware |
| L01 | Planned | Write the first decision record | P02 | Explain two alternatives, downside, measurement and a condition for reversing the decision |
| L02 | Planned | Write a contributor walkthrough | R04 | A second person reproduces a synthetic example from setup through error recovery using only the guide |
| L03 | Planned | Independently build a second AI workflow | R04 | Design and implement a new category such as bicycle maintenance, evaluate unseen footage, document errors and defend the trade-offs before AI review |
