# Changelog

## 7.56.0

Claude Desktop in the AI catalog:

- **[99]** now lists **Claude Desktop** (the GUI chat app) separately from **Claude Code** (the `claude` terminal agent).
- Installs Anthropic's official Linux `.deb` from `downloads.claude.ai` on Ubuntu/Zorin/Mint/Debian.

## 7.55.0

AI coding CLIs install without Node.js or the AI:

- **Claude Code** uses Anthropic's native installer (`claude.ai/install.sh`) — command is `claude`, not `claude-code`.
- **Codex CLI** and **Copilot CLI** use their official standalone installers (no npm required).
- **Gemini CLI** installs Node/npm if needed, then a **user-level** npm global (no `sudo npm`).
- Health check ignores AppImage mounts (`/tmp/.mount_*`) that always look 100% full.

## 7.54.0

[13] Upgrade OS — Ubuntu LTS already current:

- On LTS, `do-release-upgrade` says there is no development version of an LTS (next LTS not out yet) instead of “No new release found”.
- [13] now treats that as already current, skips the MAJOR-upgrade scare, and no longer reports exit code 256 as a failed OS upgrade.
- Everyday patches stay on [12] Check for Updates.

## 7.53.0

Insights default ON (opt-out):

- Anonymous scrubbed crash / playbook reports are **ON by default** so common failures can feed the next release faster.
- One-time first-run notice (and one notice for existing installs); turn off anytime in Settings → `[10]`.
- Explicit OFF is still respected. PRIVACY.md updated to match.

## 7.52.0

TuxGenie Insights — opt-in feedback loop into the next release:

- Settings `[10]` toggles **Insights** (default OFF). Same consent also gates crash reporting.
- On playbook leftover, crisis leftover, or apt archive `fetch` failure, TuxGenie offers a one-time opt-in and queues a scrubbed report.
- Dual channel: local queue under `~/.local/share/tuxgenie/insights/` + private GitHub Issues (`insight` label) when a write-only token is configured.
- Developer pre-release brief: `tuxgenie --insights-digest` ranks open Insights by kind/fix-class.
- `.deb` build can inject `/usr/share/tuxgenie/insights_token` from `TUXGENIE_INSIGHTS_TOKEN` (release secret); without it, queue-only still works.
- PRIVACY.md updated for the dual channel; scrubber also redacts GitHub PATs and hostname.

## 7.51.0

[12] Check for Updates — recover from apt archive 404s:

- After a successful `apt-get update`, mirrors sometimes advertise a `.deb` that is already gone (classic 404 on security.ubuntu.com).
- TuxGenie now refreshes indexes and retries once with `--fix-missing`, preferring IPv4 when the failure showed an IPv6 address.
- Clearer message than "still pending" when the mirror race persists.

## 7.50.0
## 7.50.0

Closed-loop Linux fixer architecture (Waves 1–5):

- **Outcome ontology** — success is user-visible state (nvidia: HW GL via glxinfo / Nouveau, not nvidia-smi alone).
- **Strategy graph** — ranked NVIDIA strategies with a 72h circuit breaker so losing branches cannot loop forever.
- **Re-probe** — mid-plan outcome checks; multi-round crisis runner rebuilds after a failed strategy.
- **Reboot phase** — `pending_verify` across sessions; auto-check on start / Drivers.
- **Fresh AI handoff** — re-collect + “strategies already tried” before fix_engine (no stale scan).

## 7.42.0
## 7.42.0

Drivers: GT 710 / Kepler on Zorin 7.x — learn ChatGPT's winning path:

- When `nvidia-dkms-470` fails to build (or desktop is on llvmpipe), **stop reinstalling 470**.
- Purge the broken 470 stack, clear `blacklist nouveau`, reinstall Mesa Nouveau, refresh initramfs.
- Still never install 535/550 on GT 710. Nouveau with HW GL (NV106) is success.

## 7.41.0

Light-panel Quick Actions no longer look blank on Zorin after WebKit fallback:

