# Design of the Iksha page

Asked for by the owner on 2 January 2027: rich, clean, modern, transparent, light and dark, intuitive, light on the browser, and very smooth. Approved and built on the same day, in `src/iksha/web/`. `mock.html` is the first draft that can be clicked. Its pictures, names and numbers are made up.

## Pages

| Today | New place |
| --- | --- |
| Find | **Find**, the first page |
| Library | **Library**: years and events with pictures. An event opens its files and the camera clock |
| Recordings | Every video opens from Find, Library, Clips or Review. The full list is **All files** under Sources |
| Clips | **Clips**, with labels as filters. **Suggested clips** shows the best parts of all videos of an event. **Save as video files** makes files to post |
| Review | **Review**: one video at a time, three answers, and undo |
| Overview, Duplicates | **Sources**: folders, current work, the list of identical files as it is today, light or dark |

## Videos that a browser cannot play

- Every recording has **Open in its app** and **Show in folder**. They start the program that the computer uses for such files.
- A 360 recording (`.insv`, `.360`) shows **Play in the 360 app** in the middle instead of a player. For a search result, the time of the moment stands below it, because most apps start at the beginning.
- Without a program for such files, Windows asks which one to use. A Mac shows a message that names the app to install.

## How it moves

- **A video grows out of its picture** and goes back into it. You always see where you came from.
- **Going back is instant.** Each page stays in memory, with its place in the list.
- **A new click never waits** for an old movement to end. Movements take 0.16 to 0.32 seconds.
- Moving the mouse across a picture looks through the moment.
- If the computer asks for less movement or less transparency, the page follows.

## Look

- The pictures bring the colour. Everything else is black, white and grey. Red is only for time: the clip, the position and the places that fit.
- Glass only on things that float: the top bar, the player buttons and small windows. Never on pictures, because blurring many things makes a browser slow.
- Light, dark, or like the computer. The choice is remembered.
- "Transparent" also means honest: the top bar always shows what Iksha is doing, with a Stop button.

## Keys

`/` search, `Ctrl` or `Cmd` + `K` go anywhere, `1` to `4` pages, `Esc` back. In a video: space plays, arrows move 5 seconds, `I` and `O` set start and end, `N` and `P` change the moment. In Review: `K`, `N`, `U`, and `Z` for undo.

## Limits for the real page

- No framework, no web fonts, nothing from the internet. At most 130 KB for the page code, not compressed. It is 123 KB, with clip suggestions and clip export. The first plan said 100 KB; the old page had 57 KB.
- No task may block the page for more than 50 ms. Long lists are drawn in parts.
- Everything works with the keyboard, and from 360 pixels wide.
- Every page has a state for loading, empty, drive not reachable and nothing found.

## What the server needs

- The search, clips, decisions and work use what is there today.
- **Library pictures:** an event needs up to three files to show. `/api/library` sends them.
- **Looking through with the mouse:** the server can make a picture at any time of a video, but each one reads from the NAS. So it starts only after a short rest, asks for at most five pictures and keeps them. Pictures of a list load three at a time, so that a slow drive never blocks a click.
- **The strip below the video** needs up to 12 such pictures. The page asks for 10, one by one, and the player does not wait for them.

## Exact edges in long videos

In a long video, a small drag of the clip edge would jump by minutes. So there are two strips: the upper one shows the whole video, the lower one only the time around the clip. The edges are set in the lower one.

## Tested

In Chromium, light and dark, at 1280 and 390 pixels, with generated videos. With 1,500 generated events, a click shows the next page in 47 to 66 ms, and no script runs for more than 50 ms. Not tried in Safari, Firefox or Edge, on real videos, or with the real 360 apps.
