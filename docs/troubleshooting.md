# Troubleshooting

[README](../README.md) · [Connection guide](devices.md) · [Player](player.md) · [Library](library.md)

## The shell cannot find `bt-music-tui`

Run `.venv/bin/bt-music-tui --help` from the project directory. If the file is missing, [install the project](../README.md#install-on-linux); installing dependencies alone does not create its commands. If Python cannot create a virtual environment on Ubuntu or Debian, install the `python3-venv` package matching your interpreter. Use Python 3.11 or newer.

If you see **another controller is running**, close the other interactive session with `q`. Only one terminal controller can own playback for a user. An existing lock file by itself does not mean a controller is active.

## ADB not found or pairing is unavailable

Check which Android Debug Bridge (ADB) installation you're using. For the project copy, run `./platform-tools/adb version`; for a system installation, run `adb version`. If `adb pair` or `adb mdns services` isn't recognized, use [current platform tools](devices.md#install-adb). A newer client can still be talking to an older server. On supported versions, `adb server-status` shows the running server and whether wireless discovery is enabled.

## The phone does not appear

1. Unlock Android and check that debugging is still enabled. For a cable, run `adb devices` and accept the authorization prompt. For Wi-Fi, make sure the devices can reach one another on the same network.
2. Press `/` in the selector. **DISCOVERED** does not mean authorized. For an authentication failure, press `p` and [pair again](devices.md#wireless-debugging) using a fresh code and the dialog's pairing port.
3. For a refusal or timeout, read the current **connection** port on the main wireless debugging screen. Try `.venv/bin/bt-music-tui 192.168.1.50:37123` with your own address after quitting any existing controller.
4. If a previously connected device disappeared, use `r` to retry or `d` to return to the selector. A saved offline row cannot connect until a live transport or announcement is found.

Some ADB versions only report that a connection failed. When available, the app checks newly appended lines of the local ADB server log for a certificate rejection specific to that connection. It does not copy the log. Without evidence of rejection, a generic failure is not proof that you need to pair again.

## YouTube Music opens but stays silent

Unlock the phone, open YouTube Music and check for a prompt or unavailable track. Press `r` in the player. **Playback requested** means a launch was sent; the word **Playing** in the status bar describes the Android session and may refer to another track. Confirmation requires a matching title and an explicit playing state.

If the correct track is paused, `Space` toggles playback. Avoid toggling blindly: the track may have started already. If an unconfirmed queued request is still silent, `n` retries it. A timeout does not establish that the phone ignored the previous command.

## The title is wrong or the queue stops

Android may keep several media sessions. The remote prefers a playing session, then the best available record. Check the phone directly and refresh with `r`. Different titles, missing metadata, buffering or a paused player can prevent an automatic transition. Near a track boundary, YouTube Music's own queue may also advance. See [transition behavior](player.md#how-transitions-work).

After reopening or reconnecting, select the same device, inspect `c`, then press `n` when ready. The saved queue does not restart automatically. The `bt-music next` shell command controls Android directly, not the local queue.

## My library looks incomplete

- **Account sync:** run `.venv/bin/bt-music library status`. A partial or empty read is not proof of deletion. If prompted, unlock the desktop keyring or [sign in again](library.md#sign-in-on-linux). For a rate limit, wait before retrying. Check **Recovery → Earlier versions** for earlier collections.
- **Takeout not listed:** check the [file layout and archive limits](library.md#import-google-takeout). For a stale database schema, reimport a complete export. If the preview was invalidated, reopen it rather than applying stale changes.
- **A playlist shows `Video <ID>`:** keep the app open while it looks up missing public titles, then reopen the playlist. Some videos are no longer public. Failed lookups are not cached and may be retried at startup.
- **No saved albums:** an inferred Takeout album group is not an account save. Use the synced library for saved albums or see the [legacy lookup](library.md#legacy-saved-albums-lookup).

## No cover or a broken-looking record

Use a true-color terminal and a monospaced font with upper half blocks (`▀`). Built-in illustrations work without ImageMagick. For custom artwork check `magick -version`, the local filename and [artwork settings](player.md#artwork). The player follows confirmed playback, not the highlighted search result.

If the problem persists, see [how to report a problem](../CONTRIBUTING.md#report-a-problem). Do not attach account headers, exports or complete device dumps.