- Zorin / Adwaita-dark themes paint button *labels* near-white; we force light card backgrounds, so tiles showed as empty rounded boxes.
- CSS now sets `button.tg-tile label` / `button.tg-ask label` colors at USER priority (beats the desktop theme).
- Tile title/tip use explicit Pango `foreground=` (same approach as Disk/PC meters, which already worked).

## 7.40.0

Left panel Quick Actions no longer clip on Zorin (40% deck):

- CSS Grid used plain `1fr 1fr`, which keeps a min-content floor and sliced the left tile column off-screen in the narrow control deck.
- Columns are now `minmax(0, 1fr)`; single-column kicks in at ≤560px (typical 40% of a 1280 window).
- Light GTK deck uses one FlowBox column so tiles stay fully visible.

## 7.39.0


Drivers: honest NVIDIA repair for Zorin / Ubuntu (incl. GT 710 / Kepler):

- Detect half-configured `nvidia-dkms*` packages that block apt and leave Electron apps on soft GL (blank buttons).
- **Legacy GPUs (GeForce GT 710 / GK208 / only-470 recommended):** keep proprietary **470** — install kernel headers, reinstall/rebuild `nvidia-dkms-470`, explain Nouveau/older-kernel fallback. Never install 535/550 (unsupported). Additional Drivers already selecting 470 is correct.
- **Modern GPUs:** purge broken packages, then `ubuntu-drivers autoinstall` (or 535/550).
- Software GL (llvmpipe) still counts as not-OK even if `nvidia-smi` prints a banner.

## 7.38.0

Honest app uninstall when apt is blocked by broken NVIDIA DKMS:

- After Remove Apps / `remove-app`, judge success by whether the package is **gone** — not by apt's exit code alone.
- Apt often exits 100 after a successful purge while configuring unrelated half-broken packages (`nvidia-dkms-470` on Zorin/Ubuntu kernels). That used to show "Couldn't remove …" even when the app was already gone.
- When that happens: confirm the app was removed, list the broken packages, and point to `drivers` / "fix broken nvidia packages".

## 7.37.0

World-class Wave 1 (fixer trust — no offline AI push):

- **Open system terminal** escape hatch (`term` / Home tile) for vim, htop, nmtui — TuxGenie stays a fixer, not a shell.
- Interactive apps (`vim`, `htop`, …) offer to launch that system terminal instead of a dead end.
- **Pre-fix config snapshot** offer before Drivers, Updates, and OS upgrade (skip with Enter).
- **Did that fix it?** after crisis playbooks — yes stops AI burn; no escalates.
- Soft-GL follow-up after Drivers (reboot → verify).
- When free cloud AI is exhausted: steer to another free **cloud** key — explicitly not local/offline models (too slow/imprecise for repair).

Deferred (by product choice): offline-first / Ollama wizard until local AI quality catches up.

## 7.36.0

Always start the graphical left panel — even in a crisis:

- Desktop launcher no longer skips `tuxgenie-app` when free RAM is &lt;512 MB.
- Under low RAM it forces the light deck (`TUXGENIE_LITE` + `TUXGENIE_LIGHT_DECK`) so the Fix / Drivers / Install tiles still appear.
- Soft GL / missing drivers already prefer the light panel (7.34+); together this keeps TuxGenie usable when the PC is broken — the reason people open it.

## 7.35.0

Light panel chrome — no more dark tab / Ask strip:

- Force notebook tabs (Home / Apps / AI) and text entries to the same light teal surface as the rest of the left panel.
- Ask button uses brand teal (`tg-ask`) instead of theme-dark charcoal.
- Fixes the ugly dark band on Zorin/Ubuntu when the desktop theme paints GTK widgets dark.

## 7.34.0

Light-panel pulse meters after WebKit blank fallback:

- When WebKit paints blank (common on software GL) and swaps to the button panel, **arm This PC meters** — Disk/PC no longer stay on `—`.
- Prefer the light deck up front when software rendering is detected (skip the blank WebKit flash).
- Soft-GL note points at Drivers / NVIDIA.

## 7.33.0

Unified Shell pulse dials no longer stick on `—` under software rendering:

