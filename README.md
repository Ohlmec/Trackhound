# Trackhound

Trackhound sniffs out the tracks from your DJ set tracklists, flags fake 320s and upscaled FLACs, skips what you already own, and builds playlists you can import into your DJ software.

## Before you start

**Everyone needs:**

- [ ] **Docker.** Mac or Windows: install [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Windows uses WSL 2, and the installer sets it up). Linux: Docker Engine with the Compose plugin. A NAS: its Docker app (QNAP Container Station, Synology Container Manager, Unraid). Check with `docker compose version`.
- [ ] **Git**, to download and update the code. Macs prompt you to install it the first time you run `git`. Windows: [Git for Windows](https://git-scm.com/download/win). Or use GitHub's Code > Download ZIP, but then updates are manual.
- [ ] **A machine that stays on.** The weekly scan and the downloads run in the background, so a NAS or home server is ideal. A laptop works, but only while it's awake.
- [ ] **A folder for downloads**, with room to grow (FLACs are 30 to 60 MB each).
- [ ] **A browser with the bookmarks bar showing**, for the Send to Trackhound button.

**Only for the features you want:**

- [ ] **Soulseek downloads: a VPN.** Pick one [gluetun supports](https://github.com/qdm12/gluetun-wiki/tree/main/setup/providers). Proton VPN (a paid plan) or Private Internet Access are best, because they forward a port and you'll find more tracks. Get the WireGuard private key from your provider's site (for Proton, make a WireGuard config with NAT-PMP port forwarding turned on). Skip this if you don't want Soulseek. There's also a [no-VPN setup](#without-a-vpn-not-recommended) that shows your home IP to other users.
- [ ] **Soulseek downloads: a Soulseek user name and password.** There's no sign-up. Make up a unique user name and password, and the account is created the first time it connects.
- [ ] **Beatport matching: a throwaway Beatport account.** Create a free account at beatport.com with a spare email. **Never use your main or Beatport Link account.** Write down its user name, because you log in with that, not the email. It's optional, but it makes downloads much more accurate: every track gets Beatport's exact version and length.
- [ ] **Skipping what you already own: the path to your music library.** Trackhound only reads it, never writes.
- [ ] **Long or private Spotify playlists: [Exportify](https://exportify.net)** to save them as a CSV. Public playlists up to 100 tracks need nothing.

Nothing else needs an account: MixesDB, 1001Tracklists and SoundCloud all work without one.

## What it does

Once a week it checks MixesDB for new sets from the DJs and genres on your watchlist, saves the tracklists, and gives you a web page to pick sets from. Tracklists from 1001Tracklists and playlists from Beatport and Spotify come in through a **Send to Trackhound** bookmark you click in your own browser, or as a playlist CSV. Picked sets can go to:

- **Soulseek** (optional): downloads through slskd behind a VPN, FLAC first, then MP3 320, then anything at 192 kbps or better, filed into one folder per set with an `.m3u8` playlist.
- **Beatport**: one exact link per track to add to your own playlists, or (experimental) a playlist built on a throwaway account.
- **CSV / text**: a Soulseek CSV (`Artist,Title,Album,Length`, what sldl and similar tools read), a full CSV, and a plain list.

Unknown tracks ("ID - ID") are shown but left out of exports.

## Install

1. Get the code and make your settings file:
   ```sh
   git clone https://github.com/Ohlmec/Trackhound.git
   cd Trackhound
   cp .env.example .env
   ```
   Windows (PowerShell): `copy .env.example .env`.
2. Edit `.env`. At minimum set `TZ` and `MUSIC_DIR`. The file explains every line.
3. Start it:
   ```sh
   docker compose up -d
   ```
   This pulls the prebuilt image (Intel/AMD or ARM, a few hundred MB). To build it yourself instead, add `--build`.
4. Open `http://localhost:8090` (or `http://<that machine's IP>:8090` from another computer).

To update later: `git pull && docker compose pull && docker compose up -d`.

If the pull says "denied" or "unauthorized", build it yourself instead: `docker compose up -d --build`.

### Platform notes

**Linux.** Set `PUID` / `PGID` to the output of `id` (usually 1000/1000) so downloaded files belong to you.

**Mac (Docker Desktop).** Paths in `.env` are normal Mac paths, e.g. `MUSIC_DIR=/Users/you/Music/Trackhound`. Docker Desktop shares `/Users` by default; folders elsewhere need adding under Settings > Resources > File sharing. Leave `PUID` / `PGID` as they are.

**Windows (Docker Desktop).** Use forward slashes in `.env`: `MUSIC_DIR=C:/Users/you/Music/Trackhound`. Leave `PUID` / `PGID` as they are. Run the commands in PowerShell from the Trackhound folder. If Windows Firewall asks, allow Docker so other devices can open the page.

**QNAP.** QTS uses port 8080, so keep `HOST_PORT=8090`. Use real paths (`/share/CACHEDEV1_DATA/...`; `/share/<name>` is a symlink). If you use SMB as admin, `PUID=0` / `PGID=100`; otherwise run `id <user>` over SSH. If gluetun can't find `/dev/net/tun`, turn on QVPN or run `modprobe tun`. You can also create the app from `docker-compose.yml` in Container Station.

**Synology.** Use Container Manager > Project, pointed at the cloned folder. Paths are `/volume1/...`. Users start at uid 1026, group `users` is 100; check with `id` over SSH. gluetun needs the tun module: `sudo insmod /lib/modules/tun.ko` (add it to a boot-up task).

**Unraid.** Use the Compose Manager plugin. Paths are `/mnt/user/...`; Unraid's usual owner is `PUID=99` / `PGID=100`.

### Password

The web UI has no login by default, which is fine on a home network. Set a password on the **Settings** page (or `UI_PASSWORD` in `.env`, which wins; any user name works) before you make the port reachable from anywhere else. Better still, reach it over a VPN like Tailscale instead of opening the port. Either way, buttons only work from Trackhound's own pages: a request that another website's page sends to it is refused, so a site you visit can't change anything.

**Settings page.** Scan schedule, MixesDB lookback, the download options (other versions, fake-quality check, tag cleanup) and the SoundCloud/YouTube fallbacks can be changed in the web UI, no restart needed. `.env` holds the defaults; a change on the page overrides it (marked "changed", with a reset link) and is kept in the database. Keys, the VPN, folders, ports and file owner stay in `.env`, since Docker reads them before the app starts; the page lists them read-only.

## Sources

**MixesDB (automatic).** The weekly scan uses MixesDB's public API: one request per watchlist entry plus one per 50 new pages, 5 seconds apart. Each watchlist entry has MixesDB categories: a DJ's name (several, comma-separated, for duos MixesDB files separately, like "Dimitri Vegas, Like Mike"), or MixesDB's closest genre. You can edit them on the Watchlist page. Names with accents are retried without them. MixesDB has no melodic techno category, so that genre only works through 1001Tracklists. MixesDB lags, so it keeps sets from the last 60 days and skips pages that don't have a tracklist yet.

**1001Tracklists (Send to Trackhound button).** Open the **Send button** page and drag the button to your bookmarks bar. Then:

- On a DJ or genre page, click it to add that page's recent sets. Their tracks show as "pending".
- On a tracklist page, click it to save the set with all its tracks.

Your browser does the reading, so 1001Tracklists just sees you browsing. The button sends to Trackhound's address, so it only works where your browser can reach it.

**Pick your services.** The **Send button** page has a checkbox per service (1001Tracklists, Beatport, Spotify). Tick the ones you use, save, and drag the rebuilt button to your bookmarks bar. Untick a service and the button ignores that site.

**Beatport playlists.** The button works on a Beatport playlist page, yours or anyone's. Let the tracks load, click it, and the playlist is saved as a set called "Beatport playlist - <name>" and queued for download. Long playlists: send each page; they add up.

**Spotify playlists and albums.** On open.spotify.com (in a browser, not the desktop app), click the button. It reads the playlist's public embed page in your browser, so no Spotify account, Premium or API key is needed. That embed lists the first 100 tracks. "Title - Extended Mix" style names are split into title and mix.

**Playlist CSV.** For longer or private playlists, export a CSV with [Exportify](https://exportify.net) and upload it on the Send button page. Any CSV with track name and artist columns works (Trackhound's own Soulseek CSV too).

**Beatport as the source of truth.** With the Beatport lookup set up (below), every Spotify or CSV track is matched on Beatport first and takes Beatport's artist, title, mix and length, as long as the length agrees with Spotify's (within 10 seconds). Soulseek then gets searched for that exact version, and files that are the wrong length get skipped. Tracks Beatport doesn't have keep Spotify's data.

## First run

1. Open **Watchlist**. It starts with four genres and the DJ Mag top 10 (or empty, with `SEED_WATCHLIST=0`). Remove what you don't want and add your own DJs and genres.
2. Hit **Scan now** on the main page. A MixesDB scan takes a couple of minutes.
3. Back on Watchlist, any entry showing **0 listed** probably has a different name on MixesDB. Fix it in that row's MixesDB box.

After that it runs on its own every `SCAN_DAY` at `SCAN_HOUR`.

## Soulseek downloads (optional)

slskd (a headless Soulseek client) runs inside a gluetun VPN container, so all Soulseek traffic goes through the VPN. Trackhound itself stays on your normal connection. Both are in `docker-compose.yml` under the `soulseek` profile, so nothing changes until you turn them on.

Setup, once:

1. Fill in the VPN lines in `.env`. For Proton: account.proton.me > VPN > WireGuard, make a config with **NAT-PMP (Port Forwarding)** on, and copy its `PrivateKey` into `WIREGUARD_PRIVATE_KEY`. Other providers: see gluetun's page for yours. If it doesn't forward ports, set `VPN_PORT_FORWARDING=off` and `VPN_PORT_FORWARD_ONLY=off`. Downloads still work, you'll just reach fewer users.
2. Fill in `GLUETUN_API_KEY` and `SLSKD_API_KEY` (`openssl rand -hex 24` for each, or any long random string), `SOULSEEK_USERNAME` / `SOULSEEK_PASSWORD` (make up new ones; Soulseek registers on first login), and `SLSKD_WEB_PASSWORD`.
3. Start everything: `docker compose --profile soulseek up -d`. Add `COMPOSE_PROFILES=soulseek` to `.env` to make that the default.
4. Check the VPN: `docker logs trackhound-gluetun` should show it connected (and a forwarded port, if your provider does that). The slskd UI is at `http://localhost:5030`.

How it works:

- Every 3 minutes Trackhound reads the VPN's forwarded port from gluetun and sets it as slskd's listen port, since the port changes now and then and slskd forgets it on restart.
- **Download picks on Soulseek** (main page) or **Download on Soulseek** (a set page) queues the tracks. Each one is searched and the best file is picked: FLAC first, MP3 320 if there's no FLAC. If no search finds either, the best file of any format at 192 kbps or better is taken (WAV/AIFF/ALAC first, then by bitrate, with AAC counted as better than MP3 at the same rate). That beats the 128-160k streams the fallbacks give. For VBR files the average counts, and a missing bitrate is worked out from size and length; if neither is known the file is skipped. `SOULSEEK_LOSSY=0` sticks to FLAC and 320. Locked files, radio edits, the wrong remix and very short files are skipped too. Users with a free slot and a short queue come first.
- The **Downloads** page shows progress. A failed transfer is retried from a different user. "Retry not found / failed" searches again later.
- Finished files are filed into one folder per set: `MUSIC_DIR/complete/<DJ> - <Set>/NN Artist - Title (Mix).flac`, in set order. A track in more than one set is hard-linked into each folder, so it takes no extra space.
- When the Beatport lookup is set up, a file more than 10 seconds off Beatport's length for that version is skipped, which catches edits that slip past the filename checks.
- Searches run as artist + title, then without the remixer, then on the title alone (two or more words). Words with an apostrophe ("Don't") are left out of the Soulseek search, since peers index them differently, but the file still has to match them, in any spelling (Don't, Dont, Don_t).
- If nothing matches exactly but another version of the same track turns up (the single or radio edit when Beatport's length is the extended mix), it's held under **Needs your OK** at the top of the Downloads page, with a count on the nav tab. You see what the set wanted next to what was found (file, format, length vs Beatport) and approve or reject, one by one or in bulk. Approve downloads it (if the Soulseek peer has gone, it searches again and takes the other version). Reject keeps it not found and lets SoundCloud/YouTube look for the exact version. Remixes and wrong parts are never offered. `ANY_VERSION=1` takes other versions without asking, `ANY_VERSION=0` never does.
- A track that isn't found says why, e.g. "48 files seen: 30 under 192k or unknown, 12 length differs from Beatport".

### Without a VPN (not recommended)

If you don't want to pay for a VPN, slskd can run on your normal connection instead:

1. In `.env`: set `COMPOSE_PROFILES=soulseek-novpn` (instead of `soulseek`), uncomment `SLSKD_URL=http://slskd-novpn:5030`, and leave the VPN lines and `GLUETUN_API_KEY` blank. Still fill in `SLSKD_API_KEY`, the Soulseek login and `SLSKD_WEB_PASSWORD`.
2. Start it: `docker compose up -d` (or `docker compose --profile soulseek-novpn up -d`).
3. Optional, for more results: on your router, forward TCP port `SLSKD_LISTEN_PORT` (50300 by default) to the machine running Trackhound. Without it downloads still work; you just can't connect to other users who also have no open port.

What you're accepting:

- **Your home IP is visible** to everyone you download from or who browses you. Rights holders can and do log IPs on peer-to-peer networks. Soulseek gets far less of this than BitTorrent, but it isn't zero, and a notice would go to your ISP account.
- **Keep sharing off** (`SLSKD_SHARED_DIR` blank). Uploading is what gets people notices; downloading-only on Soulseek rarely does.
- A router port forward opens one port on your network to slskd. slskd is maintained and only speaks the Soulseek protocol on it, but it's still an open port. Skip step 3 if that bothers you.

The VPN setup stays the recommended one; switching later is just swapping the profile back and filling in the VPN lines.

**Sharing.** By default nothing is shared back (slskd shares an empty folder). Some users won't send files to people who share nothing, so you may see more failed transfers. Setting `SLSKD_SHARED_DIR=/music/complete` shares your downloads, which fixes that, but it means you're uploading copyrighted music, and uploading is what rights holders go after. The VPN hides your home IP either way. Your call.

`SLSKD_REMOTE_CONFIGURATION=true` is set so Trackhound can change slskd's listen port. It also lets anyone with the slskd login or API key read slskd's settings, so don't expose port 5030 to the internet.

**File ownership.** slskd runs as `PUID:PGID` with umask 002, and Trackhound gives every set folder and file it creates the same owner, folders 775 and files 664, so you can rename and delete them. On every start a one-time step also fixes anything already in `MUSIC_DIR`.

## Clean tags

As each file is filed, its tags are rewritten. Comments, URLs, uploader and ripper notes, other people's ReplayGain, lyrics and ID3v1 are removed. Artist, title (with the mix), label, genre, BPM, key, release and date come from the Beatport match, or from the tracklist if there's no match. Cover art is kept only if it's at least 500x500. MP3s get ID3v2.3, which rekordbox, Serato and Traktor all read. WAV, AIFF, OGG, Opus and WMA files keep the tags they came with. `CLEAN_TAGS=0` turns this off.

## Your existing library (no double downloads)

Set `LIBRARY_DIR_1` (and `_2`, `_3`) in `.env` to folders holding music you already own; they're mounted read-only. Every audio file is indexed (tags, or the file name when untagged) on first start, weekly, and via "Rescan library" on the Downloads page. `_Serato_` and hidden folders are skipped.

Before a track is searched it's looked up there by title, artist, remixer and part number (and Beatport length, to tell an edit from the extended). If you own it as FLAC/WAV/AIFF or a real 320, it shows as **owned** and isn't downloaded. A 128k copy, a radio edit or a different remix doesn't count.

## Fake-quality check

Finished Soulseek files are decoded for a minute and their spectrum checked. Lossy encoders cut the top off with a brick wall (about 16 kHz for 128k, 19-20 kHz for 320k); real lossless runs to 21-22 kHz. A FLAC that stops below 19.5 kHz, a "320" below 18.5 kHz, or anything else below 17.5 kHz (real 192s reach about 18.5), is marked **suspect** with its cutoff. The file is still filed, and Trackhound searches once more, skipping that user. For a suspect FLAC or 320 it only looks for another FLAC or 320. A clearly better copy replaces it; otherwise the suspect one stays. Nothing is deleted for being suspect: some real masters (old disco, vinyl rips) are rolled off on purpose. `CHECK_QUALITY=0` turns it off.

## Playlists for your DJ software

Every set folder gets `<folder name>.m3u8` with its tracks in set order, using relative paths so it works from a network share too. Serato: drag it onto the crates panel. rekordbox, djay Pro, Traktor: import it as a playlist. It updates as more tracks land. Tags are written once, when a file is filed, so Trackhound never touches a file after your DJ software has stored cue points in it.

## SoundCloud fallback

Bootlegs, free remixes and promos often only exist on SoundCloud. Anything Soulseek marks "not found" is tried there once (yt-dlp, on your normal connection): the best-matching upload by title, artist/remixer and length, skipping previews, snippets, whole sets and the wrong remix. If the uploader allows downloads, you get the original file (often WAV/FLAC/MP3 320).

`SOUNDCLOUD_STREAMS=1` also saves the stream (AAC ~160 or MP3 128) when there's no download. That's against SoundCloud's terms, so it's off by default. Stream files are flagged `[SC 160k]` in the file name, with a `LOW QUALITY` comment tag and a pill on the Downloads page. `SOUNDCLOUD=0` turns the fallback off. It works without Soulseek set up.

## YouTube Music backup (off by default)

`YOUTUBE=1` adds YouTube Music as the very last resort, after Soulseek and SoundCloud. It searches YouTube Music's song results (the official "Topic" uploads), matches title, artist/remixer and length like the SoundCloud fallback does, and saves the audio stream as is (AAC, about 128 kbps). These files are always flagged `[YT 128k]`, with a `LOW QUALITY` comment tag and a pill on the Downloads page, so you know to replace them. Saving YouTube audio is against YouTube's terms, which is why it's off. YouTube sometimes blocks yt-dlp as a bot; when that happens this pass finds nothing until yt-dlp is updated (rebuild the image).

## Beatport

The **Beatport** page (from the main page for picks, or from a set page) gives a Beatport search link per track with no setup.

**Experimental: throwaway account.** Put a **throwaway** Beatport login in `BEATPORT_USERNAME` / `BEATPORT_PASSWORD` (the username, not the email; an email gets a 403). Never use your main or Beatport Link account. This uses Beatport's unofficial v4 API, the one beatport.com itself uses. There's no public developer program, so it's a grey area under Beatport's terms and can break or get the account banned, which is why it's a throwaway. With it:

- **Match on Beatport** looks every track up and lists the **exact track links** in set order, with buttons to copy them, open them, or save them as text. Open them signed in to your real account and add them to a playlist by hand.
- **Also build throwaway playlist** creates a playlist on the throwaway account (Extended Mix preferred, then Original; radio edits and other remixes skipped).
- Downloads use Beatport's track length to reject edits, and tags come from the match.

Matches are cached and lookups are spaced a second apart. The login token is saved in `data/beatport_token.json`.

## Settings (`.env`)

| Variable | Default | What it does |
| --- | --- | --- |
| `TZ` | UTC | Time zone for the schedule |
| `HOST_PORT` | 8090 | Port for the web UI |
| `UI_PASSWORD` | blank | Password for the web UI; blank = none |
| `SEED_WATCHLIST` | 1 | Load the sample watchlist into a new database; 0 = start empty |
| `SCAN_DAY` / `SCAN_HOUR` | mon / 6 | When the weekly scan runs |
| `LOOKBACK_DAYS` | 7 | Days of sets shown on the main page |
| `GENRE_CAP` | 15 | Default max new sets per genre entry per scan |
| `MIXESDB_LOOKBACK_DAYS` | 60 | Keep MixesDB sets dated within this many days |
| `MIXESDB_DELAY_SECONDS` | 5 | Gap between MixesDB API calls (their crawl-delay is 4) |
| `MUSIC_DIR` | ./music | Folder for downloads |
| `PUID` / `PGID` | 1000 / 1000 | Owner of downloaded files and set folders |
| `CLEAN_TAGS` | 1 | Rewrite tags as files are filed |
| `SOULSEEK_LOSSY` | 1 | Take any format from 192 kbps up when Soulseek has no FLAC or MP3 320 |
| `CHECK_QUALITY` | 1 | Fake-quality check |
| `LIBRARY_DIR_1..3` | unset | Music you already own, mounted read-only |
| `VPN_PROVIDER` / `VPN_TYPE` | protonvpn / wireguard | gluetun provider and protocol |
| `WIREGUARD_PRIVATE_KEY` / `WIREGUARD_ADDRESSES` | blank | WireGuard config values |
| `OPENVPN_USER` / `OPENVPN_PASSWORD` | blank | OpenVPN login, with `VPN_TYPE=openvpn` |
| `VPN_COUNTRIES` | blank | VPN server countries; blank = any |
| `VPN_PORT_FORWARDING` / `VPN_PORT_FORWARD_ONLY` | on / on | Turn both off for providers that don't forward ports |
| `SLSKD_API_KEY` | blank | Turns on Soulseek downloads; shared with the slskd container |
| `GLUETUN_API_KEY` | blank | Lets Trackhound read the forwarded port |
| `SLSKD_SEARCH_GAP` | 3 | Seconds between Soulseek searches |
| `SLSKD_URL` | http://gluetun:5030 | Where Trackhound finds slskd; `http://slskd-novpn:5030` without a VPN |
| `SLSKD_LISTEN_PORT` | 50300 | Soulseek listen port, no-VPN setup only (forward it on your router) |
| `SLSKD_SHARED_DIR` | empty folder | What's shared back to Soulseek |
| `SOUNDCLOUD` / `SOUNDCLOUD_STREAMS` | 1 / 0 | SoundCloud fallback; streams off |
| `YOUTUBE` | 0 | YouTube Music as the last backup |
| `ANY_VERSION` | ask | Other version (single/radio edit) when there's no exact match: ask, 1 = take it, 0 = never |
| `BEATPORT_USERNAME` / `BEATPORT_PASSWORD` | blank | Throwaway Beatport login (experimental) |
| `BEATPORT_CLIENT_ID` | blank | Override if the automatic lookup fails |

## Development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
DATA_DIR=./data uvicorn app.main:app --reload
```

1001Tracklists page parsing (for the Send button) lives in `app/parser.py`; `tests/fixtures` holds trimmed copies of the real pages it was written against (Dec 2026). If 1001Tracklists changes its markup, that's the file to fix.

## Use responsibly

Trackhound is a personal tool for finding the tracks in sets you like. Buy the music you play out, from Beatport, Bandcamp or the artist directly. The Soulseek, SoundCloud stream and YouTube features are off or opt-in because they can break those services' terms or copyright law where you live. Turning them on is your call and your responsibility.

MIT licensed, see [LICENSE](LICENSE).

## New sets inbox

Use **New sets → Check both sources** to look for recordings before tracklists exist.
The weekly MixesDB scan revisits pending pages within the configured lookback.
Every six hours, Trackhound reads the latest public YouTube feeds for Tomorrowland,
Ultra, Cercle, Insomniac and any extra channel IDs you add. It matches titles against
your enabled DJs and festival names locally. Dates on YouTube are upload dates.
Festival start dates activate the name filter on that day. Calendar links are for
manual research. No webhook, inbound port, media download or API key is required.

Empty and ID-only discoveries stay separate. The first identified MixesDB entry
or timestamped YouTube description line like 01:23 Artist - Title moves the set
to **This week**. Rechecks use the source's ID; different uploads may appear
separately. YouTube checks can only see entries still in the channel feed.
For a manual match, open **Find on 1001Tracklists**, send the matching page
with the bookmarklet, then dismiss the original discovery. Dismissal is permanent
for that source ID. No music is queued by discovery.
