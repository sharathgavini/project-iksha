# Implementation decisions and trade-offs

Written by Claude Code at the owner's request. It records what the prototype does and why.

**This file approves nothing.** D01 and D06 are decided. D02–D05 and D07 are still open. The choices below are what the code does today, so that the owner has something concrete to accept, change or reject. Test evidence and pending checks are in `.iksha/tasks.json`.

## Decisions for the owner

| Decision | What the prototype does | Main question |
| --- | --- | --- |
| D01 Release scope | Finding moments by words and pictures, clips, and duplicate review as it is now | Decided on 27 December 2026 |
| D02 Where scanning runs | On the computer that runs Iksha, reading the share over the network | Is that fast enough on the real NAS, or should scanning run on the NAS? |
| D03 File identity | SHA-256 to find copies, a byte comparison to confirm them | Should a protected backup count as the copy you keep? |
| D04 Stack | Python standard library, SQLite, plain HTML and JavaScript | Does the interface need more than this? |
| D05 Search | Words over names, places, dates and labels, and pictures through a chosen model | Is one picture every four seconds enough? |
| D07 Adapters | Local program that stays open, one line of JSON per request, or explicit HTTP address | Is this contract right for the first real model? |

## Storage and scanning

### Never write to the source
Iksha refuses to keep its own files inside a scanned folder, including through links and Windows junctions. Labels, event names and clips live only in Iksha's database.
- **Alternative:** sidecar files next to the media, which other programs could read.
- **Cost:** losing the database loses your labels. `iksha backup NEW_FOLDER` copies the catalogue, but nothing runs it for you, and other programs cannot read the labels.

### SQLite on local disk
There is no server to install, and transactions survive a crash.
- **Alternative:** PostgreSQL, which handles many simultaneous writers.
- **Cost:** one scan at a time, and the database must not sit on a network share, where SQLite locking is unreliable. After a power cut the last few transactions may be missing, but the database stays consistent.
- **Revisit if:** several computers need to write to one catalogue.

### A scan is a saved queue of folders
Each finished folder is stored, so a stopped scan continues where it left off. Every write checks that this process still owns the scan.
- **Alternative:** one large transaction. It is simpler, but a scan interrupted after six hours starts again.
- **Cost:** more code. On Windows a crashed scan can be resumed only after two minutes, because Iksha does not check there whether the old process is gone.

### Missing means proven missing
A file is marked missing only after its whole folder was listed, a second check found nothing, and the folder and source were still the same ones. An empty source that used to hold files is treated as a disconnected drive.
- **Alternative:** mark everything not seen as missing. A dropped network connection would then look like a mass deletion.
- **Cost:** real deletions sometimes need another scan, or `--accept-empty`.

### Changes are found from size and dates
A rescan compares size, modification time and change time. It does not read the contents.
- **Alternative:** read everything each time. That is certain, but reading 10 TB at 100 MB/s takes about 28 hours.
- **Cost:** storage that keeps no change time, such as a FAT card, can hide an edit that keeps size and date. `iksha fingerprint --full` finds those.
- **Windows:** Python does not give the change time there, so Iksha asks Windows for it. That opens each file briefly. Measure the effect on a real share in I05.

A rescan still lists every folder, so it takes about as long as the first scan. It saves reading contents, not listing them.

## Duplicates

### Small samples come before full reading
Files of the same size are compared by three parts of 64 KB first. Different samples prove different files, so most are never read in full. This matters because cameras write many files of exactly the same size.
- **Alternative:** read every file of equal size, which was the first version. On a real library it ran for over an hour without an end in sight.
- **Limit:** equal samples prove nothing. Those files are still read in full and then compared.

### Matching fingerprints are not enough
Files with the same SHA-256 are shown as candidates. Only a byte comparison makes them confirmed, and any later change to a file cancels that.
- **Alternative:** trust SHA-256. An accidental match is practically impossible, so the comparison mostly guards against bugs and changes during reading.
- **Cost:** likely duplicates are read twice. If that is too slow on the NAS, this is the first rule to reconsider.