- Python pushes CPU/RAM/Disk/PC stats when WebKit finishes loading (and on a timer) — no longer depends only on the JS→Python bridge.
- Prefer `evaluate_javascript` for deck updates (more reliable on WebKit2GTK 4.1 + llvmpipe).
- Detect GNOME “Software Rendering” (llvmpipe/softpipe/…) and show a Drivers banner; PC dial opens `drivers`.
- Fits Zorin/Ubuntu boxes with discrete GPUs but no drivers (e.g. i5-12400F + NVIDIA).

## 7.32.0

Lightweight recovery mode (TuxGenie stays usable when the PC is already low on RAM):

- Key off **MemAvailable**, not only total RAM — a stressed 16 GB box goes light too.
- Skip WebKit import, icon prefetch, fingerprint probes, and weekly digest under pressure.
- Smaller VTE scrollback + slower meters; critical free RAM (&lt;512 MB) opens plain terminal CLI (skips GTK/Tk).
- Force anytime with `TUXGENIE_LITE=1`.

## 7.31.0

Startup command prompt appears immediately:

- Fix the blank/`[]` wait that needed a wasted Enter before `~> ❯` showed.
- Leading newlines print separately; readline owns the real prompt so XFCE/VTE keep it visible.

## 7.30.0

Installed apps show real icons (same as Browse):

- Match apt/snap/flatpak targets to the App Store icon cache when possible.
- Fall back to GTK theme names and `.desktop` icons (Mint XFCE friendly).
- Browse and Installed rows share the same icon loader.

## 7.29.0

Light panel Apps tab — installed apps + uninstall:

- **Browse / Installed** toggle on the Apps tab.
- Installed list scans apt/snap/flatpak user apps; **Remove** feeds `remove-app` (yes/no in the live terminal).
- Refresh button re-scans; opening the Apps tab updates the list.

## 7.28.0

Light panel App Store restored (≤8 GB PCs):

- **Home / Apps / AI tools** tabs on the light GTK deck — browse and Install without WebKit.
- App Store sits in Start here and opens the Apps tab (Install still confirms in the live terminal).
- Banner now says to use the Apps tab instead of “type apps”.

## 7.27.0

Light panel polish on ≤8 GB PCs (Mint XFCE):

- Short quiet banner under the brand (no wall of WebKit instructions).
- Usage meters sit right under the title.
- Tile icons try several Mint-friendly theme names, then a visible glyph fallback so icons do not vanish on XFCE.

## 7.26.0

Light control panel (≤8 GB RAM) restores what 7.25.0 dropped:

- Live **This PC** strip — CPU, Memory, Disk, and PC cards that refresh and open health/disk/hardware.
- Themed **icons** on every quick-action tile (Wi-Fi, Sound, Apps, …).
- Shorter low-RAM note. App Store remains in the terminal (`apps`); set `TUXGENIE_FORCE_WEBKIT=1` for the full WebKit panel.

## 7.25.0

tuxgenie-app memory on small PCs (≤8 GB RAM, e.g. Mint XFCE):

- Skip WebKitGTK on machines under 8 GB RAM and use the light GTK control panel instead. WebKit was measured at ~3.5 GB RSS alone on a 5.7 GB PC. Set `TUXGENIE_FORCE_WEBKIT=1` to force the modern panel.
- Cap VTE scrollback at 5000 lines (was unlimited).
- App Store icons use `file://` paths (not base64 data URIs), prefer Flathub 64×64, and refuse icons larger than 48 KB.
- Home pulse slows down; the mem widget reports TuxGenie's own RSS when it is large.

## 7.24.0

API key paste and terminal copy/paste:

- Pasting a Gemini (or other) API key shows stars as characters arrive, so clipboard paste is visibly working. Press Enter to save.
- Bracketed-paste markers from VTE/gnome-terminal are stripped so keys are no longer rejected as “doesn’t look like a Gemini key”.
- In `tuxgenie-app`, select text then Ctrl+C (or Ctrl+Shift+C) to copy; Ctrl+V / Ctrl+Shift+V or right-click to paste. The live-terminal header reminds you.

## 7.23.0

Linux Mint, including Mint XFCE on small PCs (6 GB thin clients such as the HP t640):

