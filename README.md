# plexamp-tui

**A Plexamp-style music player and remote for the terminal.** Browse your Plex library, follow synced lyrics, edit the queue, and play right in the terminal, or drive Plexamp on your phone, desktop or headless box from it. The command is `tamp`.

> [!NOTE]
> **Work in progress: a proof of concept.** It's what I use every day, but it's young. Expect rough edges, and please open an issue when something breaks.

> [!WARNING]
> **AI-assisted.** Most of the code was written by an AI assistant (Claude), with me steering, testing on my own setup and reviewing every change. It has an automated test suite and has been through security-minded reviews (see [How it works](#how-it-works)), but it hasn't had the scrutiny a hand-written project gets. The code is small and readable; please read it before trusting it. tamp is not affiliated with or endorsed by Plex.

![Three tamp windows: Tame Impala's Currents in front, The Weeknd and Kid Cudi behind it, each in the colours of its album art](docs/screenshots/tamp.png)

## Why

I spend my working day in a terminal and like to stay in flow there. I usually listen with AirPods connected to my iPhone, with Plexamp doing the playing. tamp lets me run that phone from the terminal I'm already in. I get a good-looking controller with synced lyrics, the real queue and all the usual comforts of a music player, without picking up the phone. When I'm at my desk without the phone, it plays right in the terminal instead.

## Features

**Remote control** (`o`, "Play on")
- Control Plexamp on your phone, desktop or headless box: play, pause, skip, seek, volume, and queue anything.
- It shows that device's *real* queue, the one you started on the phone, and keeps the lyrics in time. You can add to that queue and jump around in it.
- From anywhere, not just on the same Wi-Fi: your phone on cellular, or tamp in an SSH session at work. A few things need the same network: see [what works where](#what-works-where).
- tamp is a player too: Plexamp on your phone, or tamp on another computer, can control it the same way.
- When a player can't be controlled, tamp still follows along: now playing, art and lyrics.

**Plays here too**
- Gapless playback through [mpv](https://mpv.io), with loudness leveling from Plex's own sonic analysis (mpv 0.38 or newer).
- Plays are reported to Plex, so history, play counts and "recently played" stay right everywhere.

**Lyrics**
- Synced lyrics beside the music, full size (`L`), or in a full-screen player with big art (`F`).
- Lyrics in the middle with the queue beside them, or the other way round: `x` swaps them, `l` picks what the side panel shows. Both work in the full-screen player too.
- Click a song in the queue beside the lyrics to play it. In the full-screen player, `↑` `↓` and `enter` work too.
- Drag the line beside the panel (or press `<` `>`) to make it bigger or smaller. tamp remembers it.
- The line being sung is highlighted. Click any line to jump there.
- Word by word, when the song has a `.lrc` file next to it with a time for every word (enhanced LRC, `<00:12.34>`).

**Library**
- Home from your server's hubs: your mixes, recently played, recently added, stations and playlists.
- Artists (popular tracks, albums, singles, similar artists), albums, playlists, stations and liked tracks.
- Search as you type (`/`).
- Radio from anything (`r`).

**Queue, like Plexamp's**
- *Play next*, *Add to Up Next* and *Play last*; the queue shows Played, Now playing, Up next and the rest.
- Reorder by dragging, or with `J`/`K` (shift+↑↓). `N` and `a` move a track to the front or end of Up Next.
- Shuffle, repeat, remove, and save the queue as a playlist. It survives restarts.

**Themes** (`T`)
- *auto*: colours taken from the playing album's art, and your terminal's own colours when nothing plays.
- Built in: Monokai Pro, Catppuccin (Mocha, Latte), Dracula, Solarized (dark, light), Gruvbox, Nord, Tokyo Night, Rosé Pine, and *terminal*. It previews live as you move through the list.
- [Make your own](#themes) in a few lines of TOML.

**Comfortable**
- Right-click (or `m`) any row for everything you can do with it.
- Mouse throughout: click, double-click to play, drag the progress bar to seek, drag rows in the queue.
- Vim keys, a searchable help screen (`?`), track info (`i`), a sleep timer (`z`) and liking (`f`).
- New music on the server? `Ctrl+S` has it rescan the library, and Home refreshes once it has.
- Sign in with a link (`o` opens it, `c` copies it), a QR code, or a code at plex.tv/link. Plex Home users with PINs work.
- `tamp status` for your tmux bar.

## Screenshots

My real library, on my iPhone and on my Mac.

**Your phone, from the terminal.** Its real queue and what it's playing, with the words lit as they're sung.

![An iPhone's queue in tamp, with The Weeknd's Save Your Tears playing, and the same song in the full-screen player](docs/screenshots/phone.png)

**Lyrics and the queue, where you want them.** Lyrics in the middle with the queue beside them (`x` swaps them), or the full-screen player (`F`) with the queue under the song. Click a song to jump to it.

![Blinding Lights with its lyrics in the middle and the queue on the right; Arctic Monkeys in the full-screen player with a song picked in the queue](docs/screenshots/layouts.png)

**Colours from the album.** The *auto* theme follows whatever is playing.

![The full-screen player in the colours of four albums: Weezer, Kid Cudi, Tame Impala and The Weeknd](docs/screenshots/album-colours.png)

**Or pick a theme** (`T`), previewed as you move through the list.

![One screen in four themes: Catppuccin Latte, Solarized Dark, Tokyo Night and Gruvbox](docs/screenshots/four-themes.png)

**Your library.** Home from your server's hubs, artist pages, and Up Next like Plexamp's.

![The home page, Dominic Fike's artist page, and a queue with White Town and SZA in Up Next after Kid Cudi](docs/screenshots/library.png)

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/signin.png" alt="The sign-in screen with a link, a QR code and a plex.tv/link code"><br>Sign in with a link, a QR code or a code</td>
    <td width="50%"><img src="docs/screenshots/keys.png" alt="The searchable help screen"><br><code>?</code>: every key and mouse action, searchable</td>
  </tr>
</table>

## Install

tamp runs on macOS and Linux. You need a Plex Media Server with a music library, Python 3.11+, [uv](https://docs.astral.sh/uv/) and mpv 0.35 or newer. Loudness leveling needs mpv 0.38; with an older one (Ubuntu 24.04 ships 0.37, Debian 12 ships 0.35) tamp plays without it and says so.
- macOS: `brew install mpv`
- Debian / Ubuntu: `sudo apt install mpv`
- Fedora: `sudo dnf install mpv`
- Arch: `sudo pacman -S mpv`

```sh
uv tool install git+https://github.com/samayc16/plexamp-tui
tamp
```

tamp tells you when a newer release is out: see [Updating](#updating). Every version is on the [Releases](https://github.com/samayc16/plexamp-tui/releases) page, and the `edge` release is the latest commit that passed every test.

Lyrics, sonic radio and similar artists come from your server's Plex Pass features (as they do in Plexamp). Without them, tamp still browses, plays and remote-controls; those parts just stay empty.

**Signing in:** press `o` to open the Plex sign-in page or `c` to copy the link, scan the QR code with your phone, or enter the four-letter code at plex.tv/link. Then pick a Plex Home user (with their PIN if they have one), a server and a music library. `tamp logout` forgets it all.

## Updating

When a newer release is out, tamp says so, once per version: *plexamp-tui 0.4.0 is out (you have 0.3.1). Press U to update.* `U` installs it in the background; restart tamp to use it. If you installed tamp with pipx or pip, the notice gives the command to run instead.

From the shell:

```sh
tamp update              # check now and install a newer release
tamp update --check      # just say: exit 0 when up to date, 10 when a newer release is out
tamp update --to v0.1.0  # install that release, older or newer: how you roll back
```

`tamp update` runs this, which you can also run yourself to install or pin a specific release:

```sh
uv tool install --upgrade https://github.com/samayc16/plexamp-tui/releases/download/v0.3.1/plexamp_tui-0.3.1-py3-none-any.whl
```

The same command installs fresh, keeps that release if it's already there, and replaces any other version, older or newer, whether it came from git or another wheel. The wheel needs no git; the tag works too, with git: `uv tool install --upgrade git+https://github.com/samayc16/plexamp-tui@v0.3.1`. Only numbered releases are offered, never `edge`.

**What the check sends:** one anonymous GET to `https://api.github.com/repos/samayc16/plexamp-tui/releases/latest`, at most once a day, with `plexamp-tui/<version>` as the User-Agent and nothing else: no token, no cookie, nothing about you or your library (GitHub sees your IP address, as with any request). If the API won't answer (it allows 60 requests an hour per address, which an office shares), tamp looks at where `https://github.com/samayc16/plexamp-tui/releases/latest` leads instead. It runs in the background, so startup never waits, and never in `--demo`, `tamp status` or the other small commands. Turn it off with `"check_updates": false` in config.json or `TAMP_NO_UPDATE_CHECK=1`; `tamp update` still checks when you run it.

A dev install (editable, such as `uv tool install --editable .`, or run from a checkout) is never prompted or updated: update it with git.

**Old and new versions get along:** each one reads the files the other wrote (config.json, the queue, the status file, the caches), ignores what it doesn't know, and keeps another version's settings when it saves. Rolling back and forward again loses nothing.

## Remote control

Press `o` to choose where music plays. tamp finds players three ways: Plexamp on this computer, players registered on your Plex account, and players answering Plex's discovery broadcast on your network. It talks to them with the same remote-control protocol (Plex Companion) that Plexamp uses between its own devices.

| player | control from tamp | needs |
|---|---|---|
| **Plexamp on an iPhone** | full while Plexamp is alive (it is while it's playing) | same Wi-Fi, and Plexamp allowed *Local Network* access in iOS Settings |
| **Plexamp on Android** | full while the app is running | same network |
| **Plexamp on a Mac / PC** | full | same network, and *Remote Control* turned on in Plexamp's settings |
| **Plexamp headless / Caldera** | full | same network |
| **any of these, on another network** | most of it: see below | the app playing on it |
| **tamp on another computer** | full, from anywhere | tamp running there |

### What works where

Plexamp on your phone, controlled from tamp:

| | same network | another network |
|---|:---:|:---:|
| see what's playing, with art and lyrics in time | ✅ | ✅ |
| play, pause, next, previous | ✅ | ✅ |
| see its real queue | ✅ | ✅ |
| *Play next* and *Add to Up Next* | ✅ | ✅ |
| jump to any song in its queue | ✅ | ✅ |
| play something new | ✅ | ✅ while a song is playing; takes about 3 seconds |
| move within a song | ✅ | ❌ only back to its start |
| volume | ✅ | ❌ |
| repeat | ✅ | ❌ |
| *Play last*, and moving, removing, shuffling or clearing its queue | ❌ not yet | ❌ not yet |

"Another network" is your phone on cellular, or tamp on a computer at work. It needs no VPN or port forwarding, but three things have to be true:
- **Plexamp is open and playing**, or was a moment ago. iOS puts it to sleep when it isn't.
- **Your phone reaches your Plex server.** If music won't play on that Wi-Fi without a VPN, tamp can't start any there either. (My office Wi-Fi is like that: with Tailscale on the phone, it works.)
- **Both reach plex.tv.**

The ❌ in the right column are Plex's limits: plex.tv passes on only the name of a command, not the details. Between two tamps, everything works from anywhere.

**How it reaches another network:** tamp sends each command to plex.tv, which hands it to the player over Plex's cloud. This is how Plexamp's own remote control reaches a device away from home. It works wherever both can reach plex.tv: your phone on cellular, an SSH session at work, no VPN or port forwarding. tamp uses it only when it can't reach the player directly, because directly the player answers back with its own queue. Through plex.tv nothing answers back, so what it plays comes from your server (as in follow mode), and so does its queue: Plexamp keeps that on the server, where tamp finds it by the track it's at. Adding to it changes it on the server and tells the player to reload it.

Plexamp takes only the name of a command that comes this way and drops the rest, such as which song. So to play something, tamp puts it next in the player's queue on the server, has the player reload the queue and skips to it. That's why it needs a song playing first, and why a song you jump to moves up to where you are. Two things have no such way round: the volume, and moving within a song (only back to its start). Use the player itself for those, or be on its network. Another tamp takes everything; its volume can't be read from afar, so the first `+` or `-` asks for a level, and later ones step from there.

**Follow mode:** when a player can't be controlled, tamp still shows what it's playing. Every Plex player reports its playback to your server, so tamp reads that and keeps the lyrics in time.

**Controlling this tamp from elsewhere:** while tamp runs, it's registered on plex.tv as a player and listens for commands the same way. So Plexamp on your phone, or tamp in a terminal on another machine, can play, pause, skip, seek and start music on it from anywhere, while it plays here (not while it's playing on another device itself). It accepts player commands only, and music from your own server only. A command can't point it at another address or hand it a token. Turn it off with `"remote_control": false` in the config, or for one session with `tamp --private`.

**The player's queue:** tamp shows it as it is, adds to it (*Play next*, *Add to Up Next*) and jumps to any track in it without replacing it. Moving, removing or shuffling its tracks, clearing it and *Play last* aren't available on a remote player yet; tamp says so instead of changing only its own copy.

## Themes

Press `T` to pick one; it's remembered. To make your own, add `~/.config/tamp/themes/<name>.toml`. Start from a built-in, then change any of its colours:

```toml
extends = "nord"
accent = "#ff79c6"     # artists, titles, borders
highlight = "#f1fa8c"  # the sung lyric line, key hints
```

The colours you can set: `bg`, `panel`, `overlay`, `line`, `select`, `hover`, `fg`, `dim`, `accent`, `playing`, `highlight`, `album`, `extra` and `warm`. Each takes `#rrggbb` or a terminal colour name like `bright_blue`.

## Configuration

`~/.config/tamp/config.json` holds your sign-in and choices, and only you can read it. Besides the theme, four settings are worth knowing:
- `"mpv_args": ["--audio-device=coreaudio/AppleUSBAudioEngine:…"]`: extra mpv options for local playback, such as which audio device to use (`mpv --audio-device=help` lists them).
- `"loudness_leveling": false`: turn leveling off (or press `v`).
- `"check_updates": false`: never ask GitHub for a newer release (see [Updating](#updating)).
- `"remote_control": false`: don't let other devices control this tamp (see [Remote control](#remote-control)).

## Use it from tmux

![nvim in tmux, with the song playing on my phone in the tmux status bar](docs/screenshots/tmux.png)

What's playing, wherever it plays, in your status bar, plus Option/Alt keys that work from any pane:

```tmux
set -g status-right '#(tamp status --tmux --width 40)  %H:%M'

# Alt+p play/pause, Alt+n next (no prefix); quietly nothing when tamp isn't running
bind -n M-p run-shell -b 'tamp toggle >/dev/null 2>&1; true'
bind -n M-n run-shell -b 'tamp next >/dev/null 2>&1; true'
```

On macOS, Option has to act as Alt in your terminal: `macos_option_as_alt yes` in kitty, *Use Option as Meta key* in iTerm2 or Terminal, `macos-option-as-alt = true` in Ghostty. Reload with `tmux source-file ~/.tmux.conf`.

`tamp toggle`, `next`, `prev` and `stop` control the running tamp from anywhere, including when it's driving your phone.

## Roadmap

Ideas, roughly in order. Issues and PRs are very welcome.
- **Real album art** where the terminal can show images (the Kitty graphics protocol, iTerm2, Sixel). The pixel-art look stays as an option, because it's charming.
- **A Rust rewrite** (ratatui and mpv), now that the features have settled. This Python version is the proof of concept.
- **More of Plexamp:** crossfade and sweet fades, DJ modes, a guest/party queue, an equalizer.
- **Packaging:** Homebrew and the AUR.

## How it works

| module | job |
|---|---|
| `plex.py` | plex.tv sign-in (two PINs: browser link and plex.tv/link code), Home users, servers, player discovery |
| `library.py` | browsing, hubs, search, radio, lyrics, art, ratings and play reports, via [python-plexapi](https://github.com/pushingkarmaorg/python-plexapi) |
| `mpv.py`, `output.py` | local playback through one mpv over JSON IPC, whose playlist holds the current and next track (gapless); remote players through `companion.py` (directly, or through plex.tv's relay off their network), with your server as the fallback |
| `remote.py` | this tamp as a player: registered on plex.tv, listening on Plex's cloud for commands, each one checked before it reaches the Player |
| `player.py`, `queue.py` | the queue as an immutable value, transport, play reporting, the status file for tmux |
| `ui/` | the [Textual](https://textual.textualize.io) app: browser, menus, now playing, full-screen player, themes, help |
| `update.py`, `install.py` | the daily check for a newer release, and installing one with uv |

**Your Plex token:**
- It's stored in `~/.config/tamp/config.json`, readable only by you.
- It goes to plex.tv, to your Plex server, and to a player you control, always as a header: never in a URL or on a command line (mpv gets it over its control socket). Error messages have it taken out before they're shown.
- A player is first asked who it is without the token. The token follows only if it answers as the device you picked, at an address plex.tv lists for that device (or Plexamp on this computer), and only if that address is this computer or on a network it's directly attached to (the same /24, or /64 for IPv6). Away from home, whatever sits at your phone's home address gets nothing unless it's on the network you're attached to and answers with your phone's own identifier.
- A player found only by the LAN broadcast (GDM) counts as listed only if plex.tv lists that same IP for it: anything on the network can answer the broadcast in another device's name.
- Anywhere else tamp controls the player without the token, which some players refuse.
- The one token in a URL: a player that can't take a queue the current way (some TVs, such as a SHIELD) gets the older `playMedia` command, whose protocol carries a token for your server in its query string. tamp sends a short-lived one made for that, as Plex's own apps do, never yours, and only to a player that may have the token.
- Reading or adding to another player's queue never takes it over from that player.

**Testing:**
- Unit and UI tests cover the queue and Up Next, lyrics, themes, the search and drag behaviour, playback (with a real mpv, including the gapless hand-offs) and the remote-control protocol (against a stub player).
- They run on Ubuntu (the latest, and 24.04 for its older mpv) and macOS for every push to `main` and every pull request. A release needs the Ubuntu ones, run on the very wheel it publishes too.
- Day to day it's used on macOS with a Plex server and Plexamp on an iPhone. Linux should work the same (it's Python and mpv), and reports are welcome.

## Contributing

Issues, ideas and pull requests are all welcome. Please be kind: this started as a tool for my own setup, and I'm sharing it in case it helps yours.

Not to be confused with [spiercey/plexamp-tui](https://github.com/spiercey/plexamp-tui), a separate project in Go: a lightweight controller for headless Plexamp.

## Development

```sh
uv venv && uv pip install -e '.[test]'
.venv/bin/pytest
.venv/bin/tamp --demo   # an invented offline library, for working on the UI without a server
```

MIT licensed.