### Excess is counted cautiously
A copy counts as excess only if it is confirmed, reachable, not protected and not part of a group. Groups include RAW with JPEG, Live Photos, sidecars and recordings split into parts. Hard links count as one file.
- **Cost:** the number is often too low. One backup and one ordinary copy show zero excess (see D03).
- **RAW in nearby folders:** a JPEG also counts as part of a group when a RAW file with the same name is in the folder above, below or beside it. Camera names repeat, so this sometimes protects an unrelated file. That mistake is safer than the opposite one. Pairs further apart are not recognised.

### Every copy that is not counted has a reason
The page shows all identical copies next to the potential excess, and lists why the rest is left out. Protected folders are listed with a button to release them.
- **Why:** in an owner test the excess fell from 138 GB to 86 MB between two visits, and the page gave no explanation. Later the same copies counted again, with nothing protected and no new scan. A short time in which the drive did not answer is the likely cause, but it was not observed directly.
- **Whole sets:** RAW, JPEG and sidecars that were all copied together are named as such. They still do not count as excess, because removing one file of a set would break it.
- **Copies out of reach:** the page tells apart copies that are gone, not reachable, changed, or only marked as changed by the drive. A button looks for them again. A failed look-up is remembered for one minute. Before, it was ten.

### Main folders settle many groups at once
The owner marks a folder as main. Iksha then suggests keeping the copy there, in every group. Several main folders have an order, and the first one wins. A table shows which folders share the most copies, and the extra copies can be saved as a list.
- **Why:** nobody goes through thousands of groups one by one.
- **Alternative:** guess the main folder from names or dates. A wrong guess would affect thousands of files, so the owner chooses.
- **Limits:** a choice for a single file is stronger than a main folder. The list leaves out copies with companion files, parts of split recordings, protected folders and dismissed groups, and always leaves at least one confirmed copy.
- **Risk:** the list shows how things were when it was saved. Files may change afterwards.

### Iksha never deletes
It suggests a copy to keep and records your choice. Deleting stays with you and your file manager.

## Library view

### A view, not a reorganisation
Year / Event / Camera is calculated when you open it. No file moves.
- **Alternative:** really move the files. That breaks editing projects and backups, and is hard to undo.
- **Preview of a move:** the page lists name collisions, files without a date and editing projects. It finds project files by their extension. It does not open them to see which media they use.

### A pause of six hours starts a new event
All cameras share one timeline, so a ride filmed on two cameras is one event.
- **Alternatives:** one event per day, which splits New Year's Eve at midnight, or grouping by place, which many cameras do not record.
- **Cost:** a long trip becomes several events, and an unnamed event can change when older files are imported. Six hours is a guess. Check it against your own rides.
- **Names belong to files.** After you name an event, those files keep the name when they move. New files from the same day do not join it by themselves.

### Times are shown as the camera wrote them
Many cameras store no time zone, so Iksha says "time zone unknown" and converts nothing.
- **Cost:** two cameras set to different zones can land in different events, until you correct one of them.

### A wrong camera clock is corrected in the view only
You choose one file, enter its real time, and Iksha applies the difference to that camera, for one event or for every file. The page still shows what the camera wrote, and a correction can be removed.
- **Alternative:** rewrite the date inside the files. Other programs would then see it, but it changes originals.
- **Default:** one event, because a clock that was wrong on one trip is often right on the next. A correction for one event wins over one for the whole camera.
- **Cost:** two cameras of the same model share a correction, because Iksha does not read serial numbers. A file with no usable date cannot be corrected. Some cameras write photos in local time and videos in UTC, and one correction cannot fix both.
- **File dates are not used.** Copying often changes them, so a file with no recorded date goes to "Unclassified".

### The most trustworthy time wins
Iksha looks for a time in this order: EXIF or the record Sony cameras store in videos, a video tag that names its time zone, the time in a DJI, Insta360 or Android file name, and last a video tag without a time zone.
- **Why:** many cameras write UTC into videos without saying so. A clip can then sit hours away from photos of the same moment, while its file name has the local time.
- **Cost:** a renamed DJI or Insta360 file falls back to the uncertain tag.

