# Command reference

[README](../README.md) · [Connection guide](devices.md) · [Library guide](library.md)

Run examples from the checkout after [installation](../README.md#install-on-linux). Paths include `.venv/bin/` so they work in a fresh shell. If you prefer shorter commands, run `source .venv/bin/activate` in Bash first and omit that prefix until you leave the shell or run `deactivate`.

```bash
.venv/bin/ytmusic-connect --version
.venv/bin/ytmusic-connect --help
.venv/bin/ytmusic-connect play-video --help
.venv/bin/ytmusic --help
.venv/bin/ytmusic-gui --help
```

## Device commands

Use the phone's **connection** address, not the temporary pairing port. Replace the example below. An explicit `host:port` selects that endpoint. A bare host can reuse an existing transport or fall back to port `5555` for a new connection. For a wired phone, use the device selector.

```bash
phone=192.168.1.50:37123
.venv/bin/ytmusic                 # Open the terminal device selector
.venv/bin/ytmusic "$phone"        # Alternatively, connect directly
.venv/bin/ytmusic-gui             # Open the Winamp-style desktop GUI
.venv/bin/ytmusic-gui "$phone"    # Connect directly in the desktop GUI
```

The following are independent commands, not a sequence to run all at once:

```bash
.venv/bin/ytmusic-connect scan                # List devices and check the local network
.venv/bin/ytmusic-connect connect "$phone"    # Create or reuse a connection
.venv/bin/ytmusic-connect play-pause "$phone"
.venv/bin/ytmusic-connect next "$phone"
.venv/bin/ytmusic-connect prev "$phone"
.venv/bin/ytmusic-connect vol-up "$phone"
.venv/bin/ytmusic-connect vol-down "$phone"
```

`scan` combines active Android Debug Bridge (ADB) transports, wireless announcements and a legacy port-5555 check on a private or link-local IPv4 `/24` network when available. Only use discovery on networks where you have permission. Scanning is not required if you know the target.

Media commands connect as needed and run with `adb -s` for the selected transport. **`next` sends Android's Next key.** It does not consume an entry from the terminal app's local queue; use `n` in the player for that. Volume commands move one step.

### Request a specific track

`play-video` takes the 11-character video identifier, not the whole link. For a YouTube Music watch link, use the value of the `v` parameter. A successful command means Android accepted the launch request, not that playback started.

```bash
read -r -p 'YouTube Music video ID: ' video_id
.venv/bin/ytmusic-connect play-video -- "$phone" "$video_id"
```

## Library commands

These do not require a connected phone. See [private sign-in instructions](library.md#sign-in-on-linux) before enabling sync. The first command requires an interactive local terminal. Do not pipe session data to it.

```bash
.venv/bin/python -I -m ytmusic_connect library login
.venv/bin/ytmusic-connect library status          # Local report; no network request
.venv/bin/ytmusic-connect library sync            # Refresh once
.venv/bin/ytmusic-connect library check           # Compare two live reads without saving
.venv/bin/ytmusic-connect library check --details # Include titles and compare playlist order with Takeout
.venv/bin/ytmusic-connect library logout          # Disable sync and remove the app's keyring entry
```

Reports can contain private titles. Two matching reads indicate repeatability, not completeness. Logout retains local caches and does not sign you out of Firefox.

### Import a Google Takeout snapshot

**These commands apply changes immediately.** Use `s` in the app for a preview first. Choose one source, a ZIP or an extracted directory:

```bash
.venv/bin/ytmusic-connect import-takeout "$HOME/Downloads/takeout.zip"
.venv/bin/ytmusic-connect import-takeout "$HOME/Downloads/export-1"
```

`--output FILE` selects a different SQLite file and writes `manifest.json` beside it. Use a separate directory for an experimental import. The normal player still reads its [default snapshot](privacy.md#local-files).

### Legacy account lookup

`.venv/bin/ytmusic-connect yt-auth --open-browser` is for the optional [legacy authorization flow](library.md#legacy-saved-albums-lookup). It does not configure browser-based library sync or wireless pairing.
