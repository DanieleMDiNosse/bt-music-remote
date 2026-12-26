# Privacy and storage

[README](../README.md) · [Devices](devices.md) · [Library](library.md)

## What leaves your computer

| Feature | Destination and data |
| --- | --- |
| Device discovery and controls | Android Debug Bridge (ADB) on your computer and the selected Android device. Discovery can also check local wireless announcements and port `5555` on the local network. |
| Search, Home and opening catalog pages | YouTube Music receives the query or item identifiers through `ytmusicapi`. A desktop sign-in is not required for public content. |
| Takeout import | The archive is read locally. For missing playlist titles, the app can send uncached video identifiers to the public catalog in the background. |
| Optional library sync | The app uses your browser session on `music.youtube.com` to verify the selected channel and read library metadata. It does not upload the Takeout export. |
| Optional artwork | With ImageMagick 7 present, a confirmed track may trigger an anonymous request for a public Google or YouTube thumbnail. It does not use library credentials or follow redirects. |

`YTMUSIC_CONNECT_OFFLINE_ART=1` disables remote artwork requests only. A local library is not a guarantee of zero network traffic. The remote does not download audio, capture a microphone or route sound through your computer.

## Device and account access

Only authorize trusted computers. Android debugging gives broader access than music controls. Review the phone's authorization prompt, check the pairing address before submission, and revoke debugging access on Android when no longer needed. Pairing is independent of YouTube Music sign-in.

The optional [library sign-in](library.md#sign-in-on-linux) is sensitive. The client limits its browser-session requests to account verification and browsing, but the session itself can authorize more. Keep it out of files, shell history, chat, issue reports and screenshots. Use an unlocked desktop keyring and a private terminal. Do not share clipboard history or recordings of the sign-in process.

## Local files

These are the default Linux locations. `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME` can change the corresponding base directories. Treat the library, queues, aliases and any backups as private even when they contain no login material.

| Default location | Contents |
| --- | --- |
| `~/.config/ytmusic-connect/device_aliases.json` | Saved names and device identities |
| `~/.config/ytmusic-connect/gui.json` | Saved desktop GUI font size preference |
| `~/.config/ytmusic-connect/covers/` | Optional local cover files named by video identifier |
| `~/.config/ytmusic-connect/config.toml` | Optional legacy account settings |
| `~/.config/ytmusic-connect/oauth.json` | Legacy authorization only; protect this file |
| `~/.local/share/ytmusic-connect/online/` | Per-channel SQLite caches, previous collections, sync lock and the enabled marker |
| `~/.local/share/ytmusic-connect/takeout/library.sqlite` | Imported songs and ordered playlist entries |
| `~/.local/share/ytmusic-connect/takeout/manifest.json` | Source path, time and counts of the last changed import |
| `~/.local/share/ytmusic-connect/takeout/metadata.sqlite` | Public titles and artists resolved separately from Takeout |
| `~/.local/state/ytmusic-connect/queues/` | Pending tracks per device; no running timer |
| `~/.local/state/ytmusic-connect/events.log` | Rotating diagnostics: operation names and exception types, not raw device or catalog responses |
| `~/.cache/ytmusic-connect/controller.lock` | Prevents two interactive controllers from running for the same user |

`YTMUSIC_CONNECT_CONFIG_FILE` overrides the settings file location. Aliases, covers and the default legacy token file are relative to its directory. `YTMUSIC_CONNECT_YT_OAUTH_FILE` overrides the legacy token path; relative paths resolve against that same directory. The browser session belongs in the desktop keyring, not in any of these files.

## Sign out

Close the interactive app and run `.venv/bin/ytmusic-connect library logout` from the checkout. This disables automatic account sync and removes the app's browser-session entry from the keyring. If removal cannot be confirmed, unlock the keyring and retry. Restart an already running interface to clear the in-memory view.

Logout **does not** sign you out of Firefox, revoke Android debugging access, remove local caches, erase original exports or revoke a separate legacy OAuth grant. Manage those independently. For a bug report, share the error category and reproduction steps rather than a database, full diagnostic report or browser request.