### Own reader for photo and camera data
A few hundred lines read date, camera and lens from JPEG, HEIC, HIF, Canon CR3, TIFF-based RAW files such as ARW and DNG, and Sony MP4 files.
- **Alternative:** ExifTool. It knows far more formats, but it is one more program to install and to run on untrusted files.
- **Cost:** more code to maintain, written from public descriptions and tested only with generated files. Real files may differ. RAF is not read.
- **Previews:** RAW and HEIC previews use the smaller picture that cameras store inside the file, because FFmpeg cannot be relied on to decode the full one. A file without such a picture gets no preview.
- **Location:** Iksha stores only whether a photo has a location, never the place.
- **Revisit if:** real files show gaps. ExifTool as an optional extra is the likely next step.

## Analysis and models

### Dates come before full reading
`iksha analyze` reads only the start of each file or the parts it needs, so the library view works long before duplicates are known. Such a file gets a temporary identity. When it is read in full, its results, clips and event names move to the real one.
- **Alternative:** read everything first, which was the first version. For several terabytes that takes many hours before the first date appears.
- **Cost:** until `iksha verify` has run, two copies appear as two items, and a file that is renamed loses its event name and clips.
- **Exception:** AI tags still read files in full first, so that a copy is never sent to a model twice.

### Files that were not analysed are not shown
The library leaves them out and says how many are waiting. Otherwise they look like files without a date or camera.
- **Checking support for your cameras:** `iksha coverage` lists each file type with how many files have a date, camera and time zone. It contains no file names, so it can be shared.

### DJI and Insta360 videos are named from their own data
Their MP4 files have no ordinary camera tag. DJI writes the name into a data track, and Insta360 adds it after the end of the video. Iksha reads only that part. The places are known from the ExifTool documentation. No code was copied.
- **Alternative:** guess the camera from file names. A DJI name does not say which DJI camera it was, so two cameras would be mixed.
- **Product names:** DJI writes codes such as OW001 for some models. A short list turns known codes into names. An unknown code is shown as it is.
- **Checked:** in an owner test, about 600 DJI and 12 Insta360 videos showed a camera name. Other models are tested with generated files only.

### Names in UTC get an estimated time zone
Some dashcams name a file by its start and end in milliseconds since 1970, and Pixel phones use UTC in names. The library shows local time, so Iksha takes the time zone of the closest file within three days that has one, or else the most common zone in the library. The source then says "time zone estimated".
- **Alternative:** leave them undated, which was the first version. An owner test had thousands of such files.
- **Limits:** the estimate is wrong for a trip abroad without other files that record a zone. A name with only one such number stays undated, because apps also use it for the time of saving.
- **Known gap:** some phone videos record UTC without saying so, and have no time in their name. They are shown as written and can be hours off.

### One spelling per camera
Makers write their names differently in photos and videos, such as "samsung" and "Samsung". Iksha shows one spelling and keeps the original in the stored results.

### Hints about names contain no words
`iksha coverage` also shows how names of undated files are built, such as `x WhatsApp Image 9999-99-99`. Every digit becomes 9 and every word outside a short fixed list becomes x.
- **Not used as dates yet:** the time in a chat image name is when it was sent, not when it was taken. Whether to use it is an owner decision.

### Files that a Mac leaves behind are not media
A Mac writes `._IMG_1.JPG` next to `IMG_1.JPG` on network shares. Such files stay in the catalogue as "helper", but they are not read, analysed or reported as duplicates.
- **Alternative:** treat them by their extension, which was the first version. An owner test then showed thousands of them as videos without a date.
- **Limit:** only the name is checked, so a real photo whose name starts with `._` is also left out. `iksha summary` shows how many there are.

### Long work can start from the page
The review page has buttons for reading dates and checking duplicates, with progress and a Stop button. Before a duplicate check it shows how much has to be read.
- **Alternative:** a background service, which would continue after Iksha is closed. It is harder to install, to notice and to stop. The job therefore runs inside `iksha review` and ends with it. Finished files are kept.
- **One at a time:** a lock file next to the catalogue stops two windows from reading the same files twice. The system frees it if a program is killed.
- **Stopping:** Stop also works in the middle of a large file, which is then read again from its start.

