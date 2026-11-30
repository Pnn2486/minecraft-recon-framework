# Changelog

All notable changes are listed here, newest first. Version numbers go major.minor.patch, so 1.2.0 comes after 1.1.0.

## 1.2.0 - unreleased

### Added
- Local web interface (`recon-gui`) for server status, server details, the RCON console and the test player, with saved server tiles
- Chat decoding for the test player: player, system and disguised chat, including the text format of 1.20.3 and newer
- Session diagnostics report for the test player (`--diagnostics`)
- `recon-afk`, a live table of which players only click by machine (AFK bots, bell ringers, lever timers):
  - reads a log of player actions, one JSON object per line, because only the server sees what players send
  - scores how regular the gaps between clicks are, counted in whole ticks, plus how much the player looks around
  - `--follow` for a live view, `--json` for scripts, `--demo` to try it with invented players
  - the window and every other limit are in the `[afk]` section of `settings.ini`
  - a second with 20 or more clicks only counts after 30 such seconds (`peak_cps`, `peak_seconds`), so short bursts and fast players are not flagged
  - safeguards: a steady rhythm is not called a macro when the clicks are too fast to tell from a quick hand, when the player also looks around, or does 4 or more different kinds of things (`varied_kinds`)
  - a list of known actions (`--actions`): clicks, bells, levers, buttons, hotbar, inventory, chat and more, and things that are ignored because they happen without the player (keep-alives, vehicles, being pushed by water)
  - `--ignore NAME` leaves a player out, for example a staff member
  - optional kick, off by default: `--kick dry-run` only logs what it would do, `--kick live` kicks through RCON
    - only for 70 or more clicks a second for 30 seconds, then a further minute as a likely macro
    - never kicks ignored players, odd names or more than 3 players a minute, and every action is written to a log
- Ready-made read-only RCON command sets (`--preset`), and several commands on one connection
- Optional `settings.ini` with 46 settings, and `--config` to pick another file
- Launchers for Windows, macOS and Linux in the `launchers` folder, with `boot.py` checking the system and the Python version
- `SECURITY.md`, this changelog and issue and pull request templates
- Tests on more systems: Ubuntu 22.04 and 24.04, Windows 2022, 2025 and 11 ARM, macOS 15, 26 and Intel, ARM Linux, and 25 Linux distribution containers

### Changed
- README rewritten with numbered sections, install steps for every system and a table of settings
- Packet inspector moved from `tools/` to `scripts/`, launchers moved from the main folder to `launchers/`
- Development status in `pyproject.toml` is now Beta
- Web page (the local `recon-gui` page) got a cleaner, flatter look:
  - removed the green glow at the top of the page and the colourful gradients on the server icons
  - the big button at the bottom right that runs the chosen tool (for example "Check status") is now a plain flat green instead of a glossy one
  - fewer shadows and less rounded corners
  - green is only used for server status and that main button
  - the logo at the top left is now the same as the browser tab icon
  - headings, labels and buttons use the Inter font, while server addresses and the console keep a typewriter-style font
  - numbers in the results (players, response time) use equal-width digits so they don't shift around
- The Inter font (regular and semibold, only Latin and Vietnamese letters, about 80 KB) is included in the project together with its license, so the page doesn't load anything from the internet. The page's security rules now allow fonts from the page itself

### Fixed
- The Mac and Linux launchers and the two scripts are now stored as runnable files, so a double-click works after a clone or a ZIP download
- A server can no longer make the client read or unpack an unlimited amount of data, packets over 8 MiB are refused
- A status reply that is not a JSON object no longer crashes the client
- An RCON password or command that starts with a dash now works in the web interface
- On Windows the web interface no longer shares its port with another program, and silent connections are dropped after 15 seconds
- Static file serving in the web interface only uses a fixed list of paths

## 1.1.0

### Added
- Protocol version detection from the server (`--protocol-version auto`), now the default
- Minecraft version names in the output and in errors, and `--list-versions` to see every known version
- Python 3.13, 3.14 and 3.15 in the test matrix
- A GitHub workflow that builds the package and makes a release when a version tag is pushed
- Text component conversion for server messages

### Included from the start
- Server list ping with a latency check, GameSpy4 query over UDP, Source RCON and a headless test player for offline-mode servers

