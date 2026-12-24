# bt-music-remote

**Control YouTube Music on your Android phone or tablet from a Linux terminal.** Search for a track, start a playlist halfway through, and line up the next few songs without reaching for your phone.

![Vinyl view with the turntable, eight queued tracks and the Android playback bar](docs/screenshots/vinyl.png)

*Vinyl in the running terminal interface. The screenshots use a simulated phone, fictional track metadata and the app’s built-in artwork.*

The phone plays the audio through its usual speakers or headphones. Your computer sends commands over a cable or Wi-Fi using Android Debug Bridge (ADB). **You don’t need to pair the computer over Bluetooth or download any audio.** YouTube Music availability and account restrictions on the phone still apply.

## Install on Linux

You need Git, Python 3.11 or newer with `venv`, and ADB. On Ubuntu or Debian, install `git`, `python3-venv` and `adb` if needed. Check `python3 --version` first. For wireless pairing, use [recent Android platform tools](docs/devices.md#install-adb). Start on a trusted network: if no devices are listed, the selector can check the local network for older devices.

```bash
git clone https://github.com/DanieleMDiNosse/bt-music-remote.git
cd bt-music-remote
python3 -m venv .venv
.venv/bin/python -m pip install -c requirements.txt -e .
.venv/bin/bt-music-tui
```

Already cloned the project? Start at `python3 -m venv .venv` in the project directory. On subsequent launches, just run `.venv/bin/bt-music-tui` there. No environment activation is needed. Native Windows is not supported; [see platform notes](docs/devices.md#platforms).

## Play your first track

1. Open YouTube Music on Android. Connect the phone with **USB debugging** enabled and approve the computer, or [pair over Wi-Fi](docs/devices.md#wireless-debugging) with `p` in the device selector.
2. Click the device or press its number. The player opens in **Vinyl**.
3. Press `/`, type a search and press `Enter`. Select a song with the arrow keys and press `Enter` again. The player shows what Android reports, not just what you selected.
4. Press `a` on another song to queue it. Press `v` to see **Up next** beside the turntable, or `c` to edit the queue. Leave the app running for automatic transitions.

| In the player | Keys |
| --- | --- |
| Play or pause · next · previous | `Space` · `n` · `b` |
| Volume | `+` / `-` |
| Search · library · playlists | `/` · `l` · `p` |
| Horizon · Vinyl · Focus | `1` · `2` or `v` · `f` |
| Back · help · devices · quit | `Esc` · `?` · `d` · `q` |

**No phone connected?** Press `l` at the selector to browse a cached library, or `s` to review a Google Takeout export. Desktop sign-in is optional. Offline browsing stores track information, not songs.

**Prefer a shell command?** Run `.venv/bin/bt-music --help`. For example, `.venv/bin/bt-music play-pause 192.168.1.50:37123` toggles playback on an authorized device. Substitute its current connection address and port.

## Guides

- [Connect a device](docs/devices.md) — setup, wireless pairing, aliases and reconnecting.
- [Use the player](docs/player.md) — all shortcuts, screenshots, artwork, albums and queue behavior.
- [Build a local library](docs/library.md) — optional YouTube Music sync, Google Takeout and recovery.
- [Command reference](docs/commands.md) — scripting, device targets and library commands.
- [Privacy and storage](docs/privacy.md) — network requests, files, account access and logout.
- [Troubleshooting](docs/troubleshooting.md) — missing devices, silent playback and incomplete libraries.

[Changelog](CHANGELOG.md) · [Contributing and testing](CONTRIBUTING.md) · [Rights and permissions](LICENSE)