### Folders can be added on the page
The page has an "Add folder" button with a path field and a window of the system to choose a folder.
- **What changed:** until now no request could name a path. This one route can, because the user has to say where the photos are. It needs the session and the page's own address like every other write.
- **Checks:** the folder must exist, must not overlap the state folder and must not already be part of a selected folder.

### The page remembers what takes long to work out
With 163,000 generated entries the library view takes about six seconds to build. The page keeps it and builds it again only after a change. It also remembers for ten minutes which copies are reachable, because asking a network drive for each one is slow.
- **Alternative:** store the view in the catalogue. Every new rule for dates or names would then need a migration.
- **Cost:** more memory while the page is open. During a long job, new results can show up to a minute late. A copy that disappears may still look reachable for ten minutes. Nothing is deleted based on this.

### A small file starts Iksha with a double-click
`iksha shortcut` puts `Project Iksha.cmd` on the Windows desktop, or `Project Iksha.command` on that of a Mac. It opens a small window and the browser. Closing the window stops Iksha.
- **Alternative:** an installer or a packaged program. That is ticket O03, and needs signing and a clean Windows test.
- **Limit:** the icon points at the folder where Iksha is now. After moving that folder, run `iksha shortcut` again.
- **Browser:** it opens on its own only on Windows. On shared Linux computers other users could read the private address in the process list.

### Long work shows progress and can stop
`verify`, `fingerprint` and `analyze` print an estimate every ten seconds. `--minutes` stops them between files, and `verify --plan` shows the amount beforehand. Progress lines contain no file names.
- **Cost:** a very large file is finished before the time limit applies.

### Results belong to content, not to paths
A renamed or copied file reuses earlier results. Changing one setting repeats only the steps that depend on it.
- **Cost:** results are keyed by step version, so someone must raise the version whenever a step's output changes.

### Long steps renew their claim
A step holds a two-minute claim and renews it every 30 seconds while it works.
- **Alternative:** a long fixed limit, which was the first version. Any step beyond ten minutes could then run twice, and a crash blocked the file for ten minutes.
- **Cost:** a step that hangs would keep its claim, so FFmpeg and providers also have time limits.

### Hints about videos are measured, not judged by a model
The Review page lists videos that are almost black, covered, blurry, still for 20 seconds, or shorter than three seconds. Each hint has its reason and time. Iksha decodes only the full pictures of a video, usually one or two per second, and measures brightness, contrast, change, fine detail and loudness.
- **Alternative:** decode every picture. That finds shorter events, but takes many times longer for a large library.
- **Alternative:** ask an AI model. It could tell a boring scene from a good one, but needs weights, a graphics card and a test set.
- **Limits:** something that happens between two measured pictures is missed. If they are more than 12 seconds apart, Iksha claims nothing about that time. A grainy blurry video is not noticed. Shaking is not measured.
- **Sound:** a video with sound is listed apart from a silent one, and sound that could not be read never counts as silence.
- **Only hints:** a video with a normal part is listed apart, and no hint says that a file can be deleted or counts as saved space. "Not needed" is only a note in the catalogue.

### Measurements are stored, rules are not
The limits, such as how dark is dark, are applied when the list is shown. Changing one takes a second and reads no video again.
- **Cost:** the catalogue grows by about 20 bytes per measured picture.
- **First guesses:** the limits were chosen with generated videos. The page counts how often you agree with each hint, which shows the ones that need to change.

### Two searches, shown apart
The Find page searches words in folder names, file names, events, cameras, dates and your own labels. With a model it also searches what the pictures show.
- **Why apart:** a name or label is a fact, and a model's answer is a guess. Mixing them would hide which is which.
- **Words need no model:** the search works on folders as they are already named. If no file has all words, those with most of them are shown, and the page says so.
- **Limits:** there are no synonyms and no spelling correction for words.

