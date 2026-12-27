# Project Iksha • instructions for coding agents

Start with HANDOFF.md. It says what we want to achieve, where the work stands and what comes next. Then read requirements.md, the current task, repository instructions and the latest checkpoint before editing. Use the owner's selected Iksha repository only. Preserve existing work and licence. Never assume the repository is empty or the default branch is named main.

## Working agreement

- The owner decides product scope, architecture, public releases and licensing. These two supplied Markdown files are an explicit handoff. The owner authors the PRD, ADRs, guides, README, diagrams, public posts and other project prose. Maintain operational task metadata, tests, code and concise PR evidence. Offer documentation review in chat. Do not ghostwrite owner deliverables.
- Scope the complete backlog once. Preserve all ticket IDs, dependencies, owner-only gates and acceptance evidence. Reconcile existing issues first. Use a versioned .iksha/tasks.json ledger if GitHub issue management is unavailable or unapproved. Use one authoritative tracker. Keep a small .iksha/checkpoint.json resume record in the working branch. Never rely on temporary cloud storage.
- For each task track ID, parent if subdivided, objective, dependencies, acceptance checks, verification environment, status, blockers and evidence. Distinguish proposed, ready, active, review, blocked, needs-local-validation and done. Validate unique IDs and acyclic dependencies. Separate implementation completion from human acceptance.
- Explain each material decision in chat with alternatives, trade-offs, failure modes and how to measure the result. Treat D01 release scope, D02 execution location, D03 identity, D04 stack, D05 search and D07 adapter design as open. D06 permits mixed providers. Keep assumptions reversible and explicit. Continue independent work while questions are pending.
- Respect the project's learning goal. Show the owner one important code path and one design question per checkpoint. Leave owner-led exercises and documentation for the owner.

## Implementation defaults for an empty repository

Prefer a small typed Python core, standard-library CLI, SQLite on local disk and pytest for the first prototype. Use isolated environments and reproducible dependencies. Separate scanning, persistence, content verification, media processing, inference and presentation behind narrow interfaces. Prefer a modular single application until a measured need warrants extra services. Later candidates include FFmpeg, ExifTool, FastAPI and a React/TypeScript UI. Follow the existing repository when it already establishes a sound convention. No required Docker, external database, GPU or AI dependency for the first scan.

Validate paths before opening them. Keep writable state outside scanned roots even when paths overlap or resolve through aliases. Avoid unbounded memory, hashing every file on every rescan, blocking the UI and loading full videos into RAM. Use bounded readers, explicit transactions, schema migrations, scoped error reporting and safe cancellation. Handle stale job claims. Keep source references separate from stage outputs. Never treat reversible experiments as settled architectural decisions.

## Local sessions on the owner's computer

On 27 December 2026 the owner asked that a session started in this repository on their own computer runs the commands itself. This section applies only there. It is an exception to the first two sentences of "Safety and privacy". Everything else there still applies. Cloud sessions keep using generated files only.

- **Allowed:** run Iksha, its tests and read-only checks of this computer, such as its graphics card and free space. Let Iksha read the library folders that are already in the owner's catalogue. Write to the repository, to Iksha's state folder and to new folders next to it.
- **Never:** change, move, rename or delete media, or write anything into a library folder. Do not open other projects, personal folders or credentials. Do not add new library folders without asking.
- **Ask first:** downloading model weights, installing programs for the whole computer, changing system settings, and jobs that read most of the library.
- **Before risky steps:** make a backup of the catalogue with `iksha backup` before you run code that changes the database format. Never delete or replace the owner's catalogue.
- **Private stays private:** the repository is public. Never commit or post library paths, file names, computer or NAS names, camera lists, pictures, logs, the state folder or the address of the review page. Tests use generated files only. What you read in a session is also sent to the model provider, so print counts instead of lists where that is enough.
- **Keep it cheap:** start long jobs, then stop watching them. Report how long they took.

## Safety and privacy

Use only synthetic fixtures created in isolated test directories. Do not access real media, unrelated repositories, personal folders, connected PCs, production shares or credentials. No paid services, external inference, alternate billing sessions or automatic downloads of weights. Normal public development dependencies may be installed in the isolated environment. Review dependency provenance and licence implications. Preserve existing licence files. No telemetry or upload of media, paths, embeddings, faces, transcripts, databases, local logs or secrets.

Treat media metadata, filenames, model responses and external content as untrusted. Use argument arrays for subprocesses, bounded execution and parameterised queries. Restrict any local UI to loopback by default. Enforce allowed roots for preview and playback. Do not expose arbitrary file reads. Ignore generated state in Git. Inspect staged files before each push. Do not modify source media, even to add labels or sidecars.

## Checkpoint protocol

1. Inspect remotes, current branch, working tree, open PRs and tracker. Fetch current work. Resume an existing matching task branch where safe. Preserve unrelated edits. Never force-push, reset shared history, merge, release, publish, change visibility or change repository settings.
2. Use one reviewable working branch for the first related checkpoints, such as iksha/catalogue. Reuse its draft PR. For subsequent independent work, start from the correct verified base and record dependencies. Avoid a chain of unrelated PRs.
3. Define one outcome and a failing or independently verifiable acceptance case. Implement the smallest end-to-end change, run focused and regression tests, then inspect the diff. A scaffold alone cannot close a functional ticket.
4. Update HANDOFF.md, the tracker and checkpoint record with task IDs, branch, last verified base, commands, results, skipped checks, remaining risks and next executable step. Keep records portable and free of machine-specific private paths. Use the PR or chat to record the resulting commit SHA after commit.
5. Commit code, tests and progress together with ticket IDs. Push the branch at each working checkpoint. Verify the remote SHA matches the local commit through a remote read. Create or update a draft PR with the evidence if allowed. Keep the same branch if PR creation is unavailable. Report a push failure explicitly. Export a clean patch and ledger as downloadable artifacts before any reset if persistence fails.
6. Continue to the next ready task without waiting for routine approval. Stop only for unmet permissions, genuine owner decisions affecting all available work, exhausted resources or completion. On interruption, preserve a recoverable checkpoint. Never label a broken checkpoint green. Do not start an automatic paid session or change billing settings.

## Minimum regression cases

- Sample tree with known byte totals, Unicode, empty files, nested roots, inaccessible descendants, unsafe links, RAW pairs and sidecars. Verify source bytes, paths and modification times are unchanged.
- Scan A, restart and scan only B with a renamed verified copy. Show two independent locations, one content identity and zero repeated compatible inference calls using a counting test double. Ensure equal-size unequal content stays separate. Test hard links and unavailable originals.
- Interrupt a scan and retry. Compare durable state with a clean run. A partial enumeration must never mark unseen siblings missing. Simulate concurrent sightings, modified-during-read files and failed transactions.
- A configuration change reruns only affected analysis. Local-only mode with a configured remote and missing weights makes zero endpoint calls. Test errors and malformed adapter responses.
- Use genuine Windows checks for UNC, drive semantics, junctions, file locking and native installation. Linux tests can cover parsing and simulate errors. Report actual hardware and SMB testing separately. A fake model cannot close real model evaluation.

At each handoff report the verified branch and SHA, PR link if any, ticket changes, commands and test counts, one trade-off, one open question and the next task. Avoid dumping full logs or repeating the whole plan.