- Mint keeps Firefox and Thunderbird as debs. TuxGenie no longer installs the Ubuntu snap for those apps on Linux Mint.
- Every Mint edition (Cinnamon, MATE, and XFCE) gets Update Manager (`mintupdate`). XFCE and MATE also open their appearance settings. This follows the distro, not one PC.
- Codecs on Mint use `mint-meta-codecs` from the flavour, not Ubuntu's `ubuntu-restricted-extras`.
- Held updates on Mint point at Update Manager before offering `apt full-upgrade`.
- PCs under 8 GB of RAM with swap already in use get zram, not a swappiness of 10 (that freezes small desktops). Larger PCs still get swappiness 10.
- AMD graphics already on `amdgpu` are reported as the right driver. An AnyDesk apt line that is still `http://` can be switched to `https://`.

## 7.22.1

Follow-ups left open after the 7.22.0 Ubuntu release:

- **BUG-16:** Plain-English installs and playbook phrases (`install vlc`, `wifi not working`, `no sound`) route to the catalog / built-in fix flows first. The AI is only used when nothing matches.
- **BUG-17:** Memory hints / recall match only the saved problem text (never command steps) and need a real overlap, so unrelated past sessions are not offered as “you had this before”.
- **BUG-18:** `q` exits cleanly from Undo; typos like `updtes` suggest the closest menu keyword; empty catalog searches stay empty with a hint; pulse labels say “% used”; Smart routing is marked N/A for Gemini and other single-model providers; org/account IDs are scrubbed from error text; ~20 KB pastes are clamped; sudo passwords must pass `sudo -v` before any privileged step.

## 7.22.0

Ubuntu and Ubuntu-based desktops (Ubuntu 24.04 noble, Zorin OS, Linux Mint, Pop!_OS), from the 7.21.0 recheck:

- State-changing commands need an explicit yes, including ones the user types. `sysctl k=v`, `git -c core.sshCommand`, `pip config set`, `nmcli connection reload`, `apt-cache clean`, and `find -fls` are no longer treated as read-only.
- Destructive forms are blocked: `eval`, `base64|sh`, Python/Perl `rmtree` of `/`, `xargs rm -rf`, `rm -rf /home/<user>`, moving `/etc`, overwriting fstab, sysrq, `grub-install`, `crontab -r`, and purging the kernel, sudo, or python3.
- API keys are read with `getpass` (not echoed). Session logs are redacted and saved mode 0600, including UUID-style keys.
- Apt lock retries wait at least 5 seconds when the holder isn't visible. `/proc/locks` matches device and inode. Phased and held updates are named before install.
- Docker on Ubuntu-family uses `docker.io` or Docker's Ubuntu repo (`UBUNTU_CODENAME`). It does not write a Debian trixie repo, and it leaves an existing `docker-ce` install alone.
- Firefox, Chromium, and Thunderbird install as the Ubuntu snap (one copy). Lazygit, Fastfetch, Ulauncher, and VeraCrypt no longer depend on apt names noble doesn't ship. virt-manager uses `qemu-system-x86` on Ubuntu-family. JetBrains Toolbox drops the 404 `&type=download` query. Rambox is flagged abandoned and installs Ferdium.
- Bluetooth, webcam, and sound playbooks check that the hardware exists (rfkill, lsusb, v4l2, `/proc/asound`, pactl/wpctl) before restarting a service.
- A provider chosen in Settings is the one used on the next start. Failover continues past HTTP 401 and 413 to the next free provider and still never switches to paid Claude without a yes. A non-rating typed at the rating prompt is run as the next request.
- `tuxgenie-app` swaps a blank or stalled WebKit deck for the button panel and says to run `tuxgenie` in a terminal if that panel can't be shown.
- Interpreter one-liners that hide a destructive shell command are blocked (`perl -e 'system("rm -rf /")'`, and the same for Python, Ruby, and Node `system`/`exec`/`subprocess`/backticks).
- If Firefox's snap or Docker (`docker.io` / `docker-ce`) is already installed, the catalog says so without asking for a sudo password.
- The main prompt is printed once. A typed command you decline is not stored as if it ran. The compact menu wraps between items, and `tuxgenie-app` from a checkout runs the sibling `tuxgenie.py`.