### Pictures and words become numbers that can be compared
The model turns each picture into a row of numbers. A search turns the words into numbers too, and compares them with all pictures.
- **Alternative:** score fixed labels such as rain or group. Every new label would mean looking at every video again. Here a new question takes seconds.
- **One picture about every four seconds:** Iksha jumps to the nearest full picture, so it reads a small part of the file and not the whole video. Something shorter can be missed.
- **Ranges are estimates:** their ends lie halfway to the next picture. A gap that was not looked at always ends a range.
- **Always a best match:** the scores have no fixed meaning, so a moment is shown if it clearly stands out from the others. The page says that a match may still be wrong.
- **Cost:** about 1.4 KB per picture in the catalogue.

### A drive that drops out is not a damaged file
If a file cannot be analysed, Iksha checks whether the drive still answers. If it does not, nothing is stored and a later run tries that video again. A single picture that cannot be read is tried twice.
- **Why:** your NAS stopped answering for a short time twice in one day. Without this check, a video could have been marked as damaged, or as finished with moments missing.
- **Cost:** pictures from a file that really is damaged are read twice.

### Two readings must agree if a video seems to end early
FFmpeg reports no error if a network drive stops in the middle. Tried with real read errors: a video of 60 seconds was measured as 3 seconds and would have been stored as finished. Now Iksha measures again if the end is missing. It stores the result only if the second reading reaches the end or stops at the same place.
- **Alternative:** compare with the length of the file details only, and refuse every short result. But some videos really end early, for example after a full card, and would never be finished.
- **Cost:** such videos are read twice. Without sound, the end is guessed from the time between full pictures.
- **Limit:** a disk that fails at exactly the same place twice looks like a video that ends there. Measurements from before 27 December 2026 were not checked again.

### Every picture is compared, but thousands at a time
Iksha keeps the numbers of all pictures in memory and stores each column as one very large whole number. One multiplication then works on thousands of pictures at once.
- **Measured:** 262,000 generated pictures, about as many as your library would give, take 1.1 seconds per search. The first search after a start takes about 13 seconds, because Iksha loads the model, the names and all numbers.
- **Same results:** the sums are exact, so nothing is found or missed that was not before.
- **Alternative:** NumPy. It is several times faster still, but would be the first package that Iksha needs.
- **Alternative:** a search index that only looks at likely pictures. It takes almost no time, but can miss moments.
- **Cost:** about 1.6 KB of memory per picture with SigLIP 2, so about 430 MB for your library while Iksha runs. If a library is several times larger, NumPy is the next step.

### Real models run in a separate small program
`tools/picture_model` runs CLIP or SigLIP 2 with ONNX Runtime, on the graphics card through DirectML. Iksha starts it like any other local program.
- **Why apart:** it needs its own packages, and Iksha keeps having none. A crash of the model does not stop Iksha.
- **Alternative:** PyTorch. It runs more models, but takes several gigabytes. DirectML is small and also works with cards that are not from NVIDIA.
- **Cost:** a second environment to install. Another model means looking at all videos again, because the numbers of two models cannot be compared.
- **Edges are cut off with CLIP:** it looks at the square middle of a picture, so something at the side of a wide video can be missed. SigLIP 2 sees the whole picture, but squeezed.
- **Measured:** for one ride, about 85 % of the time went into reading pictures from the videos and not into the model. A larger model would therefore cost little time.

### SigLIP 2 for now, and whole scenes instead of single words
You compared ten searches without knowing which model was which: SigLIP 2 was better in 3, CLIP in 2, both were good in 3 and neither in 2.
- **Why SigLIP 2:** a small lead, and it sees the whole width of the picture. Ten searches on one ride are too few to be sure.
- **Against it:** "wet road" worked with CLIP and not with SigLIP 2.
- **Single words are weak:** "rain" did not find a ride in a folder named for rain, but "cycling in the rain" did with both models. The Find page says so.
- **Judged on 1,333 cycling videos:** 57 of the 80 first results of ten searches fit. Seven searches had 6 or more right of 8. A steep climb had 2, and a group in the rain had none.
- **Limit:** right and wrong results have the same average score. So Iksha cannot say that nothing fits, and shows its best guess.
- **To change it:** choose the other model in `providers.json`. Results of both are kept apart, so nothing is lost.

