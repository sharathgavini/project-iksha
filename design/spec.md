# Design of the Iksha page: proposal

Asked for by the owner on 2 January 2027: rich, clean, modern, transparent, light and dark, intuitive, light on the browser, and very smooth. Not approved yet. Open `mock.html` in a browser to try it. Its pictures, names and numbers are made up.

## Pages

| Today | New place |
| --- | --- |
| Find | **Find**, the first page |
| Library | **Library**: years and events with pictures. An event opens its files and the camera clock |
| Recordings | No page of its own. Every video opens from Find, Library, Clips or Review |
| Clips | **Clips**, with labels as filters |
| Review | **Review**: one video at a time, three answers, and undo |
| Overview, Duplicates | **Sources**: folders, current work, the list of identical files as it is today, light or dark |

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

- No framework, no web fonts, nothing from the internet. At most 100 KB for the page code. Today it is 57 KB.
- No task may block the page for more than 50 ms. Long lists are drawn in parts.
- Everything works with the keyboard, and from 360 pixels wide.
- Every page has a state for loading, empty, drive not reachable and nothing found.

## What the server needs

- The search, clips, decisions and work use what is there today.
- **Library pictures:** an event needs up to three files to show. The server does not send them yet.
- **Looking through with the mouse:** the server can make a picture at any time of a video, but each one reads from the NAS. So it starts only after a short rest, asks for at most five pictures and keeps them.
- **The strip below the video** needs up to 12 such pictures. They appear one by one, and the player does not wait for them.

## Not solved in the mock

In a long video, a small drag of the clip edge jumps by minutes. The real page zooms the strip to the time around the clip while you drag.

## Order of work

1. Top bar, colours, themes and movements. All old pages keep working inside.
2. Find and the player with clips.
3. Library and Clips.
4. Review and Sources.

Each step is tested in Chromium, in both themes and at phone size, and can be used right away.
