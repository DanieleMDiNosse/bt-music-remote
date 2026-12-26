# ytmusic-connect

**Control YouTube Music on your Android phone or tablet from Linux.** Search for a track, start a playlist halfway through, and line up the next few songs from a Winamp-style desktop window — or from a terminal — without reaching for your phone.

![Winamp-style desktop window showing the main player deck, eight queued tracks and Media Library search results](docs/screenshots/gui.png)

*Desktop interface (`ytmusic-gui`) with the player deck, Playlist (Queue) and Media Library panels. The screenshots use a simulated phone, fictional track metadata and the app’s built-in artwork.*

The phone plays the audio through its usual speakers or headphones. Your computer sends commands over a cable or Wi-Fi using Android Debug Bridge (ADB). **You don’t need to pair the computer over Bluetooth or download any audio.** YouTube Music availability and account restrictions on the phone still apply.

## Install on Linux

You need Git, Python 3.11 or newer with `venv`, ADB, and Tkinter (`python3-tk`) for the desktop window. On Ubuntu or Debian, install `git`, `python3-venv`, `python3-tk` and `adb` if needed. Check `python3 --version` first. For wireless pairing, use [recent Android platform tools](docs/devices.md#install-adb). Start on a trusted network: if no devices are listed, the app can check the local network for older devices.

```bash
git clone https://github.com/DanieleMDiNosse/ytmusic-connect.git
cd ytmusic-connect
python3 -m venv .venv
.venv/bin/python -m pip install -c requirements.txt -e .
.venv/bin/ytmusic-gui
```

To add **YTMusic Connect** to your Linux applications menu with its desktop icon:

```bash
bash scripts/install-desktop-entry.sh
```

Remove the desktop entry at any time with `bash scripts/install-desktop-entry.sh --uninstall`.

Already cloned the project? Start at `python3 -m venv .venv` in the project directory. On subsequent launches, run `.venv/bin/ytmusic-gui` (or open **YTMusic Connect** from your applications menu). No environment activation is needed. Native Windows is not supported; [see platform notes](docs/devices.md#platforms).

## Play your first track

1. Open YouTube Music on Android. Connect the phone with **USB debugging** enabled and approve the computer, or open the **Devices** tab (`d` or the Eject button) and click **Pair Wi-Fi...** to [pair over Wi-Fi](docs/devices.md#wireless-debugging).
2. Select your phone in **Devices** and click **Connect Selected** (or double-click it). You can also enter an `IP:port` directly and save a custom device alias.
3. Click the **Search** bar (or press `/`), type a query and press `Enter`. Double-click a song or click **Open / Play** to request playback. The deck shows what Android reports, not just what you selected.
4. Click **+ Queue (a)** (or press `a`) on other songs to line them up in **Playlist (Queue)**. Reorder pending tracks by dragging them or using `UP`/`DN` (`Ctrl+↑`/`Ctrl+↓`). Leave the app running for automatic transitions.

| In the desktop window | Controls & keys |
| --- | --- |
| Play or pause · previous · next · stop | `Space` · `b` · `n` · Stop button |
| Volume | Volume slider or `+` / `-` |
| Search · Home · Library · Playlists · Devices | `/` · `h` · `l` · `p` · `d` (or Eject) |
| Playlist panel · queue song · remove · reorder | `PL` (`c`) · `a` · `x` / `Del` · `Ctrl+↑` / `Ctrl+↓` |
| Font size · compact bar · always on top | `A-` / `A+` (`Ctrl+-` / `Ctrl++` / `Ctrl+0`) · Windowshade · `TOP` |
| Refresh · online sync · Takeout · help · quit | `r` · `u` · `s` · `?` · `q` |

The window is freely resizable, scales fonts on the fly (or via `.venv/bin/ytmusic-gui --font-size 16`), collapses to a compact **Windowshade** bar on titlebar double-click, and toggles elapsed/remaining time when clicking the progress bar clock.

**No phone connected?** Open **Library** (`l`) to browse a cached library, or **Sync** (`s`) to review a Google Takeout export. Desktop sign-in is optional. Offline browsing stores track information, not songs.

## Terminal interface

Prefer working in a terminal — or running without `python3-tk`? `ytmusic-connect` also includes a full keyboard-and-mouse Textual terminal interface (`.venv/bin/ytmusic`) that shares the same persistent per-device queues, device aliases, library caches and single-instance controller lock as the desktop window.

![Terminal Vinyl view with the turntable, eight queued tracks and the Android playback bar](docs/screenshots/vinyl.png)

*Vinyl view in the terminal interface (`ytmusic`). Additional [Horizon](docs/screenshots/horizon.png) and [Queue](docs/screenshots/queue.png) screenshots are in the player guide.*

```bash
.venv/bin/ytmusic                  # Open the terminal device selector
.venv/bin/ytmusic 192.168.1.50:37123  # Connect directly to a known endpoint
```

| In the terminal player | Keys |
| --- | --- |
| Play or pause · next · previous · volume | `Space` · `n` · `b` · `+` / `-` |
| Search · library · playlists · queue | `/` · `l` · `p` · `c` (`a` to queue) |
| Horizon · Vinyl · Focus views | `1` · `2` or `v` · `f` |
| Back · help · devices · quit | `Esc` · `?` · `d` · `q` |

## Command-line remote

**Prefer a single shell command or script?** Run `.venv/bin/ytmusic-connect --help`. For example, `.venv/bin/ytmusic-connect play-pause 192.168.1.50:37123` toggles playback on an authorized device. Substitute its current connection address and port.

## Guides

- [Connect a device](docs/devices.md) — setup, wireless pairing, aliases and reconnecting.
- [Use the player](docs/player.md) — views, shortcuts, screenshots, artwork, albums and queue behavior.
- [Build a local library](docs/library.md) — optional YouTube Music sync, Google Takeout and recovery.
- [Command reference](docs/commands.md) — scripting, device targets and library commands.
- [Privacy and storage](docs/privacy.md) — network requests, files, account access and logout.
- [Troubleshooting](docs/troubleshooting.md) — missing devices, silent playback and incomplete libraries.

[Changelog](CHANGELOG.md) · [Contributing and testing](CONTRIBUTING.md) · [Rights and permissions](LICENSE)