### No search by what people say
It was built, tried with a real model and removed, because you do not need it.
- **Why not keep it switched off:** unused code still has to be tested and understood.
- **What was learned:** the model guessed the wrong language for Telugu, and a run over the whole library would have taken more than a day.
- **To bring it back:** the code is in the Git history up to `8d152e8`. The contract for such models is still in `providers.py`, because ticket A01 asks for it.

### No fallback between providers
If the chosen provider fails, that step stops for the run. Iksha never tries another one.
- **Alternative:** switch automatically. It is more convenient, but private footage could reach a service you did not choose.
- **Cost:** you may have to run the analysis again.

### The picture model is downloaded by a separate setup
`iksha setup` says what it downloads, from where, how large it is and under which licence. It starts only after a yes. No other part of Iksha downloads anything. `--yes` answers every question, for setups without a person.
- **Fixed versions:** every model file and package must have a fingerprint that is stored in the project. A changed file is refused.
- **Selected last:** the model is chosen only after it answered a test question. A failed setup leaves the settings as they were, and the next try continues the download.
- **Alternative:** put the model into the Windows folder. That needs no internet, but makes the folder about 80 times larger, and we would pass on the model ourselves.
- **Limit:** if the page of the publisher disappears, new setups fail. Existing ones keep working.

### Without a usable graphics card the processor runs the model
Windows offers its interface for graphics cards even on a computer without one, and then the model cannot be opened. The program tries the graphics card first and then uses the processor. A driver can also end the whole program, so setup starts it a second time with `--cpu` and keeps that in the settings if only this works.
- **Measured on the owner's computer:** 209 pictures per second with the graphics card, 27 with the processor. The numbers they give agree.
- **The page says it:** the program reports where it ran, and setup then keeps `--cpu` in the settings. The Find page looks for that and says that looking at videos takes longer. A Mac always uses the processor here.
- **Limit:** after you add a graphics card, run `iksha setup` again. Until then the processor stays in use.

### The model library may not report its use
ONNX Runtime tells Windows by default how it is used, and Windows may send that to Microsoft. `picture_model.py` switches this off before it loads a model.
- **Limit:** this was found by reading its privacy notes on 27 December 2026. Earlier runs had it on. What Windows sent, if anything, is not known.

### Local does not mean isolated
Iksha itself opens no outside connection in local mode. This was tested with the network blocked by the operating system.
- **Limit:** a local model is a separate program, and Iksha cannot stop it from using the network. Choose models you trust, or block them in your firewall.

## Review page

- **Reachable only from this computer.** It needs the private link that `iksha review` prints, which stops working when you close the page server. Pages refer to files by number, so a request cannot ask for an arbitrary path.
- **No web framework.** There is nothing to build or update, and no outside code runs beside your media. The cost is more handwritten code. Reconsider this if the interface grows a timeline editor.
- **Clips are saved as times, not as new files.** Nothing is re-encoded and edits are instant. A video file is made only when you ask for it, see the next section.

## The page

- **Plain JavaScript in four files, no framework.** The page is 111 KB and needs no build step. The alternative, React, brings a build chain and more code to load. The cost: drawing and keeping pages in memory is our own code.
- **Pages stay in memory** (the last 12), with their place in the list. Going back is instant. Each change that Iksha saves raises a counter. A kept page with an older count is shown at once and then built again.
- **The browser draws the movements** (View Transitions). A browser without them changes the page at once. A new click ends the running movement.
- **Three pictures load at a time.** A browser keeps six connections to one server. If all of them waited for a slow drive, a click would have to wait too.
- **Recordings open in the program of the computer** (`POST /api/open`). 360 recordings always do, because a browser cannot show `.insv` and `.360` files. The alternative is a 360 player inside the page. It needs both lenses joined together, which the camera's own app does better. The cost: most apps start at the beginning, so the page shows the time of the moment. Only photos, videos and sound can be opened, only from the catalogue, only below an added folder, and only if the file did not change since the scan. Another kind of file could start something. The page sends a number, never a path.
- **Two files for two lenses:** if the second one (`_10_`) is opened, the first (`_00_`) goes to the app, which then loads both.
- **Light or dark is kept in a cookie,** because the address of the page changes with each start and the browser's own storage with it. The server writes it into the page, so that it does not flash white first.

