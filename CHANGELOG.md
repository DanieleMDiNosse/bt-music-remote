# Changelog

This log describes the changes between versions of `ytmusic-connect` in the source tree. It does not imply a package registry release.

## 0.2.0

### Added

- A keyboard and mouse interface (`ytmusic`) with Vinyl, Focus and Horizon views, contextual help, artwork and Android playback status.
- A resizable Winamp 2.x-inspired native Tkinter desktop interface (`ytmusic-gui`) with Windowshade mode, inline cover art, Playlist/Queue editor, Media Library (Search, Home, Library, Playlists, Devices & aliases, Sync & Takeout) and wireless pairing dialog, sharing the same persistent queues and single-instance controller lock as the TUI.
- Public YouTube Music search, Home, artists, albums and playlists. The `play-video` command opens a specific video in YouTube Music on Android.
- In-app wireless pairing, automatic device discovery, saved aliases, offline indicators and reconnection to known devices.
- A persistent local queue per device. Play a whole collection, start partway through a playlist, or reorder pending tracks without editing the original playlist.
- Optional read-only library sync on Linux, with channel-specific local storage, partial-read warnings and recovery of earlier collections.
- Google Takeout import from a ZIP or folder, a preview of changes, and a separate cache for missing playlist titles.
- Installable command-line entry points, automated package checks and tests for the terminal interface.

### Changed

- Android media commands target the selected transport. The player distinguishes a request from a matching playback report.
- `ADB_PATH` takes precedence over project-local platform tools, which take precedence over the system installation.
- The volume-up control now uses Android's volume-up key code.

### Upgrading from 0.1.0

Run the [installation steps](README.md#install-on-linux) even if you previously installed `requirements.txt` alone. Installing the project creates the desktop, terminal and CLI launchers. Existing `python -m ytmusic_connect` commands still work in that environment. No desktop sign-in is required for basic controls.

## 0.1.0

- Initial command-line remote: find and connect to Android devices, toggle playback, skip tracks and adjust volume.
- Platform tools installation scripts for Linux and Windows.
