# Use the player

[README](../README.md) · [Devices](devices.md) · [Library](library.md) · [Troubleshooting](troubleshooting.md)

## Find music

Press `/` in the player, enter a search, then press `Enter`. Use the arrows or `j` and `k` to move through results. Select a song or video to request playback, or open an artist, album or playlist to browse it. `Esc` returns to the previous view. While typing in a field, ordinary letters go into the field rather than triggering player commands.

Search and Home use the online catalog. They work without signing in on the computer. Press `l` for **My Library** instead if you want to browse [saved or imported music](library.md). From the device selector, `l` opens the library without connecting; press `d` when you're ready to connect a phone.

## Listening views

- **Vinyl** (`2` or `v`) opens after connection. Click **Up next** or press `c` for the whole queue. [View the turntable screenshot](screenshots/vinyl.png).
- **Focus** (`f`) enlarges the record. Press `f` again or `Esc` to return without losing your place in the browser.
- **Horizon** (`1`) replaces the record with a landscape. Both the scene and the spinning record follow playback state. They do not sample audio or use a microphone.

![Horizon view showing a sunset over water and the Android playback controls](screenshots/horizon.png)

Use a true-color terminal and a monospaced font that includes `▀`. At 80 × 24 cells, the turntable and queue fit side by side. Below 54 columns the turntable takes the full width; `c` still opens the queue. From 90 columns, the browser can show the current track's cover next to the list.

## Keyboard reference

| Where | Key | Action |
| --- | --- | --- |
| Selector | `1`–`9` | Connect to the corresponding available device |
| Selector | `/` · `p` | Rescan · pair a device |
| Selector or player | `l` · `u` · `s` | Browse My Library · refresh YouTube Music · review a Takeout import |
| Player | `1` · `2` or `v` · `f` | Horizon · Vinyl · toggle Focus |
| Player | `h` · `/` · `3` · `p` | Home · search · library · playlists |
| Browser | `j` or `↓` · `k` or `↑` | Move down · move up |
| Browser | `Enter` | Open the selected item or request playback as described below |
| Browser | `Esc` | Leave the field or go back |
| Player | `Space` · `b` | Toggle Android playback · send Previous |
| Player | `n` | Retry an unconfirmed queued request, otherwise start the next local item. If neither exists, send Android Next. |
| Player | `+` · `-` | Raise · lower device volume |
| Player | `r` · `d` | Refresh Android status or retry a lost connection · return to device selection |
| Browser | `a` | Append a playable song or video to the queue |
| Player | `c` | Open the local queue |
| Queue | `x` · `Ctrl`+`↑` · `Ctrl`+`↓` | Remove · move up · move down a pending item |
| Player | `?` | Show contextual help; close with `Esc` |
| Selector or player | `q` | Quit the remote |

## Albums and playlists

**Opening an album or playlist only displays its tracks.** It does not change playback or enqueue anything. What happens next depends on the action:

| Action | Plays now | Effect on Up next |
| --- | --- | --- |
| Select an album track or an ordinary song | That track | Does not add the rest of the album |
| Select a track inside a playlist | That occurrence | Remaining playable tracks go before the existing queue; the playlist stays open |
| **Play collection** | First playable track | Places the rest before existing items and opens Queue |
| **Add collection to queue** | Nothing | Appends all playable tracks in order |

The two collection actions are buttons, not dedicated shortcuts. They skip and count rows that are not songs or videos with a valid video identifier. A valid identifier does not guarantee that YouTube Music can play the track on your device. Selecting an item in the synced **Songs**, **Liked songs** or **Uploads** lists does not enqueue the rest of the library.

For example, if you have **X** waiting and select **B** in a playlist ordered **A, B, C, D**, Android is asked to play **B** and the queue becomes **C, D, X**. Select **C** again in that same open playlist and the queue becomes **D, X**, not **D, C, D, X**. Moving a manual entry into the playlist section breaks that automatic grouping so the app preserves your edit.

## Reading the queue

![Queue view with eight pending tracks and the current track's built-in cover](screenshots/queue.png)

*The screenshots show the running interface with fictional track data and a simulated Android connection.*

The queue belongs to this remote, not to YouTube Music. The number beside **Queue** counts **Up next** items only. An active item started from the queue appears as **Requested** until Android confirms it, then as **Now playing**. Only pending rows can be moved or removed. If playback started elsewhere, the player bar may show a track that is not a local queue item.

- **Adding to a playing track:** if Android reports an eligible playing title, new entries can follow it. Otherwise press `n` to start the queue.
- **No confirmation:** unlock the phone and check YouTube Music. If a queued request is still pending, `n` retries that track rather than skipping it. Check first: a timed-out request may have reached the phone.
- **Restart or device change:** pending items, including an unconfirmed queued request, are saved per device. No timer or autoplay flag is restored. Press `n` to continue when ready.

### How transitions work

For ordinary YouTube playlists (`PL…`) with valid, unique video identifiers, the remote can open a song with its playlist. If Android plays the expected next title, the local queue advances without reopening that song. A stable different title can trigger a request for the local choice. Earlier versions, ambiguous repeats and changes to the automatic playlist order use local control instead.

Keep the terminal app running for automatic advancement. Closing it does not stop Android's native queue. A launch is a request, not proof of playback. Confirmation requires an explicit playing state and a matching title from an eligible media session. Title matching is a heuristic; remixes, alternate titles and incomplete Android reports can prevent confirmation.

For locally timed transitions the remote uses Android's position, timestamp and speed when available. It can start a request slightly early, by up to one second with a rounded catalog duration. This can trim the end of a track. A title change triggers another observation after 150 milliseconds to check stability. Paused, missing or unconfirmed playback disarms the handoff timer. Gapless playback is not guaranteed.

## Artwork

The built-in illustrations need no extra software. Install ImageMagick 7 (`magick`) to enable local covers and public thumbnails. Once Android confirms a matching catalog track, the app first looks in `~/.config/ytmusic-connect/covers/` for the video identifier followed by `.png`, `.jpg` or `.jpeg` (up to 12 MiB). Otherwise it may request a public thumbnail. The image is cropped to a square for the browser, record label and accent color.

Use `YTMUSIC_CONNECT_OFFLINE_ART=1 .venv/bin/ytmusic` for local files and built-in illustrations only. This setting does **not** disable catalog searches, library sync or Takeout title lookups. See [network requests and storage](privacy.md).