## Clips for social media

In a video of at least 30 seconds, "Suggest clips" shows the best parts of 30 to 60 seconds, about one for every 2.5 minutes and at most 12. The code is in `highlights.py`.

- **It uses what is stored already:** the pictures that the model saw about every four seconds, and light, movement and sound if they were measured. So no video is read again, and half an hour takes about 0.15 seconds.
- **How a part is rated:** each picture is compared with texts for scenes that often work, such as action, a landscape or a face, and with texts for accidents. It also counts how much a part differs from the rest, and how much moves and sounds. Your own words count most.
- **From one video or a whole event:** "Suggest clips" on an event compares all its videos with each other, as if they were one long video, and shows up to 24 parts. A video of your library lasts 54 seconds on average, so the best parts of a day lie in many files. 300 such videos take 1.8 seconds, 1,000 take 6.
- **Always a best part:** everything is measured from the average of what is compared. So a dull video has a best part too, and the page calls it a guess. Comparing the whole library at once is not built, because it would take minutes.
- **Videos shorter than 30 seconds** are not suggested. They are listed under "Everything else".
- **Different scenes first:** a part that looks like an earlier suggestion loses points. Otherwise ten suggestions could show the same road.
- **Cuts** prefer a change of scene, and move up to two seconds to a clearly quieter place.
- **Nothing is left out silently:** every second is either in a suggestion or in "Everything else" with a reason, such as almost black or no picture there.
- **Nothing is saved or deleted by itself.** A suggestion becomes a clip only when you press Save.
- **Alternative:** a model that watches whole scenes and writes what happens. It could understand a story, which this cannot. But it needs a much larger model and many hours for your library. It is the next step if these suggestions are not good enough.
- **Limits:** something that happens between two pictures is missed. In videos over 80 minutes the pictures lie further apart. The texts and weights are first guesses, tried only with generated videos. Words that are spoken are not used.

## Clips as video files

On 2 January 2027 you asked for this, so it is now part of Iksha although D01 left it out. "Save as video files" on the Clips page makes a new MP4 file for each clip. The code is in `export.py`.

- **Encoded again, not copied.** A copy would lose nothing and take a second, but it can only start at certain pictures, often seconds away from your start. So the clip is made new with high quality (H.264, CRF 17). The cost is time: 4 seconds of 4K took 16 seconds on four processor cores, so a minute of 4K takes some minutes.
- **HDR stays HDR:** those clips become H.265 with 10 bits. As H.264 their colours would look grey. Some older devices cannot play them.
- **At most 4K.** Larger recordings are made smaller, because many phones cannot play more.
- **Nothing private goes along:** the place, the camera and the title are left out of the new file. Its name still holds the name of the recording, the times and your labels.
- **Never into the library, and nothing is replaced.** Iksha refuses a folder inside your library or its own state folder. If a name is taken, the new file gets a number. So saving twice makes two files.
- **Checked before it gets its name:** the length must be right. If you stop, or something fails, only the unfinished file of Iksha goes away. After a power cut a file named `.iksha-….part` can stay; you can delete it.
- **Not possible:** 360 recordings (.insv, .360, .osv) and raw video. Their own programs make a normal video first.
- **Limits:** the shape stays as it was filmed, so a wide video is not cut to an upright one. It uses the processor, not the graphics card, which would be faster but needs larger files for the same quality. It is one long job, so it waits while Iksha reads other files.

## Installing

