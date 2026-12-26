# Build a local library

[README](../README.md) · [Player](player.md) · [Commands](commands.md) · [Privacy](privacy.md)

You don't need a desktop account to search the public catalog. If you want to browse your own music, choose how to get the track information onto your computer. Neither option copies audio. You can browse without a connected phone; playback still requires Android.

| | YouTube Music sync | Google Takeout |
| --- | --- | --- |
| Best for | A library that updates while the app runs | A snapshot you can review before importing |
| Requires | Linux desktop keyring and a signed-in browser session | An existing export, no desktop sign-in to the app |
| Source | Your selected YouTube Music channel | The music tables in a ZIP or extracted folder |
| Update | `u` or periodic refresh | `s`, review, then **Apply changes** |
| Missing entries | Protected against incomplete reads | Missing songs or playlists can be removed from the snapshot |

Press `l` at the selector or in the player for **My Library**. When both sources exist, the synced library is shown first. Open **Recovery → Google Takeout** to see the separate import. In the player, `p` opens synced playlists if available, otherwise Takeout playlists. At the device selector, `p` means **pair**, not playlists.

## Sign in on Linux

**Optional.** This is a one-way metadata sync. The app does not edit your music account, modify Takeout or enqueue music when syncing. It does not read your browser profile. A browser session can give broader access than the app uses. If you don't want to grant that access, [import Takeout instead](#import-google-takeout).

1. On a trusted Linux desktop, unlock a Secret Service keyring such as GNOME Keyring. Open `music.youtube.com` in Firefox and verify that the intended channel is selected.
2. In a **private local terminal**, from the repository root, run `.venv/bin/python -I -m ytmusic_connect library login`. Wait until you see the hidden input prompt. Do not pipe input to this command.
3. In Firefox's Network panel, reload YouTube Music and locate a `POST` to `/youtubei/v1/browse`. Use **Copy Request Headers**. Paste **only at the hidden prompt**, then press `Ctrl+D`. To cancel, press `Ctrl+C`. Clear the clipboard and any clipboard history. Never paste the headers into a shell command, chat, file, log or issue.
4. The app verifies the channel, stores the session in the desktop keyring and starts a sync. Open `.venv/bin/ytmusic` and press `l`, or press `u` if the app was already open.

The next time you open the app it loads the local copy first, then refreshes at startup and every **30 minutes** while running, even at the device selector. Click the YouTube Music status bar or press `u` to refresh manually. No sync service remains after you quit. If your session expires or the channel changes, sign in again.

### What gets synced

**Songs**, **Liked songs**, **Saved albums** and their tracks, **Library artists**, **Followed artists**, **Uploads** and **Playlists**. Playlist order and repeated occurrences are preserved. Library artists are credited on saved tracks; followed artists are subscriptions. An artist page here lists matching saved songs, not the artist's entire public catalog. Unavailable entries may remain visible without being playable.

### Partial results and recovery

A report such as `194/204 read · partial` means the service declared 204 entries but only 194 could be identified. It does not prove that ten songs were deleted. A first partial read lets you browse what was returned.

- A failed refresh leaves the previous cache available. Empty, partial or failed collection reads do not confirm removals.
- To confirm a removal, the app needs two matching nonempty reads without detected gaps at least **ten minutes apart**. While waiting, it retains the previous album or playlist order rather than guessing where tracks belong.
- **Recovery → Earlier versions** holds one earlier version per affected collection after confirmed removals. It is not a full backup or a way to restore data to your account.

Use `.venv/bin/ytmusic-connect library status` for a local report. `library check` compares two live reads **without updating the cache**. `--details` adds private titles and compares playlist order and repeated tracks with Takeout. Matching reads show repeatability, not completeness. An older export may legitimately differ. See [all library commands](commands.md#library-commands) and [what logout removes](privacy.md#sign-out).

## Import Google Takeout

1. In Google Takeout, export **YouTube and YouTube Music**, including library songs and playlists. Keep the original export. The importer expects the following layout, including the two index files:

   ```text
   Takeout/YouTube and YouTube Music/
   ├── music (library and uploads)/music library songs.csv
   └── playlists/
       ├── playlists.csv
       └── <playlist name> videos.csv
   ```

2. Put a `takeout*.zip` file in Downloads. In a source checkout, `zip/takeouts/` also accepts ZIPs with other names. For an extracted export, use `Downloads/Takeout/YouTube and YouTube Music/` or a folder one level deeper, such as `Downloads/export-1/Takeout/YouTube and YouTube Music/`.
3. Press `s` or click the **Takeout** bar. Select the export and review added and removed titles, updates, playlist changes, invalid video identifiers and missing files. Scroll for the full list.
4. Choose **Apply changes** to update the local snapshot, or `Esc` to cancel. If the export or database changes after the preview, open it again and review the new differences.

> **The export replaces the logical contents of the Takeout snapshot.** It is not an incremental list of additions. Songs and playlists absent from the export can disappear from that snapshot. There is no automatic backup of the previous import. Original files, the synced library and your account are not changed.

The app checks for exports at startup and every minute. It uses `XDG_DOWNLOAD_DIR` or the desktop `user-dirs.dirs` configuration, with `Downloads`, `Scaricati` and `Download` under your home directory as fallbacks. Identical ZIPs appear once, preferring the project copy. Sorting is by local change time. **Review ZIP or folder** means that a recently changed export differs from the snapshot, not that Google created a newer export. Nothing is imported automatically.

Use one unencrypted ZIP, stored or deflated, up to 128 MiB, 20,000 entries and 32 MiB of music tables. The importer reads the tables without extracting the archive to disk. For larger or split exports, extract and combine the complete music folder first. Links, unsafe paths and ambiguous playlist file mappings are rejected. A playlist with no track file can appear empty on first import; a missing file cannot silently clear an existing populated playlist.

The importer matches songs and playlists by their identifiers and updates changed records in a transaction. An identical import leaves the last sync time unchanged. Unlike the interactive preview, the [command-line import](commands.md#import-a-google-takeout-snapshot) applies changes immediately.

### What the export can tell you

- **Imported library → Songs** contains the exported songs, sorted by artist, album and title.
- **Browse by song metadata → Artists / Album groups** groups songs by primary artist and, for albums, by album title as well. A group is not proof that you saved the whole album. These tracks are alphabetized, not necessarily in release order.
- **Playlists** follows the exported order. A valid video identifier may be playable even if the export has no matching title.

On startup and after an interactive update, the app looks up missing playlist titles sequentially in the public catalog. It saves each successful result in a separate cache, not in the original export. Reopen the playlist to see new names. Unresolved items can appear as `Video <ID>` and are retried on a later startup. A public video title may refer to a live performance or a whole album rather than a studio track.

## Legacy saved albums lookup

Without a synced copy, **YouTube Music · Online → Saved albums** is a separate, on-demand account lookup. It is not the Takeout **Album groups** view. This older OAuth authorization method is not needed for public browsing, Takeout or browser-based sync.

If you already maintain a compatible client, supply `YTMUSIC_CONNECT_YT_CLIENT_ID` and `YTMUSIC_CONNECT_YT_CLIENT_SECRET` through a private environment, then run `.venv/bin/ytmusic-connect yt-auth --open-browser`. Alternatively, the `[ytmusic]` section in your private `config.toml` accepts `client_id`, `client_secret` and `oauth_file`. Environment values override file settings. Keep secrets and the resulting `oauth.json` outside the repository. See [file locations](privacy.md#local-files).

If YouTube rejects the legacy request or renewal fails, the app can retry public browsing without signing in. The account lookup reports the error rather than showing an empty library or replacing saved albums with inferred groups.