### One command, one folder
`install.ps1` and `install.sh` get a fixed version of `uv`, check its fingerprint, and let it install Iksha with its own Python into one folder. The owner chose this instead of Docker and a zip.
- **Why `uv`:** it brings the right Python for each system, so Iksha needs no built program per system.
- **Failure:** if a download breaks off, nothing is selected and the command can run again. Iksha has to be closed during an update.
- **Trust:** a person has to trust a command from the internet. The files are short so that they can be read first.
- **Limits:** the search by picture needs a Mac with an Apple chip and macOS 14. FFmpeg for Mac is version 6.1.1, because its publisher has no newer fixed one.

### Updating and removing
Running the install command again updates Iksha. `uninstall.ps1` and `uninstall.sh` remove it: the program folder, the desktop icon and the command `iksha`. The installation shows both commands at its end.
- **The catalogue always stays,** because your clips and decisions cannot be made again. The removal says where it is. The picture model and FFmpeg are in the same folder and stay too, about 1.5 GB.
- **Stops before anything is touched** if Iksha is open, or if a catalogue is inside the program folder.
- **Alternative:** a command `iksha uninstall`. It is easier to remember, but on Windows a running program cannot delete itself.
- **Alternative:** offer to delete the catalogue as well. One wrong answer would cost many hours of work, so a person has to delete that folder by hand.
- **Cost:** the removal needs the internet, or a copy of the short file.

## Windows folder

### A folder with its own Python, not an installer
`tools/windows/build.py` makes a folder with Python, Iksha and `Setup.cmd`. A double-click makes the desktop icon and an empty catalogue.
- **Why:** it needs no administrator rights, changes nothing in Windows and can be deleted like any folder. It takes about 53 MB.
- **Alternative:** an installer. People know it, and it can update and remove itself. But it needs another tool, and Windows warns about it unless it is signed, which costs money.
- **Cost:** after moving the folder, `Setup.cmd` has to run again. Updating means unpacking a new folder.
- **Your catalogue is safe:** an existing one is kept. If the icon on the desktop opens another catalogue, setup stops and says so.
- **FFmpeg is not inside.** The owner decided on 27 December 2026 that the setup downloads it from its publisher, after a question. So we do not pass on a program under the GPL ourselves. Only `ffmpeg.exe` and `ffprobe.exe` are kept, with their licence.
- **Which FFmpeg is used:** an installed one first, then the one from the setup. Dates, previews and results can differ a little between versions.
- **Limit:** the version is fixed at 9.1. A security fix in FFmpeg needs a new version of Iksha.
- **Licence texts:** `tools/windows/licences` has the original texts for the libraries inside Python, from the makers of that Python. The build stops if it finds a library file without one. It cannot see libraries that are built into other files.
- **One exact Python version:** without it, an older `uv` builds a folder with an older Python, which misses security fixes. The cost is that somebody has to raise the version by hand.
- **Not ready to publish:** nobody with legal knowledge has checked the licences or the name, and no other computer was tried (O03).
- **Names:** people see "Project Iksha". The repository, the package and the zip file are `project-iksha`. The command, the module and the folder with the catalogue stay `iksha`, so that existing icons and catalogues keep working.

## Development

- **No runtime dependencies.** Less can break or be compromised. FFmpeg is optional and needed only for video.
- **Tests run on Linux and Windows.** The first Windows run exposed the change-time problem described above.
- **The workflow clones with plain Git.** This repository uses SHA-256 commits, which GitHub's checkout action could not fetch.

## Not proven yet

- Mapped drives, and how fast videos are looked at on a real NAS. Owner tests over SMB from Windows listed about 900 files per second and compared copies at 189 MB/s on average, without errors.
- Whether dates are right on real files, which nobody has checked by eye. In owner tests, JPEG, CR3, ARW, HEIC, MOV, MP4 and INSV files from Canon, Sony, Apple, DJI, Insta360 and Google cameras gave dates and camera names. HDR and 360 previews were not checked.
- How well a model finds the right moments in your footage. Two models work on this kind of computer, but only sample pictures with known content were checked.
- Libraries beyond about 160,000 files. The library view took about six seconds to build with 163,000 generated entries.
