#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
 ████████╗██╗   ██╗██╗  ██╗ ██████╗ ███████╗███╗   ██╗██╗███████╗
    ██╔══╝██║   ██║╚██╗██╔╝██╔════╝ ██╔════╝████╗  ██║██║██╔════╝
    ██║   ██║   ██║ ╚███╔╝ ██║  ███╗█████╗  ██╔██╗ ██║██║█████╗
    ██║   ██║   ██║ ██╔██╗ ██║   ██║██╔══╝  ██║╚██╗██║██║██╔══╝
    ██║   ╚██████╔╝██╔╝ ██╗╚██████╔╝███████╗██║ ╚████║██║███████╗
    ╚═╝    ╚═════╝ ╚═╝  ╚═╝ ╚═════╝ ╚══════╝╚═╝  ╚═══╝╚═╝╚══════╝

TuxGenie — Your wish is my command 🐧
AI-powered Linux assistant · Powered by AI · Free forever
www.tuxgenie.com

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  DEDICATED TO LINUS TORVALDS
  Creator of the Linux Kernel — the greatest gift ever given to
  computing. His work powers servers, supercomputers, smartphones,
  satellites, and the entire modern internet. We believe Linus
  Torvalds deserves the Nobel Prize for his monumental contribution
  to technology and to humanity. Long live Linux. Long live Linus.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

  Built with ❤  by Aspera Technologies Pte Ltd
  Free to use · Free to modify · Free to share · Open Source forever
  www.tuxgenie.com
  "We are committed to making the world a better place, one command
   at a time." — https://github.com/ramchandragada/tuxgenie
"""

import os, sys, json, re, stat, tarfile, datetime, textwrap, time, shlex, argparse
import math, signal, difflib
import subprocess, urllib.request, urllib.error, urllib.parse, threading, shutil, traceback
try:
    import termios, tty as _tty
    _HAS_TERMIOS = True
except ImportError:
    _HAS_TERMIOS = False

__version__ = "7.56.0"
from concurrent.futures import ThreadPoolExecutor, as_completed

# ── Anthropic SDK (auto-installed on first run if missing) ────
try:
    import anthropic as _anthropic
except ImportError:
    _anthropic = None

try:
    import readline  # noqa: F401 — imported for its input()-editing/history side effect
except ImportError:
    pass

def _rl(ansi_str):
    """Wrap ANSI escape codes for readline-safe input() prompts.
    Without this, readline miscounts prompt width and text disappears
    or wraps incorrectly when the user types long input."""
    return re.sub(r'(\033\[[0-9;]*m)', r'\001\1\002', ansi_str)

# Override builtin input to auto-fix ANSI prompts for readline
_builtin_input = input
# Cap pasted / typed lines so a huge clipboard dump cannot break the REPL.
_MAX_INPUT_CHARS = 20_000


def _clamp_user_text(text: str) -> str:
    """Keep interactive input bounded (~20 KB). Never raises."""
    if not text:
        return text
    if len(text) <= _MAX_INPUT_CHARS:
        return text
    try:
        warn(f"Paste is very large ({len(text)} characters) — "
             f"using the first {_MAX_INPUT_CHARS}.")
    except Exception:
        pass
    return text[:_MAX_INPUT_CHARS]


def _safe_input(prompt=""):
    """input() replacement that auto-wraps ANSI codes for readline."""
    if '\033[' in prompt:
        prompt = _rl(prompt)
    return _clamp_user_text(_builtin_input(prompt))
import builtins  # noqa: E402 — must follow _safe_input definition to override input()
builtins.input = _safe_input


# Terminals (VTE, gnome-terminal, …) wrap clipboard paste in bracketed-paste
# markers when the app has enabled that mode. getpass would otherwise store
# those ESC sequences inside the "API key" and Gemini/Claude validation fails.
_BRACKETED_PASTE_START = "\x1b[200~"
_BRACKETED_PASTE_END = "\x1b[201~"
_CSI_OR_OSC_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"   # CSI (incl. bracketed-paste leftovers)
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC
    r"|\x1b."                      # other short ESC sequences
)


def _clean_secret(text: str) -> str:
    """Strip bracketed-paste wrappers and control chars from a pasted secret.

    Returns the printable secret only. Safe on empty / None-like input.
    """
    if not text:
        return ""
    s = str(text)
    # Unwrap every bracketed-paste region (terminals may nest one wrap).
    out = []
    i = 0
    n = len(s)
    while i < n:
        if s.startswith(_BRACKETED_PASTE_START, i):
            i += len(_BRACKETED_PASTE_START)
            j = s.find(_BRACKETED_PASTE_END, i)
            if j < 0:
                out.append(s[i:])
                break
            out.append(s[i:j])
            i = j + len(_BRACKETED_PASTE_END)
            continue
        out.append(s[i])
        i += 1
    s = "".join(out)
    s = _CSI_OR_OSC_RE.sub("", s)
    # Drop remaining controls (keep nothing below space except none — keys
    # are single-line tokens). Also strip zero-width / BOM junk from web UIs.
    s = "".join(ch for ch in s if ch.isprintable() and ch not in "\u200b\u200c\u200d\ufeff")
    return s.strip()


def _read_secret_masked(prompt: str) -> str:
    """Read a secret char-by-char, printing '*' so paste visibly works.

    Handles bracketed-paste markers without storing them. Falls back by
    raising if the TTY cannot be put into cbreak mode.
    """
    import termios
    import tty

    stream_out = sys.stderr if sys.stderr.isatty() else sys.stdout
    stream_out.write(str(prompt))
    stream_out.flush()

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    buf: list[str] = []
    esc_buf = ""
    try:
        tty.setcbreak(fd)
        while True:
            ch = sys.stdin.read(1)
            if not ch:
                break
            # Assemble / recognise ESC sequences (bracketed paste, arrows…).
            if esc_buf or ch == "\x1b":
                esc_buf += ch
                if esc_buf == _BRACKETED_PASTE_START:
                    esc_buf = ""
                    continue
                if esc_buf == _BRACKETED_PASTE_END:
                    esc_buf = ""
                    continue
                # Incomplete CSI — keep buffering briefly.
                if esc_buf.startswith("\x1b[") and len(esc_buf) < 16:
                    # CSI ends on a final byte @-~
                    if len(esc_buf) >= 3 and "@" <= esc_buf[-1] <= "~":
                        esc_buf = ""  # drop unknown CSI (arrows etc.)
                    continue
                if esc_buf.startswith("\x1b") and len(esc_buf) < 3:
                    continue
                esc_buf = ""
                continue
            if ch in ("\n", "\r"):
                break
            if ch in ("\x03",):  # Ctrl+C
                raise KeyboardInterrupt
            if ch in ("\x04",) and not buf:  # Ctrl+D on empty
                break
            if ch in ("\x7f", "\b"):  # backspace
                if buf:
                    buf.pop()
                    stream_out.write("\b \b")
                    stream_out.flush()
                continue
            if ch == "\x15":  # Ctrl+U — clear line
                while buf:
                    buf.pop()
                    stream_out.write("\b \b")
                stream_out.flush()
                continue
            if ord(ch) < 32:
                continue  # other controls
            buf.append(ch)
            stream_out.write("*")
            stream_out.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        stream_out.write("\n")
        stream_out.flush()
    return "".join(buf)


def _prompt_secret(prompt: str) -> str:
    """Read an API key or token without echoing raw characters.

    Paste-friendly: shows one '*' per character so clipboard paste is
    obviously working, strips terminal bracketed-paste wrappers that would
    otherwise corrupt Gemini/Claude keys, and confirms the length after Enter.
    Non-TTY / broken termios falls back to getpass (still cleaned).
    """
    raw = ""
    try:
        if sys.stdin.isatty():
            try:
                raw = _read_secret_masked(prompt)
            except Exception:
                import getpass
                raw = getpass.getpass(prompt)
        else:
            import getpass
            raw = getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        raise
    key = _clean_secret(_clamp_user_text(raw or ""))
    if key:
        try:
            # Never print the secret — only prove paste/type landed.
            info(f"Got {len(key)} hidden characters.")
        except Exception:
            pass
    return key


_PENDING_LINES = []


def _queue_user_line(text: str) -> None:
    """Keep a line typed at the wrong prompt (a rating, for example) and run it next."""
    t = (text or "").strip()
    if t:
        _PENDING_LINES.append(t)


def _take_queued_line():
    if _PENDING_LINES:
        return _PENDING_LINES.pop(0)
    return None

# Words that mean "go back to the menu / cancel" at any feature prompt. These
# are never treated as a task or sent to the AI — every screen honours them.
_BACK_WORDS = {"q", "quit", "exit", "back", "cancel", "menu"}
def _is_back(s):
    return isinstance(s, str) and s.strip().lower() in _BACK_WORDS

# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 1 — ANSI + UI  (light-theme palette — always white bg, dark text)
# ═══════════════════════════════════════════════════════════════════════════════
# Light-theme base — applied at startup and restored after every reset
_LBG = "\033[48;2;248;249;252m"   # near-white background (cool off-white)
_LFG = "\033[38;2;20;25;46m"      # near-black navy foreground

# R resets attributes then immediately restores the light-theme base colours.
# This makes the light theme "sticky" — every {R} in every print call keeps us
# on the white background, overriding whatever the system terminal theme is.
R      = f"\033[0m{_LBG}{_LFG}"
BOLD   = "\033[1m"
DIM    = "\033[38;2;108;116;145m"  # medium blue-gray (secondary / hint text)

# Core UI colours — all dark enough to be crisp on white background
GREEN   = "\033[38;2;22;132;58m"   # forest green
YELLOW  = "\033[38;2;172;115;0m"   # amber
RED     = "\033[38;2;185;20;20m"   # dark crimson
CYAN    = "\033[38;2;0;128;145m"   # dark teal
BLUE    = "\033[38;2;18;80;198m"   # royal blue
MAGENTA = "\033[38;2;148;10;168m"  # dark magenta

# Vivid variants — still dark enough for white-bg readability
BRED    = "\033[38;2;198;22;22m"
BGREEN  = "\033[38;2;22;158;68m"
BMAGENTA= "\033[38;2;162;18;182m"
BCYAN   = "\033[38;2;0;152;170m"
BWHITE  = "\033[97m"               # true bright-white — only ever on dark bg headers

# Accent colours
ORANGE  = "\033[38;2;195;85;8m"
LIME    = "\033[38;2;45;168;48m"
GOLD    = "\033[38;2;172;122;0m"
CORAL   = "\033[38;2;188;55;40m"
TEAL    = "\033[38;2;0;125;130m"
INDIGO  = "\033[38;2;78;8;178m"

# Section-header backgrounds — kept dark so BWHITE title text pops on any terminal
BG_RED     = "\033[41m"
BG_GREEN   = "\033[42m"
BG_MAGENTA = "\033[45m"
BG_DARK    = "\033[48;2;50;60;85m"     # dark slate-blue (section header)
BG_NAVY    = "\033[48;2;12;42;115m"    # deep navy
BG_PURPLE  = "\033[48;2;88;12;150m"    # deep purple
BG_TEAL    = "\033[48;2;0;100;110m"    # deep teal
BG_ORANGE  = "\033[48;2;170;75;8m"     # deep amber-brown
BG_FOREST  = "\033[48;2;18;90;45m"     # deep forest green

def C(text, *codes): return "".join(codes)+str(text)+R

def _init_light_theme():
    """Force the terminal into light mode (white bg, dark navy text).

    Uses OSC 10/11/12 to change the terminal's *actual* default fg/bg/cursor
    colours — this fills the ENTIRE terminal viewport, not just the cells
    where TuxGenie writes characters. Per-cell `_LBG`/`_LFG` is also written
    as a fallback for terminals that don't honour OSC."""
    # Skip if stdout isn't a TTY — escape codes pollute pipes / files / log capture.
    if not sys.stdout.isatty():
        return
    # OSC 11 = default background, 10 = default foreground, 12 = cursor
    sys.stdout.write("\033]11;#f8f9fc\033\\")
    sys.stdout.write("\033]10;#14192e\033\\")
    sys.stdout.write("\033]12;#14192e\033\\")
    # Wipe whatever was on the screen (previous shell prompts, etc.) so the
    # new background fills the visible area cleanly.
    sys.stdout.write("\033[2J\033[H")
    # Per-cell colours as a fallback / belt-and-braces
    sys.stdout.write(_LBG + _LFG)
    sys.stdout.flush()

def _restore_default_theme():
    """Restore the terminal's default colours on exit.
    OSC 110/111/112 reset 10/11/12 back to the user's theme defaults."""
    try:
        sys.stdout.write("\033]110\033\\")   # reset default fg
        sys.stdout.write("\033]111\033\\")   # reset default bg
        sys.stdout.write("\033]112\033\\")   # reset cursor colour
        sys.stdout.write("\033[0m")
        sys.stdout.flush()
    except Exception:
        pass

def banner():
    _letters = [
        (ORANGE,  "T"), (YELLOW,  "U"), (GREEN,   "X"), (GREEN,   "G"),
        (CYAN,    "E"), (BLUE,    "N"), (MAGENTA, "I"), (RED,     "E"),
    ]
    _logo = "".join(f"{col}{BOLD}{ch}{R}" for col, ch in _letters)
    _bar  = f"  {DIM}{'─' * 66}{R}"
    # Catalog counts, computed live so they never go stale as we add entries.
    try:
        _apps, _ai, _cloud = len(APP_CATALOG), len(AI_CATALOG), len(CLOUD_PROVIDERS)
    except Exception:
        _apps, _ai, _cloud = 200, 22, 7

    print(f"""
{_bar}
  {CYAN}{BOLD}🐧{R}  {_logo}   {DIM}v{__version__} · Powered by AI · Free forever{R}
  {DIM}Linux made easy — just ask, in plain English{R}
{_bar}
  {BGREEN}{BOLD}✔{R}  {BOLD}Just tell me what you need{R}
     {DIM}e.g.{R} {BLUE}\"my wifi stopped working\"{R}  ·  {BLUE}\"install chrome\"{R}  ·  {BLUE}\"why is it slow?\"{R}
  {BGREEN}{BOLD}✔{R}  {BOLD}Or pick a number from the menu{R}  {DIM}(type{R} {BOLD}menu{R} {DIM}anytime){R}
  {BGREEN}{BOLD}✔{R}  {BOLD}Or run any Linux command{R}  {DIM}e.g.{R} {BLUE}\"ls -la\"{R}
  {GOLD}{BOLD}🎁{R}  {BOLD}Ready to install:{R} {BOLD}{_apps}{R} apps {DIM}(77){R} {DIM}·{R} {BOLD}{_ai}{R} AI tools {DIM}(99){R} {DIM}·{R} {BOLD}{_cloud}{R} cloud setups {DIM}(88){R}
{_bar}
  {BLUE}{BOLD}🌐 www.tuxgenie.com{R}  {DIM}· Dedicated to Linus Torvalds · Built by Aspera Technologies{R}
{_bar}
""")

def hdr(title, width=64):
    pad = width - len(title) - 3
    print(f"\n  {BG_NAVY}{BWHITE}{BOLD}  🔷 {title}  {' '*max(pad,0)}{R}")

def section(title):
    print(f"\n  {CYAN}{BOLD}┄┄ {title} ┄┄{R}")

def ok(msg):  print(f"  {GREEN}{BOLD}✔{R}  {msg}")
def warn(msg):print(f"  {YELLOW}{BOLD}⚠{R}  {msg}")
def err(msg): print(f"  {RED}{BOLD}✘{R}  {msg}")
def info(msg):print(f"  {CYAN}ℹ{R}  {msg}")

def trunc(text, max_lines):
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    hidden = len(lines) - max_lines
    return "\n".join(lines[:max_lines]) + f"\n{C(f'  … [{hidden} more lines]', DIM)}"

def _read_user_line(prompt: str) -> str:
    """Show `prompt` once, then read a line.

    Leading newlines are printed ourselves — GNU readline mis-counts a
    multi-line prompt (❯ + ANSI) and redraws it twice. The rest of the
    prompt is owned by readline (via input → _safe_input → _rl) so XFCE /
    VTE keep `~> ❯` visible instead of clearing a stdout-written line and
    leaving a blank wait that needs a wasted Enter.
    """
    prompt = prompt or ""
    while prompt.startswith("\n"):
        sys.stdout.write("\n")
        prompt = prompt[1:]
    sys.stdout.flush()
    return input(prompt)


def _cwd_label(maxlen=34):
    """Home-relative current directory for the prompt, like a real shell.
    So relative paths (e.g. './file.deb') are never a mystery."""
    try:
        cwd = os.getcwd()
    except Exception:
        return ""
    home = os.path.expanduser("~")
    if cwd == home:
        disp = "~"
    elif home and cwd.startswith(home + os.sep):
        disp = "~" + cwd[len(home):]
    else:
        disp = cwd
    if len(disp) > maxlen:
        disp = "…" + disp[-(maxlen - 1):]
    return disp

# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 2 — CONFIG  (persistent API key + session log path)
# ═══════════════════════════════════════════════════════════════════════════════
CFG_DIR      = os.path.expanduser("~/.config/tuxgenie")
CFG_FILE     = os.path.join(CFG_DIR, "config.json")
HISTORY_FILE = os.path.join(CFG_DIR, "history.json")   # user prompts
ACTIONS_FILE = os.path.join(CFG_DIR, "actions.json")   # commands run by AI
FINGERPRINT_FILE = os.path.join(CFG_DIR, "fingerprint.json")  # cached system info
MEMORY_FILE  = os.path.join(CFG_DIR, "memory.json")    # cross-session solved issues
COMMUNITY_FIXES_PATHS = [                                # read-only fixes shipped with the .deb
    "/usr/share/tuxgenie/community_fixes.json",
    "/usr/local/share/tuxgenie/community_fixes.json",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "community_fixes.json"),
]
DIGEST_FILE  = os.path.join(CFG_DIR, "digest.json")    # weekly health digest last-run
CRASH_FILE   = os.path.join(CFG_DIR, "crash.json")     # crash guard counter
PREV_VER_BAK = os.path.join(CFG_DIR, "tuxgenie.bak")   # last-known-good backup
DATA_DIR     = os.path.expanduser("~/.local/share/tuxgenie")
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
BACKUPS_DIR  = os.path.join(DATA_DIR, "backups")
# Closed-loop fixer: strategy attempts + reboot pending_verify (Wave 2/4).
STRATEGY_LEDGER = os.path.join(DATA_DIR, "strategy_ledger.json")
# Opt-in Insights queue (scrubbed reports awaiting / sent to private GitHub Issues).
INSIGHTS_DIR = os.path.join(DATA_DIR, "insights")

for _d in (CFG_DIR, DATA_DIR, SESSIONS_DIR, BACKUPS_DIR):
    os.makedirs(_d, exist_ok=True)
    # These hold the API key, session logs and cross-session memory — keep them
    # owner-only (0700) rather than the umask default (typically 0755).
    try:
        os.chmod(_d, 0o700)
    except OSError:
        pass

def load_cfg() -> dict:
    try:
        return json.loads(open(CFG_FILE).read())
    except Exception:
        return {}

def save_cfg(updates: dict):
    existing = load_cfg()
    existing.update(updates)
    with open(CFG_FILE, "w") as f:
        json.dump(existing, f, indent=2)
    os.chmod(CFG_FILE, stat.S_IRUSR | stat.S_IWUSR)  # 600

# ── Backend ──────────────────────────────────────────────────────────────────

# ── Smart model routing ───────────────────────────────────────────────────────
# Haiku handles ALL tasks by default (~80% cheaper than Sonnet).
# Sonnet is only used as a fallback when Haiku fails on a task.
# This keeps costs at ~$1.50/user/month even at scale (200+ users).
_SIMPLE_KEYWORDS = [
    "install", "update", "upgrade", "remove", "uninstall", "restart",
    "start", "stop", "enable", "disable", "reboot", "shutdown",
    "open", "launch", "check for updates", "free up", "clean",
]
_COMPLEX_KEYWORDS = [
    "debug", "diagnose", "not working", "error", "fail", "broken",
    "security", "audit", "slow", "crash", "permission", "boot",
    "network", "can't connect", "won't", "doesn't", "conflict",
]
_HAIKU_MODEL  = "claude-haiku-4-5-20251001"
_SONNET_MODEL = "claude-sonnet-4-6"
_OPUS_MODEL   = "claude-opus-4-8"
_GEMINI_MODEL = "gemini-3.5-flash"   # Google's current free-tier model (auto-heals if retired)


def _try_pip_install():
    """Try to install the anthropic SDK using every known pip method.
    Returns True if pip exits 0 (package installed to disk)."""
    attempts = [
        [sys.executable, "-m", "pip", "install", "anthropic", "--quiet", "--user"],
        [sys.executable, "-m", "pip", "install", "anthropic", "--quiet", "--upgrade"],
        [sys.executable, "-m", "pip", "install", "anthropic", "--quiet", "--upgrade", "--break-system-packages"],
        ["pip3", "install", "anthropic", "--quiet", "--user"],
        ["pip3", "install", "anthropic", "--quiet", "--upgrade"],
        ["pip3", "install", "anthropic", "--quiet", "--upgrade", "--break-system-packages"],
    ]
    for attempt in attempts:
        try:
            if subprocess.run(attempt, capture_output=True).returncode == 0:
                return True
        except FileNotFoundError:
            continue
    return False

def _can_import_anthropic():
    """Check if anthropic is importable, refreshing the import cache first."""
    import importlib
    importlib.invalidate_caches()
    # Also ensure ~/.local/lib/.../site-packages is on sys.path (--user installs)
    try:
        import site
        user_site = site.getusersitepackages()
        if user_site not in sys.path:
            sys.path.insert(0, user_site)
    except Exception:
        pass
    try:
        importlib.import_module("anthropic")
        return True
    except Exception:
        # Catch broader than ImportError: a partial/corrupt install can raise
        # AttributeError or other errors deep in dependency init. Treat any
        # failure as "not importable" so the bootstrap continues to recover.
        return False

def _apt_install(packages, label=None):
    """Install the first package in `packages` that apt accepts.
    Output is shown (not captured) so the user sees progress and any errors.
    If every attempt fails, runs `apt-get update` once and retries.
    Returns True if any package installed cleanly."""
    if label:
        print(f"  {DIM}Installing {label} (sudo may prompt for password)…{R}")
    def _try(pkgs):
        for pkg in pkgs:
            try:
                rc = subprocess.run(
                    ["sudo", "apt-get", "install", "-y", "-q", pkg],
                    timeout=300,
                ).returncode
                if rc == 0:
                    return True
            except Exception:
                continue
        return False
    if _try(packages):
        return True
    print(f"  {DIM}Refreshing apt package index…{R}")
    try:
        subprocess.run(["sudo", "apt-get", "update", "-q"], timeout=180)
    except Exception:
        pass
    return _try(packages)

def _venv_can_create():
    """Check whether `python3 -m venv` can actually create a venv with pip on
    this system. Returns True only if a throwaway venv builds cleanly."""
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(
                [sys.executable, "-m", "venv", os.path.join(td, "probe")],
                capture_output=True, timeout=60,
            )
            return r.returncode == 0
    except Exception:
        return False

def _bootstrap_anthropic_sdk():
    """Install the anthropic SDK using every strategy available.
    Tries: existing pip → --user install → apt install pip → ensurepip → venv fallback.
    Returns True if the SDK is importable afterward."""
    # Quick check: maybe it's already installed
    if _can_import_anthropic():
        return True

    print(f"  {CYAN}Installing anthropic SDK…{R}")

    # Strategy 1: pip already available (tries --user first, then system-wide)
    if _try_pip_install() and _can_import_anthropic():
        return True

    # Strategy 2: install python3-pip via apt, then retry
    print(f"  {DIM}pip not found — installing python3-pip…{R}")
    _apt_install(["python3-pip"])
    if _try_pip_install() and _can_import_anthropic():
        return True

    # Strategy 3: ensurepip (Python's built-in pip bootstrapper, works offline)
    print(f"  {DIM}Trying ensurepip…{R}")
    try:
        subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade"],
                       capture_output=True, timeout=60)
        if _try_pip_install() and _can_import_anthropic():
            return True
    except Exception:
        pass

    # Strategy 4: create a temporary venv (has its own pip), install there,
    # then add the venv's site-packages to sys.path so we can import.
    print(f"  {DIM}Trying venv fallback…{R}")
    # On Debian/Ubuntu, ensurepip is split into a separate package. The
    # version-specific name (python3.12-venv) is sometimes the only one apt can
    # resolve on minimal images, so try both.
    py_ver_pkg = f"python{sys.version_info.major}.{sys.version_info.minor}-venv"
    if not _venv_can_create():
        _apt_install([py_ver_pkg, "python3-venv"], label="python3-venv")

    import importlib
    venv_dir = os.path.join(os.path.expanduser("~"), ".local", "share",
                            "tuxgenie", ".bootstrap-venv")
    try:
        import venv as _venv_mod
        _venv_mod.create(venv_dir, with_pip=True, clear=True)
        venv_pip = os.path.join(venv_dir, "bin", "pip")
        rc = subprocess.run([venv_pip, "install", "anthropic", "--quiet"],
                            capture_output=True, timeout=120).returncode
        if rc == 0:
            # Find the venv's site-packages and add to path
            venv_py = os.path.join(venv_dir, "bin", "python3")
            result = subprocess.run(
                [venv_py, "-c",
                 "import site; print(site.getsitepackages()[0])"],
                capture_output=True, text=True, timeout=10)
            venv_site = result.stdout.strip()
            if venv_site and os.path.isdir(venv_site):
                sys.path.insert(0, venv_site)
                importlib.invalidate_caches()
                try:
                    importlib.import_module("anthropic")
                    return True
                except ImportError:
                    pass
    except Exception:
        pass

    return False

class AnthropicBackend:
    def __init__(self, api_key, model="claude-haiku-4-5-20251001"):
        self._no_key    = (api_key == _NO_KEY)
        self.api_key    = "" if self._no_key else api_key
        self.model      = model
        self.base_model = model
        self.auto_model = True
        self.expert_mode = False   # compact output — skip beginner explanations
        self.auto_approve = False  # when True, run AI commands without per-step approval
        self.client     = None
        self._session_input_tokens         = 0
        self._session_output_tokens        = 0
        self._session_cache_creation_tokens = 0   # written to cache (~1.25x cost)
        self._session_cache_read_tokens     = 0   # served from cache (~0.1x cost)
        if not self._no_key:
            self._init_client(api_key)

    def _init_client(self, api_key):
        """Bootstrap SDK and create Anthropic client."""
        global _anthropic
        if _anthropic is None:
            py_ver_pkg = f"python{sys.version_info.major}.{sys.version_info.minor}-venv"
            if not _bootstrap_anthropic_sdk():
                print(f"\n  {RED}{BOLD}Could not install the anthropic SDK.{R}")
                print(f"  TuxGenie will try to fix this automatically…\n")
                print(f"  {CYAN}Running: sudo apt update && sudo apt install -y python3-pip {py_ver_pkg} python3-venv{R}")
                subprocess.run(["sudo", "apt-get", "update", "-q"])
                subprocess.run(["sudo", "apt-get", "install", "-y",
                                "python3-pip", py_ver_pkg, "python3-venv"])
                print(f"\n  {CYAN}Running: pip3 install anthropic{R}")
                subprocess.run([sys.executable, "-m", "pip", "install",
                                "anthropic", "--break-system-packages"])
            # Single guarded import path. Both bootstrap-succeeded and
            # bootstrap-failed-then-sudo-fallback flows end here. The probe
            # inside _bootstrap_anthropic_sdk can return True under sys.path
            # mutations that don't fully carry over, so we must not assume
            # the import will succeed unconditionally.
            try:
                import anthropic as _anth
                _anthropic = _anth
            except Exception:
                print(f"\n  {RED}{BOLD}Could not import the anthropic SDK.{R}")
                print(f"  Please run these commands and restart tuxgenie:\n")
                print(f"    {CYAN}sudo apt update{R}")
                print(f"    {CYAN}sudo apt install -y python3-pip {py_ver_pkg} python3-venv{R}")
                print(f"    {CYAN}pip3 install anthropic --break-system-packages{R}\n")
                input(f"  Press Enter to close...")
                sys.exit(1)
        self.client  = _anthropic.Anthropic(api_key=api_key)
        self.api_key = api_key
        self._no_key = False

    def _set_key(self, key):
        """Set a new API key, save to config, and re-init the client."""
        self._init_client(key)
        save_cfg({"api_key": key})
        ok(f"API key saved! AI features are now enabled. Type a question or pick a menu number.")

    def label(self):
        return f"Anthropic · {self.model}"

    # Hints that a request likely needs Sonnet-level reasoning even on round 1.
    # Multi-step installs, network/boot diagnostics, kernel/driver issues — Haiku
    # often produces shallow plans that fail and force a retry. Starting at Sonnet
    # avoids the wasted Haiku call.
    _COMPLEX_HINTS = (
        "install ", "uninstall ", "remove ", "configure ", "set up ",
        "boot ", "kernel", "driver", "wifi", "bluetooth", "audio",
        "graphics", "gpu", "nvidia", "amdgpu", "compile", "kernel panic",
        "secure boot", "dual boot", "encrypt", "luks", "lvm",
        "systemd", "service ", "cron", "nginx", "apache", "docker",
        "permission denied", "won't start", "won't boot", "fails to",
    )

    def select_model_for_task(self, user_text: str, round_num: int = 1):
        """Auto-select the cheapest model that can handle the task.
        Round 1 simple tasks → Haiku. Complex tasks or retries → Sonnet."""
        if not self.auto_model:
            return  # user manually picked a model, respect it
        if round_num > 1:
            if self.model != _SONNET_MODEL and self.base_model != _OPUS_MODEL:
                self.model = _SONNET_MODEL
            return
        if self.base_model == _OPUS_MODEL:
            self.model = self.base_model
            return
        text = (user_text or "").lower()
        if any(h in text for h in self._COMPLEX_HINTS):
            self.model = _SONNET_MODEL
        else:
            self.model = _HAIKU_MODEL

    def ask(self, system, messages, max_tokens=4096, cache_system=False):
        """Streaming call — prints a live progress counter while receiving.

        cache_system=True wraps the system prompt in a cache_control block,
        cutting input cost ~90% on repeated calls with the same system prompt.
        Only effective when the system prompt exceeds the model's cache minimum
        (4096 tokens for Opus/Haiku, 2048 for Sonnet)."""
        if self._no_key:
            print(f"\n  {YELLOW}{BOLD}🔑 AI features need an Anthropic API key.{R}")
            print(f"  {DIM}Terminal commands work without a key — always free.{R}")
            print(f"  Get your free key at: {CYAN}https://console.anthropic.com{R}\n")
            try:
                key = _prompt_secret("  Paste API key (hidden, or Enter to cancel): ")
            except (EOFError, KeyboardInterrupt):
                return ""
            if not key:
                info(f"Cancelled. Type {BOLD}k{R} at the menu anytime to add your key.")
                return ""
            self._set_key(key)
        if cache_system and isinstance(system, str):
            system = [{"type": "text", "text": system,
                       "cache_control": {"type": "ephemeral"}}]
        chunks = []
        char_count = 0
        with self.client.messages.stream(
            model=self.model, max_tokens=max_tokens,
            system=system, messages=messages
        ) as stream:
            for text in stream.text_stream:
                chunks.append(text)
                char_count += len(text)
                print(f"\r  {CYAN}⚡ Receiving… {char_count} chars{R}   ", end="", flush=True)
        final = stream.get_final_message()
        if final and final.usage:
            self._record_usage(final.usage)
        print(f"\r  {GREEN}✓ Response received ({char_count} chars)   {R}")
        return "".join(chunks)

    def _record_usage(self, usage):
        """Accumulate per-session token counts (regular + cache)."""
        self._session_input_tokens          += getattr(usage, "input_tokens", 0) or 0
        self._session_output_tokens         += getattr(usage, "output_tokens", 0) or 0
        self._session_cache_creation_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
        self._session_cache_read_tokens     += getattr(usage, "cache_read_input_tokens", 0) or 0

    def session_cost_estimate(self) -> str:
        """Return estimated session cost based on tracked tokens."""
        # Pricing per million tokens (approximate, as of 2026)
        model_prices = {
            "claude-opus-4-8":          (5.0, 25.0),    # input, output per 1M tokens
            "claude-sonnet-4-6":        (3.0, 15.0),
            "claude-haiku-4-5-20251001":(0.80, 4.0),
        }
        # Use average pricing since model may switch mid-session
        p_in, p_out = model_prices.get(self.model, (3.0, 15.0))
        # Cache writes cost ~1.25x base input; reads cost ~0.1x.
        cost = (
            self._session_input_tokens          * p_in
          + self._session_output_tokens         * p_out
          + self._session_cache_creation_tokens * p_in * 1.25
          + self._session_cache_read_tokens     * p_in * 0.10
        ) / 1_000_000
        line = (f"Session tokens: ~{self._session_input_tokens:,} in + "
                f"~{self._session_output_tokens:,} out · "
                f"Est. cost: ${cost:.4f}")
        if self._session_cache_read_tokens or self._session_cache_creation_tokens:
            saved = self._session_cache_read_tokens * p_in * 0.90 / 1_000_000
            line += (f"\n  Cache: {self._session_cache_read_tokens:,} read + "
                     f"{self._session_cache_creation_tokens:,} written · "
                     f"saved ~${saved:.4f}")
        return line

# ── Anthropic error classification ───────────────────────────────────────────
def _classify_anthropic_error(exc):
    """Map an Anthropic SDK exception to ('billing'|'auth'|'network'|'other', user_msg)."""
    msg = str(exc).lower()
    if "credit balance" in msg or "billing" in msg or "insufficient" in msg or "quota" in msg:
        return "billing", "Your Anthropic API balance is empty"
    if "authentication" in msg or "invalid api" in msg or "invalid x-api-key" in msg or "401" in msg:
        return "auth", "Your Anthropic API key is invalid"
    if "connection" in msg or "timeout" in msg or "timed out" in msg or "network" in msg:
        return "network", "Could not reach the Anthropic API"
    return "other", str(exc)


# ═══════════════════════════════════════════════════════════════════════════════
#  Google Gemini backend — FREE-TIER option (no credit card needed)
# ═══════════════════════════════════════════════════════════════════════════════
# A drop-in sibling of AnthropicBackend. It presents the SAME interface the two
# engines use — .ask() (text, for fix_engine) and .client.messages.create()
# (Anthropic-shaped, for agentic_engine) — translating to Google's REST API
# underneath via urllib (no extra dependency). Claude's path is untouched; this
# is only used when the user opts into Gemini. The translation helpers are pure
# functions so they can be unit-tested without hitting the network.
_GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"


class _GBlock:
    """Mimics an Anthropic content block for the engines. Matches the real SDK's
    duck typing: a text block exposes ONLY .text; a tool_use block exposes ONLY
    .name/.input/.id. (Setting .text=None on tool_use blocks made engine code
    like `hasattr(b,'text') and b.text.strip()` crash — the SDK's tool_use
    blocks have no .text attribute at all.)"""
    def __init__(self, type, text=None, name=None, input=None, id=None, thought_signature=None):
        self.type = type
        # Gemini 3.x returns an opaque 'thoughtSignature' on parts that MUST be
        # echoed back on the next turn or function calling fails with a 400.
        self.thought_signature = thought_signature
        if type == "text":
            self.text = "" if text is None else text
        else:
            self.name = name; self.input = input; self.id = id


class _GUsage:
    def __init__(self, in_tok, out_tok):
        self.input_tokens = in_tok; self.output_tokens = out_tok
        self.cache_creation_input_tokens = 0; self.cache_read_input_tokens = 0


class _GResponse:
    def __init__(self, content, stop_reason, usage):
        self.content = content; self.stop_reason = stop_reason; self.usage = usage


def _gem_system_to_text(system):
    """Anthropic 'system' (str or list of text blocks) → a plain string."""
    if not system:
        return ""
    if isinstance(system, str):
        return system
    parts = []
    for blk in system:
        parts.append(blk.get("text", "") if isinstance(blk, dict) else (getattr(blk, "text", "") or ""))
    return "\n\n".join(p for p in parts if p)


def _gem_clean_schema(schema):
    """Strip keys Gemini's function schema rejects (cache_control, $schema, …)."""
    if not isinstance(schema, dict):
        return schema
    allowed = {"type", "description", "enum", "items", "properties", "required", "nullable", "format"}
    out = {}
    for k, v in schema.items():
        if k not in allowed:
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {pk: _gem_clean_schema(pv) for pk, pv in v.items()}
        elif k == "items":
            out[k] = _gem_clean_schema(v)
        else:
            out[k] = v
    return out


def _gem_tools_from_anthropic(tools):
    """Anthropic tools → Gemini functionDeclarations."""
    if not tools:
        return None
    decls = []
    for t in tools:
        name = t.get("name"); desc = t.get("description", ""); schema = t.get("input_schema") or {}
        decl = {"name": name, "description": desc}
        params = _gem_clean_schema(schema)
        if params.get("properties"):
            decl["parameters"] = params
        decls.append(decl)
    return decls


def _gem_bget(b, key, default=None):
    """Read a field from a block that may be a dict or a _GBlock object."""
    return b.get(key, default) if isinstance(b, dict) else getattr(b, key, default)


def _history_to_anthropic_dicts(messages):
    """Convert an accumulated agentic history — which may hold provider-specific
    block OBJECTS (e.g. Gemini's _GBlock) — into plain, JSON-serialisable Anthropic
    dicts. Used when switching TO Claude mid-task: Claude's SDK serialises the
    message list, and a foreign _GBlock object would raise 'not JSON serializable'.
    Provider-only fields (e.g. Gemini's thought_signature) are dropped, since we're
    now talking to Claude. The free-provider paths never call this, so their
    behaviour is unchanged."""
    out = []
    for m in messages:
        role    = m.get("role", "user") if isinstance(m, dict) else _gem_bget(m, "role", "user")
        content = m.get("content", "") if isinstance(m, dict) else _gem_bget(m, "content", "")
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        blocks = []
        for b in (content or []):
            t = _gem_bget(b, "type", None)
            if t == "text":
                txt = _gem_bget(b, "text", "") or ""
                if txt.strip():
                    blocks.append({"type": "text", "text": txt})
            elif t == "tool_use":
                blocks.append({"type": "tool_use",
                               "id":    _gem_bget(b, "id", "") or "",
                               "name":  _gem_bget(b, "name", "") or "",
                               "input": _gem_bget(b, "input", {}) or {}})
            elif t == "tool_result":
                blocks.append({"type": "tool_result",
                               "tool_use_id": _gem_bget(b, "tool_use_id", "") or "",
                               "content":     _gem_bget(b, "content", "") or ""})
        if not blocks:
            blocks = [{"type": "text", "text": "(no content)"}]
        out.append({"role": role, "content": blocks})
    return out


def _gem_contents_from_anthropic(messages):
    """Anthropic messages → Gemini 'contents'. Builds a tool_use_id→name map so
    tool_result parts can carry the function name Gemini's functionResponse needs.

    Gemini 3.x requires a thoughtSignature on every functionCall part it's asked
    to replay. Tool calls that came from ANOTHER provider (e.g. after an
    auto-failover from Groq → Gemini) have no signature, so replaying them as
    functionCall parts fails with a 400. For those, we flatten the call and its
    result into plain text so Gemini still sees the history and can continue."""
    id2name, id2signed = {}, {}
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            for b in content:
                if _gem_bget(b, "type") == "tool_use":
                    bid = _gem_bget(b, "id")
                    if bid:
                        id2name[bid] = _gem_bget(b, "name")
                        id2signed[bid] = bool(_gem_bget(b, "thought_signature"))
    contents = []
    for m in messages:
        grole = "model" if m.get("role") == "assistant" else "user"
        content = m.get("content")
        parts = []
        if isinstance(content, str):
            if content:
                parts.append({"text": content})
        else:
            for b in content:
                typ = _gem_bget(b, "type")
                if typ == "text":
                    txt = _gem_bget(b, "text", "")
                    if txt:
                        part = {"text": txt}
                        sig = _gem_bget(b, "thought_signature")
                        if sig:
                            part["thoughtSignature"] = sig
                        parts.append(part)
                elif typ == "tool_use":
                    sig = _gem_bget(b, "thought_signature")
                    if sig:                       # Gemini 3.x requires echoing this back
                        parts.append({"functionCall": {"name": _gem_bget(b, "name"),
                                                        "args": _gem_bget(b, "input") or {}},
                                      "thoughtSignature": sig})
                    else:
                        # Foreign / unsigned call (e.g. from Groq after failover) —
                        # render as text so Gemini doesn't reject a signature-less
                        # functionCall part.
                        _args = _gem_bget(b, "input") or {}
                        _cmd = _args.get("command") if isinstance(_args, dict) else ""
                        parts.append({"text": f"[Earlier I ran: {_cmd or _gem_bget(b, 'name')}]"})
                elif typ == "tool_result":
                    resc = _gem_bget(b, "content", "")
                    if isinstance(resc, list):
                        resc = "".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in resc)
                    if not isinstance(resc, str):
                        resc = json.dumps(resc)
                    _tid = _gem_bget(b, "tool_use_id")
                    if id2signed.get(_tid):
                        nm = id2name.get(_tid, "run_command")
                        parts.append({"functionResponse": {"name": nm, "response": {"result": resc}}})
                    else:
                        # Matching call was flattened to text — keep its result as text too,
                        # so we never send an orphaned functionResponse.
                        parts.append({"text": f"[Result: {resc[:1500]}]"})
        if parts:
            contents.append({"role": grole, "parts": parts})
    return contents


def _gem_blocks_from_response(data):
    """Gemini generateContent response → (Anthropic-shaped blocks, stop_reason)."""
    cand = (data.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    blocks = []; has_call = False; idx = 0
    for p in parts:
        sig = p.get("thoughtSignature")
        if p.get("text"):
            blocks.append(_GBlock("text", text=p["text"], thought_signature=sig))
        elif "functionCall" in p:
            has_call = True; idx += 1
            fc = p["functionCall"]
            blocks.append(_GBlock("tool_use", name=fc.get("name"),
                                  input=fc.get("args") or {}, id=f"gemcall_{idx}",
                                  thought_signature=sig))
    fr = cand.get("finishReason", "")
    stop = "tool_use" if has_call else ("max_tokens" if fr == "MAX_TOKENS" else "end_turn")
    if not blocks:
        blocks.append(_GBlock("text", text=""))
    return blocks, stop


def _gem_usage(data):
    um = data.get("usageMetadata") or {}
    return _GUsage(um.get("promptTokenCount", 0) or 0, um.get("candidatesTokenCount", 0) or 0)


def _gemini_list_models(api_key):
    """Ask Google which models this key can use for generateContent."""
    req = urllib.request.Request(f"{_GEMINI_ENDPOINT}?pageSize=200",
                                 headers={"x-goog-api-key": api_key})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    return [(m.get("name", "") or "").replace("models/", "")
            for m in data.get("models", [])
            if "generateContent" in (m.get("supportedGenerationMethods") or [])]


def _gemini_pick_model(available):
    """Choose the best general chat model: newest full 'flash' preferred, stable
    over preview/experimental, skipping non-text (vision/embedding/tts/image)."""
    def score(name):
        n = name.lower()
        if "gemini" not in n:
            return -1000
        if any(x in n for x in ("vision", "embedding", "imagen", "tts", "image", "aqa", "learnlm")):
            return -1000
        s = 100 if "flash" in n else (60 if "pro" in n else 0)
        m = re.search(r'(\d+)\.(\d+)', n)
        if m:
            s += int(m.group(1)) * 10 + int(m.group(2))
        if "lite" in n:
            s -= 2            # full flash beats flash-lite for agentic reasoning
        if "exp" in n or "preview" in n:
            s -= 6            # prefer stable
        if "latest" in n:
            s += 1
        return s
    cands = [m for m in (available or []) if score(m) > -1000]
    return max(cands, key=score) if cands else None


class _GeminiMessages:
    def __init__(self, backend):
        self._b = backend

    def create(self, **kw):
        return self._b._create(kw.get("system"), kw.get("tools"),
                               kw.get("messages"), kw.get("max_tokens", 4096))


class _GeminiClient:
    def __init__(self, backend):
        self.messages = _GeminiMessages(backend)


class GeminiBackend:
    """Google Gemini backend (free tier). Mirrors AnthropicBackend's interface."""
    def __init__(self, api_key, model=_GEMINI_MODEL):
        self._no_key = (api_key == _NO_KEY)
        self.api_key = "" if self._no_key else api_key
        self.model = model or _GEMINI_MODEL
        self.base_model = self.model
        self.auto_model = False   # single model — no Haiku/Sonnet routing
        self.expert_mode = False
        self.auto_approve = False
        self.client = _GeminiClient(self)
        self._session_input_tokens = 0
        self._session_output_tokens = 0
        self._session_cache_creation_tokens = 0
        self._session_cache_read_tokens = 0

    def label(self):
        return f"Google Gemini · {self.model} (free)"

    def select_model_for_task(self, user_text="", round_num=1):
        return  # Gemini uses one model; nothing to route

    def _set_key(self, key):
        self.api_key = key; self._no_key = False
        save_cfg({"provider": "gemini", "gemini_api_key": key})
        ok("Gemini key saved! AI features are now enabled (free tier).")

    def _record_usage(self, usage):
        self._session_input_tokens  += getattr(usage, "input_tokens", 0) or 0
        self._session_output_tokens += getattr(usage, "output_tokens", 0) or 0

    def session_cost_estimate(self) -> str:
        return (f"Google Gemini free tier · no API charges  "
                f"(session: ~{self._session_input_tokens:,} in + ~{self._session_output_tokens:,} out tokens)")

    def _resolve_model(self):
        """Ask Google for an available model when the current one is retired."""
        try:
            return _gemini_pick_model(_gemini_list_models(self.api_key))
        except Exception:
            return None

    def _gen(self, contents, system_text, tools_decl, max_tokens, _retry=True):
        body = {"contents": contents,
                "generationConfig": {"maxOutputTokens": max(max_tokens or 4096, 1), "temperature": 0.6}}
        if system_text:
            body["systemInstruction"] = {"parts": [{"text": system_text}]}
        if tools_decl:
            body["tools"] = [{"functionDeclarations": tools_decl}]
        url = f"{_GEMINI_ENDPOINT}/{self.model}:generateContent"
        req = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": self.api_key})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = json.loads(e.read().decode()).get("error", {}).get("message", "")
            except Exception:
                pass
            # Model retired/unavailable → discover a working one and retry once.
            if e.code == 404 and _retry:
                alt = self._resolve_model()
                if alt and alt != self.model:
                    print(f"\r  {DIM}Gemini model updated to {alt} (previous one was retired).{R}")
                    self.model = alt; self.base_model = alt
                    save_cfg({"gemini_model": alt})
                    return self._gen(contents, system_text, tools_decl, max_tokens, _retry=False)
                raise RuntimeError(f"Gemini model unavailable and no alternative found for this key. {detail}")
            if e.code in (400, 403) and ("key" in detail.lower() or e.code == 403):
                raise RuntimeError(f"Gemini API key rejected — check it at https://aistudio.google.com/apikey. {detail}")
            if e.code == 429:
                # Free-tier limit. If another free provider is configured, raise so
                # the engine auto-switches immediately. If Gemini is the only free
                # key, wait out a short cooldown once (same idea as Groq) so a
                # momentary TPM limit doesn't kill the session.
                wait = 0.0
                for pat in (r'retry(?:\s|_)?(?:after|delay)["\s:]*([\d.]+)\s*s?',
                            r'try again in\s*([\d.]+)\s*s',
                            r'in\s*([\d.]+)\s*seconds'):
                    m = re.search(pat, detail, re.I)
                    if m:
                        try:
                            wait = float(m.group(1))
                        except ValueError:
                            wait = 0.0
                        break
                if (_retry and 0 < wait <= 65
                        and not _free_failover_available("gemini")):
                    secs = int(wait) + 2
                    print(f"\r  {YELLOW}Gemini free-tier limit — waiting {secs}s for the "
                          f"quota to reset, then continuing…{R}          ", flush=True)
                    try:
                        time.sleep(secs)
                    except KeyboardInterrupt:
                        raise RuntimeError("Gemini rate-limit wait cancelled.")
                    return self._gen(contents, system_text, tools_decl, max_tokens, _retry=False)
                raise RuntimeError(f"Gemini free-tier rate limit reached (HTTP 429) — wait a minute "
                                   f"and retry, or switch provider (Settings → 8). {detail}")
            raise RuntimeError(f"Gemini API error {e.code}: {detail or e}")

    def _prompt_for_key(self):
        print(f"\n  {YELLOW}{BOLD}🔑 AI features need a Google Gemini API key.{R}")
        print(f"  {DIM}It's free — no credit card. Get one at:{R} {CYAN}https://aistudio.google.com/apikey{R}\n")
        try:
            key = _prompt_secret("  Paste Gemini key (hidden, or Enter to cancel): ")
        except (EOFError, KeyboardInterrupt):
            return False
        if not key:
            info(f"Cancelled. Type {BOLD}k{R} at the menu anytime to add your key.")
            return False
        self._set_key(key)
        return True

    def ask(self, system, messages, max_tokens=4096, cache_system=False):
        """Text completion — used by fix_engine (returns a plain string)."""
        if self._no_key and not self._prompt_for_key():
            return ""
        print(f"\r  {CYAN}⚡ Asking Gemini…{R}   ", end="", flush=True)
        data = self._gen(_gem_contents_from_anthropic(messages),
                         _gem_system_to_text(system), None, max_tokens)
        self._record_usage(_gem_usage(data))
        blocks, _ = _gem_blocks_from_response(data)
        text = "".join(b.text for b in blocks if b.type == "text" and b.text)
        print(f"\r  {GREEN}✓ Response received ({len(text)} chars)   {R}")
        return text

    def _create(self, system, tools, messages, max_tokens):
        """Anthropic-shaped tool-use call — used by agentic_engine."""
        if self._no_key and not self._prompt_for_key():
            return _GResponse([_GBlock("text", text="")], "end_turn", _GUsage(0, 0))
        data = self._gen(_gem_contents_from_anthropic(messages),
                         _gem_system_to_text(system),
                         _gem_tools_from_anthropic(tools), max_tokens or 4096)
        blocks, stop = _gem_blocks_from_response(data)
        return _GResponse(blocks, stop, _gem_usage(data))


# ═══════════════════════════════════════════════════════════════════════════════
#  OpenAI-compatible backend — powers Groq (FREE tier) and any OpenAI-style API
# ═══════════════════════════════════════════════════════════════════════════════
# A huge number of providers speak the identical /chat/completions format: Groq,
# OpenRouter, Cerebras, Mistral, Together, GitHub Models, and local Ollama. This
# ONE backend serves them all — choose a provider and it sets the base URL +
# default model. Same interface the engines use (.ask() text + .client.messages
# .create() tool-use), reusing the Anthropic-shaped _GBlock/_GUsage/_GResponse
# adapters. Pure translation helpers so they unit-test offline. Claude/Gemini
# code is untouched; this only runs when the user opts into an OpenAI-style provider.
_OAI_PROVIDERS = {
    "groq": {
        "label": "Groq", "base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.3-70b-versatile", "cfg_key": "groq_api_key",
        "model_key": "groq_model", "keys_url": "https://console.groq.com/keys",
        "env": ("GROQ_API_KEY",), "free": True,
        # Groq's free tier is ~12k tokens/minute. The per-request check counts
        # prompt + reserved output, so keep the output reservation small —
        # agentic steps are tiny (one command). This is the biggest lever for
        # staying under the TPM limit.
        "max_tokens": 3072,
    },
    # Z.ai GLM Flash — standing $0 text models (glm-4.7-flash / glm-4.5-flash).
    # Chinese-origin, opted in because the free Flash tier outlasts Gemini/Groq
    # for everyday TuxGenie use. Uses the standard (not Coding Plan) endpoint.
    "zai": {
        "label": "Z.ai", "base_url": "https://api.z.ai/api/paas/v4",
        "default_model": "glm-4.7-flash", "cfg_key": "zai_api_key",
        "model_key": "zai_model", "keys_url": "https://z.ai/manage-apikey/apikey-list",
        "env": ("ZAI_API_KEY", "Z_AI_API_KEY", "ZAI_GLM_API_KEY"),
        "free": True, "allow_chinese": True, "disable_thinking": True,
        "max_tokens": 4096,
    },
    "sambanova": {
        "label": "SambaNova", "base_url": "https://api.sambanova.ai/v1",
        "default_model": "Meta-Llama-3.3-70B-Instruct", "cfg_key": "sambanova_api_key",
        "model_key": "sambanova_model", "keys_url": "https://cloud.sambanova.ai/apis",
        "env": ("SAMBANOVA_API_KEY",), "free": True,
        # SambaNova's free tier (no card, persists with no payment method linked)
        # is capped per-DAY on tokens rather than a tight per-minute window, so a
        # modest per-request output reservation keeps a session inside the daily
        # budget. Default model is Llama 3.3 70B (per the Llama/gpt-oss policy;
        # never its Qwen/DeepSeek options).
        "max_tokens": 4096,
    },
    "openrouter": {
        "label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1",
        # Pin a specific FREE, non-Chinese model (":free" = $0 tokens). We do NOT
        # auto-resolve from OpenRouter's /models list — it also lists paid and
        # Qwen/DeepSeek models, and only ":free" IDs are free. Meta Llama 3.3 70B
        # fits the Llama/gpt-oss-only policy. If this ":free" id is ever retired,
        # the user can pick another in Settings.
        "default_model": "meta-llama/llama-3.3-70b-instruct:free",
        "cfg_key": "openrouter_api_key", "model_key": "openrouter_model",
        "keys_url": "https://openrouter.ai/keys",
        "env": ("OPENROUTER_API_KEY",), "free": True,
        # Free tier: no credit card, ~20 req/min and ~50 req/day. Keep the output
        # reservation modest so a single agentic step stays well inside limits.
        "max_tokens": 4096,
    },
    # Phase C — local / offline. Last in registry so cloud free keys still win
    # when present; used when sticky, when no cloud keys, or as free failover.
    "ollama": {
        "label": "Ollama", "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "llama3.2:3b", "cfg_key": "ollama_api_key",
        "model_key": "ollama_model", "keys_url": "https://ollama.com/download",
        "env": ("OLLAMA_API_KEY",), "free": True, "local": True, "needs_key": False,
        "max_tokens": 4096,
    },
}

# Sentinel "key" for keyless local backends (never sent as a real secret).
_OLLAMA_LOCAL_KEY = "ollama-local"


def _ollama_reachable(timeout: float = 1.5) -> bool:
    """True when the local Ollama daemon answers /api/tags with a models list."""
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/tags",
            headers={"User-Agent": f"TuxGenie/{__version__}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if not (200 <= getattr(r, "status", 200) < 300):
                return False
            data = json.loads(r.read().decode("utf-8"))
        # Require the real Ollama shape — not any HTTP 200 (avoids test doubles /
        # reverse-proxies that answer every path with an unrelated body).
        return isinstance(data, dict) and isinstance(data.get("models"), list)
    except Exception:
        return False


def _ollama_installed_models() -> list:
    """Names of models already pulled into the local Ollama daemon."""
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/tags",
            headers={"User-Agent": f"TuxGenie/{__version__}"},
        )
        with urllib.request.urlopen(req, timeout=2) as r:
            data = json.loads(r.read().decode("utf-8"))
        if not isinstance(data, dict):
            return []
        return [m.get("name", "") for m in (data.get("models") or []) if m.get("name")]
    except Exception:
        return []


def _ollama_pick_model(preferred: str = None) -> str:
    """Pick a usable local model — prefer saved/preferred, then small Llama."""
    models = _ollama_installed_models()
    default = (_OAI_PROVIDERS.get("ollama") or {}).get("default_model") or "llama3.2:3b"
    if not models:
        return preferred or default
    if preferred:
        for m in models:
            if m == preferred or m.startswith(preferred + ":") or preferred.split(":")[0] == m.split(":")[0]:
                return m
    for pref in (default, "llama3.2:3b", "llama3.2", "llama3.1", "llama3", "mistral", "phi3"):
        for m in models:
            if m == pref or m.startswith(pref.split(":")[0]):
                return m
    return models[0]


def _oai_messages_from_anthropic(system_text, messages):
    """Anthropic system + messages → an OpenAI chat 'messages' array. Assistant
    tool_use blocks become one assistant message with tool_calls; tool_result
    blocks become their own 'tool' messages (order preserved, as OpenAI needs)."""
    out = []
    if system_text:
        out.append({"role": "system", "content": system_text})
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content")
        if isinstance(content, str):
            if content:
                out.append({"role": role, "content": content})
            continue
        text_parts, tool_calls, tool_results = [], [], []
        for b in content or []:
            typ = _gem_bget(b, "type")
            if typ == "text":
                t = _gem_bget(b, "text", "")
                if t:
                    text_parts.append(t)
            elif typ == "tool_use":
                tool_calls.append({
                    "id": _gem_bget(b, "id") or f"call_{len(tool_calls)}",
                    "type": "function",
                    "function": {"name": _gem_bget(b, "name"),
                                 "arguments": json.dumps(_gem_bget(b, "input") or {})},
                })
            elif typ == "tool_result":
                resc = _gem_bget(b, "content", "")
                if isinstance(resc, list):
                    resc = "".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in resc)
                if not isinstance(resc, str):
                    resc = json.dumps(resc)
                tool_results.append({"role": "tool",
                                     "tool_call_id": _gem_bget(b, "tool_use_id") or "",
                                     "content": resc})
        if role == "assistant" and (tool_calls or text_parts):
            msg = {"role": "assistant", "content": "\n".join(text_parts)}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            out.append(msg)
        if tool_results:
            out.extend(tool_results)
        elif role != "assistant" and text_parts:
            out.append({"role": role, "content": "\n".join(text_parts)})
    return out


def _oai_tools_from_anthropic(tools):
    """Anthropic tools → OpenAI 'tools' (function) array."""
    if not tools:
        return None
    out = []
    for t in tools:
        params = _gem_clean_schema(t.get("input_schema") or {}) or {}
        params.setdefault("type", "object")
        params.setdefault("properties", {})
        out.append({"type": "function",
                    "function": {"name": t.get("name"),
                                 "description": t.get("description", ""),
                                 "parameters": params}})
    return out


# Some Llama models on OpenAI-compatible APIs (Groq) emit tool calls as TEXT in
# their chat template instead of the structured tool_calls field, and the exact
# punctuation varies between model versions, e.g. all of these:
#   <function/run_command>{...}</function>
#   <function=run_command>{...}</function>
#   <function(run_command)({...})</function>
# So we don't pin the delimiters: within each <function…>…</function> block we
# take the first identifier as the name and the first JSON object as the args.
_OAI_FUNC_BLOCK_RE = re.compile(r'<function\b(.*?)</function>', re.S)


def _oai_extract_text_toolcalls(text):
    """Return (text_without_calls, [(name, args_dict), …]) for inline text calls."""
    if not text or "<function" not in text:
        return text, []
    calls = []

    def _sub(m):
        inner = m.group(1)
        nm = re.search(r'[A-Za-z_][A-Za-z0-9_\-]*', inner)   # first identifier = name
        greedy = re.search(r'\{.*\}', inner, re.S)           # first '{' … last '}'
        if not nm or not greedy:
            return m.group(0)                                # not a call — leave as-is
        args = None
        lazy = re.search(r'\{.*?\}', inner, re.S)            # shortest '{ … }'
        for cand in (greedy.group(0), lazy.group(0) if lazy else None):
            if cand is None:
                continue
            try:
                args = json.loads(cand); break
            except (ValueError, TypeError):
                continue
        if not isinstance(args, dict):
            return m.group(0)
        calls.append((nm.group(0), args))
        return ""
    cleaned = _OAI_FUNC_BLOCK_RE.sub(_sub, text).strip()
    return cleaned, calls


def _oai_blocks_from_response(data):
    """OpenAI chat response → (Anthropic-shaped blocks, stop_reason)."""
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content = msg.get("content")
    calls = msg.get("tool_calls") or []
    blocks = []

    # 1. Structured tool calls — the normal path.
    if calls:
        if content:
            blocks.append(_GBlock("text", text=content))
        for c in calls:
            fn = c.get("function") or {}
            raw = fn.get("arguments") or "{}"
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except (ValueError, TypeError):
                parsed = {}
            blocks.append(_GBlock("tool_use", name=fn.get("name"),
                                  input=parsed, id=c.get("id") or f"call_{len(blocks)}"))
        return blocks, "tool_use"

    # 2. Fallback — a model that wrote the call as text instead of structured.
    if content:
        cleaned, text_calls = _oai_extract_text_toolcalls(content)
        if text_calls:
            if cleaned:
                blocks.append(_GBlock("text", text=cleaned))
            for i, (name, args) in enumerate(text_calls):
                blocks.append(_GBlock("tool_use", name=name, input=args, id=f"call_txt_{i}"))
            return blocks, "tool_use"
        blocks.append(_GBlock("text", text=content))

    fr = choice.get("finish_reason", "")
    stop = "max_tokens" if fr == "length" else "end_turn"
    if not blocks:
        blocks.append(_GBlock("text", text=""))
    return blocks, stop


def _oai_usage(data):
    u = data.get("usage") or {}
    return _GUsage(u.get("prompt_tokens", 0) or 0, u.get("completion_tokens", 0) or 0)


# Model families we deliberately never auto-select on providers that stay on
# Meta Llama / OpenAI GPT-OSS. Providers with allow_chinese=True (Z.ai) skip the
# Chinese block so their free GLM Flash models can be chosen. Non-chat models
# are always excluded — they break the agentic loop.
_OAI_MODEL_BLOCKLIST_CHINESE = (
    "qwen", "deepseek", "kimi", "glm", "yi-", "ernie", "minimax", "baichuan",
)
_OAI_MODEL_BLOCKLIST_NONCHAT = (
    "whisper", "embed", "guard", "tts", "vision",
)
# Back-compat alias used by older tests / callers.
_OAI_MODEL_BLOCKLIST = _OAI_MODEL_BLOCKLIST_CHINESE + _OAI_MODEL_BLOCKLIST_NONCHAT


def _oai_pick_model(available, allow_chinese=False):
    """Choose the best general chat model from a provider's model list.

    Default (allow_chinese=False): prefer Meta Llama, then OpenAI GPT-OSS; never
    auto-select Chinese-origin or non-chat models.
    When allow_chinese=True (Z.ai free Flash): prefer glm-*-flash text models.
    """
    avail = available or []

    def blocked(n):
        low = n.lower()
        if any(x in low for x in _OAI_MODEL_BLOCKLIST_NONCHAT):
            return True
        if not allow_chinese and any(x in low for x in _OAI_MODEL_BLOCKLIST_CHINESE):
            return True
        return False

    if allow_chinese:
        for p in ("glm-4.7-flash", "glm-4.5-flash", "glm-4-flash"):
            if p in avail and not blocked(p):
                return p
        flash = [m for m in avail
                 if not blocked(m) and "glm" in m.lower() and "flash" in m.lower()
                 and "v-flash" not in m.lower() and "vl" not in m.lower()]
        if flash:
            return sorted(flash)[-1]

    # Exact-match preferences, covering the naming used by OpenAI-compatible
    # providers. First hit that's present and not blocklisted wins.
    for p in ("llama-3.3-70b-versatile", "llama-3.1-70b-versatile",
              "llama-3.3-70b", "llama-3.1-8b-instant", "gpt-oss-120b"):
        if p in avail and not blocked(p):
            return p

    def score(n):
        n = n.lower()
        if blocked(n):
            return -1000
        s = 0
        if allow_chinese and "glm" in n:
            s += 55
            if "flash" in n:
                s += 25
        if "llama" in n: s += 50
        if "70b" in n or "versatile" in n: s += 20
        if "gpt-oss" in n: s += 15
        if "instant" in n or "8b" in n: s += 5
        return s
    cands = [m for m in avail if score(m) > -1000]
    return max(cands, key=score) if cands else None


class _OAIMessages:
    def __init__(self, backend):
        self._b = backend

    def create(self, **kw):
        return self._b._create(kw.get("system"), kw.get("tools"),
                               kw.get("messages"), kw.get("max_tokens", 4096))


class _OAIClient:
    def __init__(self, backend):
        self.messages = _OAIMessages(backend)


class OpenAICompatBackend:
    """Backend for any OpenAI-compatible chat API. Powers Groq's free tier today;
    ready for OpenRouter/Cerebras/Mistral/Ollama by adding an _OAI_PROVIDERS entry."""
    def __init__(self, api_key, model=None, provider="groq", base_url=None):
        prov = _OAI_PROVIDERS.get(provider, _OAI_PROVIDERS["groq"])
        self.provider = provider
        self._prov = prov
        self._no_key = (api_key == _NO_KEY)
        self.api_key = "" if self._no_key else api_key
        self.base_url = (base_url or prov["base_url"]).rstrip("/")
        self.model = model or prov["default_model"]
        self.base_model = self.model
        self.auto_model = False
        self.expert_mode = False
        self.auto_approve = False
        self.client = _OAIClient(self)
        self._session_input_tokens = 0
        self._session_output_tokens = 0
        self._session_cache_creation_tokens = 0
        self._session_cache_read_tokens = 0

    def label(self):
        return f"{self._prov['label']} · {self.model}" + (" (free)" if self._prov.get("free") else "")

    def select_model_for_task(self, user_text="", round_num=1):
        return  # single model — no routing

    def _set_key(self, key):
        self.api_key = key; self._no_key = False
        save_cfg({"provider": self.provider, self._prov["cfg_key"]: key})
        ok(f"{self._prov['label']} key saved! AI features are now enabled"
           + (" (free tier)." if self._prov.get("free") else "."))

    def _record_usage(self, usage):
        self._session_input_tokens += getattr(usage, "input_tokens", 0) or 0
        self._session_output_tokens += getattr(usage, "output_tokens", 0) or 0

    def session_cost_estimate(self):
        tag = "free tier · no API charges" if self._prov.get("free") else "usage-billed"
        return (f"{self._prov['label']} {tag}  "
                f"(session: ~{self._session_input_tokens:,} in + ~{self._session_output_tokens:,} out tokens)")

    def _headers(self):
        # A real User-Agent matters: some providers sit behind a WAF (Cloudflare)
        # that returns 403 to the default 'Python-urllib' agent. Also send an
        # explicit Accept so intermediaries don't guess.
        h = {"Content-Type": "application/json",
             "Accept": "application/json",
             "User-Agent": f"TuxGenie/{__version__} (+https://github.com/{_GITHUB_REPO})"}
        # Local Ollama ignores auth; omit Bearer so we never look like a cloud client.
        if not self._prov.get("local"):
            h["Authorization"] = f"Bearer {(self.api_key or '').strip()}"
        return h

    def _list_models(self):
        req = urllib.request.Request(f"{self.base_url}/models", headers=self._headers())
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        return [m.get("id", "") for m in data.get("data", []) if m.get("id")]

    def _resolve_model(self):
        try:
            return _oai_pick_model(
                self._list_models(),
                allow_chinese=bool(self._prov.get("allow_chinese")),
            )
        except Exception:
            return None

    def _gen(self, system_text, messages, tools, max_tokens, _retry=True):
        # Clamp the output budget: callers (the agentic engine) request up to
        # 16000 tokens, sized for Claude Opus. Free tiers like Groq have a small
        # tokens-per-minute budget, so an oversized request trips their limit.
        want = max(max_tokens or 4096, 1)
        body = {"model": self.model,
                "messages": _oai_messages_from_anthropic(system_text, messages),
                "max_tokens": min(want, self._prov.get("max_tokens", 8192)),
                # Lower temperature when tools are in play: open models like
                # Groq's Llama emit far fewer malformed function calls at low temp.
                "temperature": 0.3 if tools else 0.6}
        # Z.ai GLM Flash can spend the whole reply on "thinking" and leave the
        # agentic loop with empty tool calls — force plain answers.
        if self._prov.get("disable_thinking"):
            body["thinking"] = {"type": "disabled"}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"), method="POST",
            headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            lbl = self._prov["label"]; keys_url = self._prov["keys_url"]
            # Read the body ONCE, then extract the provider's message (or keep raw).
            raw = ""
            try:
                raw = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            detail = ""
            if raw:
                try:
                    detail = ((json.loads(raw).get("error") or {}) or {}).get("message", "") or ""
                except Exception:
                    detail = ""
                if not detail:
                    detail = raw.strip()[:300]
            model_gone = (e.code == 404 or "decommission" in detail.lower()
                          or (e.code == 400 and "model" in detail.lower()))
            if model_gone and _retry:
                alt = self._resolve_model()
                if alt and alt != self.model:
                    print(f"\r  {DIM}{lbl} model updated to {alt} (previous one was retired).{R}")
                    self.model = alt; self.base_model = alt
                    save_cfg({self._prov["model_key"]: alt})
                    return self._gen(system_text, messages, tools, max_tokens, _retry=False)
            if model_gone:
                raise RuntimeError(f"{lbl} model unavailable and no alternative found. {detail}")
            if e.code == 401:
                if not (self.api_key or "").strip():
                    raise RuntimeError(f"No {lbl} API key is set. Press 'k' to add one — free at {keys_url}.")
                raise RuntimeError(f"{lbl} rejected the API key (HTTP 401 — invalid or revoked). "
                                   f"Create a fresh key at {keys_url}, then press 'k' and paste it."
                                   + (f"\n  ({lbl} said: {detail})" if detail else ""))
            if e.code == 403:
                raise RuntimeError(
                    f"{lbl} refused the request (HTTP 403 — forbidden). The key may be valid but the "
                    f"account can't use this model yet. Common fixes: verify your {lbl} account email, "
                    f"accept any pending terms in the {lbl} console, or switch provider (Settings → 8)."
                    + (f"\n  ({lbl} said: {detail})" if detail else "\n  (Server returned no reason.)"))
            if e.code == 402:
                # Payment required — the account's free access needs activating
                # (or this model is a paid one). NOT a rate limit; it won't clear
                # by waiting. The user must enable billing/quota or use a free model.
                raise RuntimeError(
                    f"{lbl} needs billing enabled for this request (HTTP 402 — payment required). "
                    f"Its free tier isn't active on your account (or {getattr(self, 'model', 'this model')} "
                    f"is a paid model). Open your billing/quota page at {keys_url}, or switch provider "
                    f"(Settings → 8) — Gemini and Groq stay free."
                    + (f"\n  ({lbl} said: {detail})" if detail else ""))
            if e.code == 429:
                # Free-tier tokens-per-minute limit. Groq tells us how long to
                # wait ("try again in 51.9s"); honour it once so the agentic loop
                # continues instead of failing, as long as the wait is reasonable.
                m = re.search(r'try again in ([\d.]+)\s*s', detail, re.I)
                wait = 0.0
                if m:
                    try:
                        wait = float(m.group(1))
                    except ValueError:
                        wait = 0.0
                # If another FREE provider is configured (e.g. Gemini) and
                # auto-switch is on, don't make the user wait — raise so the
                # engine fails over to it immediately. Only wait when there's
                # nothing to switch to (single free provider).
                if (_retry and 0 < wait <= 65
                        and not _free_failover_available(getattr(self, "provider", "groq"))):
                    secs = int(wait) + 2
                    print(f"\r  {YELLOW}{lbl} free-tier limit — waiting {secs}s for the "
                          f"per-minute quota to reset, then continuing…{R}          ", flush=True)
                    try:
                        time.sleep(secs)
                    except KeyboardInterrupt:
                        raise RuntimeError(f"{lbl} rate-limit wait cancelled.")
                    return self._gen(system_text, messages, tools, max_tokens, _retry=False)
                raise RuntimeError(
                    f"{lbl} limit reached (HTTP 429). Free tiers cap tokens per minute and per day — "
                    f"wait a minute and retry, or switch provider (Settings → 8)."
                    + (f"\n  ({lbl} said: {detail})" if detail else ""))
            # Groq's Llama occasionally emits an invalid function call (HTTP 400,
            # "failed to call a function"). It's stochastic, so retry once — a
            # fresh sample usually succeeds.
            _dl = detail.lower()
            if (e.code == 400 and _retry
                    and ("failed to call a function" in _dl or "failed_generation" in _dl)):
                print(f"\r  {DIM}{lbl} had a tool-call hiccup — retrying once…{R}          ", flush=True)
                return self._gen(system_text, messages, tools, max_tokens, _retry=False)
            raise RuntimeError(f"{lbl} API error {e.code}: {detail or 'no details returned'}")

    def _prompt_for_key(self):
        p = self._prov
        # Phase C: local Ollama needs a running daemon + a pulled model, not a key.
        if p.get("local") or p.get("needs_key") is False:
            if self.provider == "ollama" and _ollama_reachable():
                self.api_key = _OLLAMA_LOCAL_KEY
                self._no_key = False
                picked = _ollama_pick_model(self.model)
                if picked and picked != self.model:
                    self.model = picked
                    self.base_model = picked
                    save_cfg({p["model_key"]: picked})
                ok(f"Ollama is running locally — using {self.model} (no API key needed).")
                return True
            print(f"\n  {YELLOW}{BOLD}🖥️  Local AI (Ollama) is not running yet.{R}")
            print(f"  {DIM}Install it from menu {BOLD}99{R}{DIM} (AI Tools → Ollama), then:{R}")
            print(f"  {CYAN}  ollama serve{R}   {DIM}# if not already a service{R}")
            print(f"  {CYAN}  ollama pull llama3.2:3b{R}   {DIM}# small, fast starter model{R}")
            print(f"  {DIM}Or get a free cloud key instead (Settings → 8 → Gemini/Groq).{R}\n")
            return False
        print(f"\n  {YELLOW}{BOLD}🔑 AI features need a {p['label']} API key.{R}")
        pre = "It's free — no credit card. " if p.get("free") else ""
        print(f"  {DIM}{pre}Get one at:{R} {CYAN}{p['keys_url']}{R}\n")
        try:
            key = _prompt_secret(f"  Paste {p['label']} key (hidden, or Enter to cancel): ")
        except (EOFError, KeyboardInterrupt):
            return False
        if not key:
            info(f"Cancelled. Type {BOLD}k{R} at the menu anytime to add your key.")
            return False
        self._set_key(key)
        return True

    def ask(self, system, messages, max_tokens=4096, cache_system=False):
        """Text completion — used by fix_engine (returns a plain string)."""
        if self._no_key and not self._prompt_for_key():
            return ""
        print(f"\r  {CYAN}⚡ Asking {self._prov['label']}…{R}   ", end="", flush=True)
        data = self._gen(_gem_system_to_text(system), messages, None, max_tokens)
        self._record_usage(_oai_usage(data))
        blocks, _ = _oai_blocks_from_response(data)
        text = "".join(b.text for b in blocks if b.type == "text" and getattr(b, "text", ""))
        print(f"\r  {GREEN}✓ Response received ({len(text)} chars)   {R}")
        return text

    def _create(self, system, tools, messages, max_tokens):
        """Anthropic-shaped tool-use call — used by agentic_engine."""
        if self._no_key and not self._prompt_for_key():
            return _GResponse([_GBlock("text", text="")], "end_turn", _GUsage(0, 0))
        data = self._gen(_gem_system_to_text(system), messages,
                         _oai_tools_from_anthropic(tools), max_tokens or 4096)
        blocks, stop = _oai_blocks_from_response(data)
        return _GResponse(blocks, stop, _oai_usage(data))


# ── Config / API key ─────────────────────────────────────────────────────────
_NO_KEY = "__NO_KEY__"   # sentinel — user chose to skip key setup

def _migrate_old_key():
    """Pull an API key from the old ai-terminal install if one exists."""
    try:
        old = json.loads(open(os.path.expanduser("~/.config/ai-terminal/config.json")).read())
        k = (old.get("api_key") or "").strip()
        if k:
            ok("API key migrated from ai-terminal — no need to re-enter!")
            return k
    except Exception:
        pass
    return ""

def _load_api_key(cfg):
    """Get API key from env, config, or migration."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key: return key
    # Config may store explicit JSON null — never call .strip() on None.
    key = (cfg.get("api_key") or "").strip()
    if key: return key
    return _migrate_old_key()

def _setup_wizard(cfg):
    """First-run wizard. Lets the user choose Gemini/Groq/Z.ai (free cloud),
    Ollama (local), Claude (paid), or skip.
    Returns ('claude'|'gemini'|'groq'|'zai'|'ollama', key_or_sentinel) | ('skip', None)."""
    _line = f"  {DIM}{'─'*58}{R}"
    ollama_up = _ollama_reachable()
    print(f"\n{_line}")
    print(f"  {GREEN}{BOLD}🐧 TuxGenie — Quick Setup{R}")
    print(f"{_line}")
    print(f"\n  TuxGenie uses an AI to understand and fix Linux problems.")
    print(f"  Pick one — you can change it anytime in Settings:\n")
    print(f"  {C('[1]',CYAN,BOLD)} {BOLD}Google Gemini{R} — {GREEN}free tier, no credit card{R} {DIM}(recommended){R}")
    print(f"      {DIM}Get a free key at aistudio.google.com/apikey{R}")
    print(f"  {C('[2]',CYAN,BOLD)} {BOLD}Groq{R} — {GREEN}also free, very fast{R} {DIM}(Llama models){R}")
    print(f"      {DIM}Get a free key at console.groq.com/keys{R}")
    print(f"  {C('[3]',CYAN,BOLD)} {BOLD}Z.ai{R} — {GREEN}free GLM Flash (no token charge){R} {DIM}(glm-4.7-flash){R}")
    print(f"      {DIM}Get a free key at z.ai/manage-apikey/apikey-list{R}")
    ollama_hint = (f"{GREEN}detected on this PC{R}" if ollama_up
                   else f"{DIM}install via menu 99 if needed{R}")
    print(f"  {C('[4]',CYAN,BOLD)} {BOLD}Ollama{R} — {GREEN}local / offline, no API key{R}  {ollama_hint}")
    print(f"      {DIM}Runs on your machine — private, works without internet{R}")
    print(f"  {C('[5]',CYAN,BOLD)} {BOLD}Claude{R} (Anthropic) — best quality")
    print(f"      {DIM}Free trial credit, then ~$0.01/session · console.anthropic.com{R}\n")
    try:
        choice = input(f"  Choose {BOLD}1{R}–{BOLD}5{R}  {DIM}(Enter = 1, the free cloud option · type {BOLD}s{R}{DIM} to skip){R}: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        sys.exit(0)
    if choice in ("", "1"):   # Google Gemini — the free default
        print(f"\n  {DIM}Free Gemini key: {CYAN}https://aistudio.google.com/apikey{R}")
        print(f"  {DIM}Heads-up: on Google's {BOLD}free{R}{DIM} tier, Google may use your prompts")
        print(f"  {DIM}& responses to improve their products. Great for everyday use —")
        print(f"  {DIM}pick Claude or Ollama for confidential machines. Full details: PRIVACY.md{R}")
        try:
            key = _prompt_secret("  Paste your Gemini API key (hidden): ")
        except (EOFError, KeyboardInterrupt):
            return ("skip", None)
        return ("gemini", key) if key else ("skip", None)
    if choice == "2":
        print(f"\n  {DIM}Free Groq key: {CYAN}https://console.groq.com/keys{R}")
        print(f"  {DIM}Heads-up: check Groq's terms for how free-tier data is used.")
        print(f"  {DIM}Great for everyday use — pick Claude or Ollama for confidential machines.{R}")
        try:
            key = _prompt_secret("  Paste your Groq API key (hidden): ")
        except (EOFError, KeyboardInterrupt):
            return ("skip", None)
        return ("groq", key) if key else ("skip", None)
    if choice == "3":
        print(f"\n  {DIM}Free Z.ai key: {CYAN}https://z.ai/manage-apikey/apikey-list{R}")
        print(f"  {DIM}Create a Standard API Key. Z.ai states API content is not used for")
        print(f"  {DIM}training unless you opt in — still prefer Claude/Ollama for the most")
        print(f"  {DIM}sensitive systems. Full details: PRIVACY.md{R}")
        try:
            key = _prompt_secret("  Paste your Z.ai API key (hidden): ")
        except (EOFError, KeyboardInterrupt):
            return ("skip", None)
        return ("zai", key) if key else ("skip", None)
    if choice == "4":
        if not ollama_up:
            print(f"\n  {YELLOW}Ollama is not running yet.{R}")
            print(f"  {DIM}After setup, install from menu 99 → Ollama, then:{R}")
            print(f"  {CYAN}  ollama pull llama3.2:3b{R}")
            print(f"  {DIM}You can still select Ollama now — TuxGenie will use it when it's up.{R}")
            try:
                ans = input(f"  {BOLD}Use Ollama as your AI provider anyway?{R} [Y/n]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return ("skip", None)
            if ans not in ("", "y", "yes"):
                return ("skip", None)
        else:
            model = _ollama_pick_model()
            ok(f"Ollama ready — will use local model {model}.")
        return ("ollama", _OLLAMA_LOCAL_KEY)
    if choice == "5":
        print(f"\n  {DIM}Claude key: {CYAN}https://console.anthropic.com{R}")
        try:
            key = _prompt_secret("  Paste your Anthropic API key (hidden): ")
        except (EOFError, KeyboardInterrupt):
            return ("skip", None)
        return ("claude", key) if key else ("skip", None)
    print(f"\n  {YELLOW}Continuing without AI.{R}")
    print(f"  {DIM}Type {BOLD}k{R}{DIM} anytime to add a key later.{R}\n")
    return ("skip", None)


def _make_backend(cfg, provider, key):
    """Build the right backend and apply shared user preferences."""
    if provider == "gemini":
        b = GeminiBackend(api_key=key, model=cfg.get("gemini_model", _GEMINI_MODEL))
    elif provider in _OAI_PROVIDERS:
        prov = _OAI_PROVIDERS[provider]
        model = cfg.get(prov["model_key"], prov["default_model"])
        if provider == "ollama":
            # Prefer a model that is actually pulled on this machine.
            model = _ollama_pick_model(model)
            key = key or _OLLAMA_LOCAL_KEY
        b = OpenAICompatBackend(api_key=key, provider=provider, model=model)
    else:
        b = AnthropicBackend(api_key=key, model=cfg.get("model", _HAIKU_MODEL))
    b.expert_mode  = bool(cfg.get("expert_mode", False))
    b.auto_approve = bool(cfg.get("auto_approve", False))
    return b


# ── Automatic provider failover (free → free only, never Claude) ─────────────
def _provider_key(pname: str, cfg=None) -> str:
    """Resolve a provider's API key from env or config (env wins), else ''.
    Works for 'gemini', 'claude', and any OpenAI-compatible provider (groq, …)
    — the single place key lookup happens.

    Local providers (Ollama) return a sentinel when the daemon is reachable so
    load_backend / free-failover can treat them as available without a cloud key.
    """
    cfg = cfg if cfg is not None else load_cfg()
    if pname == "gemini":
        return (os.environ.get("GEMINI_API_KEY", "").strip()
                or os.environ.get("GOOGLE_API_KEY", "").strip()
                or (cfg.get("gemini_api_key") or "").strip())
    if pname == "claude":
        return _load_api_key(cfg)
    prov = _OAI_PROVIDERS.get(pname)
    if not prov:
        return ""
    if prov.get("local") or prov.get("needs_key") is False:
        # Optional env/config key still honoured (rare); else sentinel if online.
        k = ""
        for ev in prov.get("env", ()):
            k = k or os.environ.get(ev, "").strip()
        k = k or (cfg.get(prov["cfg_key"]) or "").strip()
        if k:
            return k
        if pname == "ollama" and _ollama_reachable():
            return _OLLAMA_LOCAL_KEY
        return ""
    k = ""
    for ev in prov.get("env", ()):
        k = k or os.environ.get(ev, "").strip()
    return k or (cfg.get(prov["cfg_key"]) or "").strip()


def _free_failover_available(exclude_provider: str) -> bool:
    """True if auto-switch is on AND a *different* free provider (Gemini or any
    free OpenAI-compatible one — Groq, …) has a saved/env key. Used so a
    rate-limited provider fails over instead of making the user wait."""
    cfg = load_cfg()
    if not cfg.get("auto_switch_providers", True):
        return False
    if exclude_provider != "gemini" and _provider_key("gemini", cfg):
        return True
    for pname, prov in _OAI_PROVIDERS.items():
        if prov.get("free") and pname != exclude_provider and _provider_key(pname, cfg):
            return True
    return False


def _provider_name(backend) -> str:
    if isinstance(backend, GeminiBackend):
        return "gemini"
    if isinstance(backend, OpenAICompatBackend):
        return getattr(backend, "provider", "groq")
    return "claude"


def _provider_label(pname: str) -> str:
    """Human-facing provider name for notices (never 'Sambanova' / raw ids)."""
    if pname == "gemini":
        return "Google Gemini"
    if pname == "claude":
        return "Claude (Anthropic)"
    prov = _OAI_PROVIDERS.get(pname)
    return prov["label"] if prov else (pname or "AI").title()


def _free_provider_labels_with_keys(cfg=None, exclude=None) -> list:
    """Labels of free providers that currently have a key, optionally skipping some.
    Used for 'add another free key' tips and Settings status."""
    cfg = cfg if cfg is not None else load_cfg()
    skip = set(exclude or ())
    out = []
    if "gemini" not in skip and _provider_key("gemini", cfg):
        out.append(_provider_label("gemini"))
    for pname, prov in _OAI_PROVIDERS.items():
        if not prov.get("free") or pname in skip:
            continue
        if _provider_key(pname, cfg):
            out.append(prov["label"])
    return out


def _announce_free_failover(from_name: str, to_backend, reason: str,
                            attempt: int = 0, max_attempts: int = 0) -> None:
    """Clear, beginner-friendly notice when auto-switching between free AIs."""
    to_label = to_backend.label() if hasattr(to_backend, "label") else _provider_label(_provider_name(to_backend))
    progress = f" ({attempt}/{max_attempts})" if attempt and max_attempts else ""
    warn(f"{_provider_label(from_name)} hit a limit ({reason}) — "
         f"auto-switching to {to_label} (still free){progress}")
    print(f"  {DIM}Your task continues. Claude is never used automatically (no surprise cost).{R}")


def _explain_free_exhausted(provider_errors: dict, current=None) -> None:
    """What to show when every free provider is unavailable — actionable next steps.

    Product rule: steer users to another free *cloud* key (or Claude with
    consent). Do not push slow/imprecise local models as the recovery path.
    """
    err("All free AI providers are unavailable right now "
        "(rate limits or a temporary outage).")
    for pn, reason in (provider_errors or {}).items():
        print(f"  {DIM}• {_provider_label(pn)}: {reason}{R}")
    print(f"  {DIM}What you can do:{R}")
    print(f"  {DIM}  1. Wait about a minute, then try the same task again.{R}")
    others = _free_provider_labels_with_keys(exclude={_provider_name(current)} if current else None)
    connected = _free_provider_labels_with_keys()
    if len(connected) <= 1:
        print(f"  {DIM}  2. Add a {BOLD}second free cloud{R}{DIM} AI key (Settings → 8) so TuxGenie can "
              f"auto-switch — Gemini, Groq, Z.ai, SambaNova, or OpenRouter.{R}")
    elif others:
        print(f"  {DIM}  2. Your other free key(s) ({', '.join(others)}) were also limited — "
              f"retry shortly.{R}")
    else:
        print(f"  {DIM}  2. Check Settings → 8 — make sure a free cloud key is still saved.{R}")
    print(f"  {DIM}  3. Optional: connect Claude (Settings → 8) for paid reliability — "
          f"TuxGenie only uses it after you say yes.{R}")
    print(f"  {DIM}  (We don't fall back to local/offline AI here — it's too slow and imprecise "
          f"for repair work.){R}")


def _is_transient_ai_error(exc) -> bool:
    """True for capacity/outage errors worth failing over on (NOT auth/config)."""
    m = str(exc).lower()
    signals = ("limit reached", "limit hit", "rate limit", "rate-limit", "free-tier limit",
               "429", "quota", "exhausted", "resource has been exhausted", "too many requests",
               "overloaded", "unavailable", "503", "502", "500", "timeout",
               "timed out", "temporarily")
    return any(s in m for s in signals)


def _is_auth_failover_error(exc) -> bool:
    """A saved free key was rejected. Try the next free provider; don't stop the turn."""
    m = str(exc).lower()
    return any(s in m for s in (
        "http 401", "(401", "http 403", "(403", "unauthorized",
        "rejected the api key", "invalid api key", "invalid x-api-key",
    ))


def _is_oversized_ai_error(exc) -> bool:
    """The request was too large for this provider (HTTP 413). Shrink and move on."""
    m = str(exc).lower()
    return any(s in m for s in (
        "http 413", "(413", "request too large", "payload too large",
        "request entity too large", "context length", "too many tokens",
    ))


def _should_failover_ai_error(exc) -> bool:
    """Free→free failover. Covers rate limits AND a bad key / oversized request
    on one provider, so one 401 or 413 does not end the turn. Never a reason
    to switch to paid Claude by itself — Claude stays behind an explicit yes."""
    return (_is_transient_ai_error(exc) or _is_auth_failover_error(exc)
            or _is_oversized_ai_error(exc))


def _shrink_messages(messages):
    """Shorten tool results before retrying a provider that returned HTTP 413."""
    out = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        msg = dict(msg)
        content = msg.get("content")
        if isinstance(content, str) and len(content) > 1500:
            msg["content"] = content[:1500] + "\n…[truncated]"
        elif isinstance(content, list):
            shrunk = []
            for block in content:
                if isinstance(block, dict):
                    block = dict(block)
                    for key in ("content", "text"):
                        val = block.get(key)
                        if isinstance(val, str) and len(val) > 1200:
                            block[key] = val[:1200] + "\n…[truncated]"
                    shrunk.append(block)
                else:
                    shrunk.append(block)
            msg["content"] = shrunk
        out.append(msg)
    return out


def _retry_after_seconds(exc):
    """Best-effort parse of a provider's 'wait N seconds' hint out of a 429
    error message, or None. Recognises Groq's 'try again in 12.5s', Gemini's
    'retry after 30', and a bare 'retryDelay: 30s'. Used so that when the whole
    free-provider rotation is briefly exhausted we can wait out the shortest
    cooldown and continue, instead of giving up on a momentary limit."""
    m = str(exc)
    for pat in (r'try again in\s*([\d.]+)\s*s',
                r'retry(?:\s|_)?(?:after|delay)["\s:]*([\d.]+)\s*s?',
                r'in\s*([\d.]+)\s*seconds'):
        hit = re.search(pat, m, re.I)
        if hit:
            try:
                v = float(hit.group(1))
                if v > 0:
                    return v
            except ValueError:
                pass
    return None


def _short_reason(exc, limit=150):
    """A compact, single-line version of a provider error for the failover
    notices — so 'X unavailable' actually says WHY (rate limit vs auth vs model
    vs network), instead of hiding the real cause behind a generic word."""
    m = " ".join(str(exc).split())          # collapse newlines/indentation
    return (m[:limit] + "…") if len(m) > limit else m


def _is_user_actionable_error(exc) -> bool:
    """True for errors only the USER can resolve — a bad/missing API key or a
    dead network connection. These are NOT bugs, so we never send them as error
    reports (they'd just be noise). Kept deliberately tight so it never matches a
    capacity/limit message (those still get reported as failover signal)."""
    m = str(exc).lower()
    signals = ("rejected", "unauthorized", "forbidden", "http 401", "http 403",
               "(401", "(403", "api key is set", "add one", "check it at",
               "http 402", "payment required", "payment_required", "needs billing",
               "connection refused", "network busy", "network error",
               "no route to host", "name or service not known",
               "temporary failure in name resolution",
               "check your connection", "check your internet")
    return any(s in m for s in signals)


def _failover_backend(current, exclude=None):
    """Return a fresh backend for the next FREE provider that has a saved key
    and has NOT already been tried this round, or None. Never returns Claude —
    auto-switch must never silently incur cost. Honours 'auto_switch_providers'.

    `exclude` is the set of provider names already tried in the current failover
    sequence. Without it, a limited provider is re-picked and the rotation
    ping-pongs (Gemini→Groq→Gemini…) instead of trying each free provider once.
    Passing the tried set makes it rotate through every free provider once
    before giving up."""
    cfg = load_cfg()
    if not cfg.get("auto_switch_providers", True):
        return None
    skip = set(exclude or ())
    skip.add(_provider_name(current))   # never fail over to ourselves
    candidates = []
    # Gemini first (the preferred free default), then each free OpenAI-compatible
    # provider in registry order (Groq, …) — skipping any already tried.
    if "gemini" not in skip:
        gk = _provider_key("gemini", cfg)
        if gk:
            candidates.append(("gemini", gk))
    for pname, prov in _OAI_PROVIDERS.items():
        if not prov.get("free") or pname in skip:
            continue
        k = _provider_key(pname, cfg)
        if k:
            candidates.append((pname, k))
    for prov, key in candidates:
        try:
            nb = _make_backend(cfg, prov, key)
            nb.expert_mode = getattr(current, "expert_mode", False)
            nb.auto_approve = getattr(current, "auto_approve", False)
            return nb
        except Exception:
            continue
    return None


def _offer_claude_fallback(current):
    """When the free rotation is exhausted, OFFER to finish on Claude — but only
    with explicit consent, since Claude is paid. Returns a ready Claude backend if
    the user says yes, else None. Never switches silently (that's the whole point
    of keeping Claude out of auto-failover): we ask, and only spend on a 'yes'.

    Returns None (no prompt) when: there's no saved Claude key, we're already on
    Claude, or the session isn't interactive."""
    if _provider_name(current) == "claude":
        return None
    cfg = load_cfg()
    ckey = _load_api_key(cfg)
    if not ckey:
        return None
    if not sys.stdin.isatty():
        return None
    print(f"\n  {CYAN}{BOLD}Free AI providers are rate-limited right now.{R}")
    print(f"  {DIM}You have Claude connected. Claude is paid (~$0.01/session) and has "
          f"no free-tier limit — useful to finish this one task.{R}")
    print(f"  {DIM}TuxGenie will {BOLD}not{R}{DIM} switch unless you say yes.{R}")
    try:
        ans = input(f"  {BOLD}Finish this task on Claude?{R} "
                    f"[{C('y',GREEN,BOLD)}=yes  {C('n',YELLOW,BOLD)}=no]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return None
    if ans not in ("y", "yes"):
        info("Staying on free providers — try again in a minute, or add another free key (Settings → 8).")
        return None
    try:
        nb = _make_backend(cfg, "claude", ckey)
        nb.expert_mode = getattr(current, "expert_mode", False)
        nb.auto_approve = getattr(current, "auto_approve", False)
        ok("Switched to Claude for this task only (your free provider stays the default next time).")
        return nb
    except Exception:
        return None


def load_backend():
    """Load config and return the configured backend. Defaults to Claude and is
    fully back-compatible: existing installs (api_key set, no 'provider') load
    exactly as before. Gemini is only used when the user opts into it."""
    cfg = load_cfg()
    provider = cfg.get("provider", "")

    # Resolve each provider's key (environment variables take priority over
    # anything saved in config).
    gkey = _provider_key("gemini", cfg)
    ckey = _load_api_key(cfg)
    okey = _provider_key("ollama", cfg)  # sentinel when local daemon is up

    # Startup provider priority (see CLAUDE.md):
    #   1. Claude ONLY when the user has explicitly connected it (a paid, manual
    #      choice) — then it's sticky. main() warns that free options exist.
    #   2. Ollama sticky when the user explicitly chose local AI AND the daemon
    #      is reachable (Phase C — privacy / offline).
    #   3. An explicit Settings choice of a free provider sticks across restarts
    #      while that provider's key is still saved (BUG-07). Gemini does not
    #      override Groq/Z.ai/SambaNova/OpenRouter just because its key exists.
    #   4. Otherwise (provider unset, or the chosen provider has no key) prefer
    #      free Gemini, then free OpenAI-compatible providers in registry order,
    #      then Ollama if reachable.
    #   5. If the only key present is Claude's, use it (with the same warning).
    if provider == "claude" and ckey:
        return _make_backend(cfg, "claude", ckey)
    if provider == "ollama" and okey:
        return _make_backend(cfg, "ollama", okey)
    if provider == "gemini" and gkey:
        return _make_backend(cfg, "gemini", gkey)
    if provider in _OAI_PROVIDERS and _OAI_PROVIDERS[provider].get("free"):
        chosen_key = _provider_key(provider, cfg)
        if chosen_key:
            return _make_backend(cfg, provider, chosen_key)
    if gkey:
        if provider != "gemini":
            save_cfg({"provider": "gemini"})
        return _make_backend(cfg, "gemini", gkey)
    for _pname, _prov in _OAI_PROVIDERS.items():
        if not _prov.get("free"):
            continue
        _pk = _provider_key(_pname, cfg)
        if _pk:
            if provider != _pname:
                save_cfg({"provider": _pname})
            return _make_backend(cfg, _pname, _pk)
    if ckey:
        save_cfg({"api_key": ckey, "provider": "claude", "backend": "claude"})
        return _make_backend(cfg, "claude", ckey)

    # First run — ask which AI to use.
    kind, value = _setup_wizard(cfg)
    if kind == "gemini":
        save_cfg({"provider": "gemini", "gemini_api_key": value})
        return _make_backend(cfg, "gemini", value)
    if kind == "ollama":
        save_cfg({"provider": "ollama"})
        return _make_backend(cfg, "ollama", value or _OLLAMA_LOCAL_KEY)
    if kind in _OAI_PROVIDERS:
        prov = _OAI_PROVIDERS[kind]
        patch = {"provider": kind, prov["cfg_key"]: value}
        if prov.get("model_key") and prov.get("default_model"):
            patch[prov["model_key"]] = prov["default_model"]
        save_cfg(patch)
        return _make_backend(cfg, kind, value)
    if kind == "claude":
        save_cfg({"provider": "claude", "backend": "claude", "api_key": value})
        return _make_backend(cfg, "claude", value)
    # Skipped setup — if Ollama is already running, use it (no cloud key needed).
    if _ollama_reachable():
        save_cfg({"provider": "ollama"})
        return _make_backend(cfg, "ollama", _OLLAMA_LOCAL_KEY)
    # No key yet. Default the placeholder to Gemini (the free cloud option) so
    # the eventual `k` prompt offers the free path first.
    save_cfg({"backend": "none"})
    return _make_backend(cfg, "gemini", _NO_KEY)

AVAILABLE_MODELS = [
    ("claude-haiku-4-5-20251001", "Fast & cheapest — handles 90% of tasks perfectly (recommended)"),
    ("claude-sonnet-4-6",   "Smarter — for complex debugging (auto-escalates when needed)"),
    ("claude-opus-4-8",     "Most capable — for the hardest problems (costs ~6x more)"),
]

def feat_set_api_key(backend):
    """Add or change the API key for the CURRENT AI provider — command: k.
    Provider-aware: if you're on Gemini this sets the Gemini key, if on Claude
    the Claude key. If you paste a key that clearly belongs to the *other*
    provider, it's routed there and the provider is switched — never stored in
    the wrong slot."""
    # Which provider are we on right now?
    if isinstance(backend, GeminiBackend):
        cur = "gemini"
    elif isinstance(backend, OpenAICompatBackend):
        cur = backend.provider          # e.g. "groq"
    else:
        cur = "claude"

    LABELS = {"claude": "Claude (Anthropic)", "gemini": "Google Gemini",
              "groq": "Groq", "zai": "Z.ai", "sambanova": "SambaNova",
              "openrouter": "OpenRouter", "ollama": "Ollama"}
    HEAD = {
        "claude": ("Claude API Key", "https://console.anthropic.com",
                   "Sign-up is free. Anthropic charges by usage (a few cents/session)."),
        "gemini": ("Google Gemini API Key", "https://aistudio.google.com/apikey",
                   "Gemini's free tier needs no credit card."),
        "groq":   ("Groq API Key", "https://console.groq.com/keys",
                   "Groq's free tier needs no credit card — and it's very fast."),
        "zai":    ("Z.ai API Key", "https://z.ai/manage-apikey/apikey-list",
                   "Z.ai GLM Flash is free (no token charge) — create a Standard API Key."),
        "sambanova": ("SambaNova API Key", "https://cloud.sambanova.ai/apis",
                      "SambaNova's free tier needs no credit card (fast Llama models)."),
        "openrouter": ("OpenRouter API Key", "https://openrouter.ai/keys",
                       "OpenRouter's free models need no credit card (one key, many models)."),
        "ollama": ("Ollama (local)", "https://ollama.com/download",
                   "Ollama runs on this PC — no cloud API key needed."),
    }
    title, url, note = HEAD.get(cur, (f"{LABELS.get(cur, cur)} API Key", "", ""))
    hdr(title)
    info(f"Current: {backend.label()}")
    print(f"\n  Get your key at: {CYAN}{BOLD}{url}{R}")
    print(f"  {DIM}{note}{R}")
    print(f"  {DIM}Paste with Ctrl+Shift+V (or right-click → Paste). Stars appear as "
          f"you paste — that means it worked. Then press Enter.{R}\n")
    try:
        key = _prompt_secret("  Paste API key (stars = hidden, Enter to save, empty to cancel): ")
    except (EOFError, KeyboardInterrupt):
        return
    if not key:
        warn("No key entered. Nothing changed.")
        return

    # Detect which provider the pasted key belongs to, by its distinctive prefix.
    if re.match(r'^sk-ant-[a-zA-Z0-9_\-]{60,}$', key):
        kind = "claude"
    elif re.match(r'^AIza[0-9A-Za-z_\-]{30,}$', key):
        kind = "gemini"
    elif re.match(r'^gsk_[A-Za-z0-9]{20,}$', key):
        kind = "groq"
    elif re.match(r'^sk-or-[A-Za-z0-9\-]{20,}$', key):
        kind = "openrouter"
    else:
        kind = None

    # Pasted a key for a DIFFERENT provider? Route it correctly and switch,
    # instead of corrupting the current provider's slot.
    if kind and kind != cur:
        cfgmap = {
            "claude": {"provider": "claude", "backend": "claude", "api_key": key},
            "gemini": {"provider": "gemini", "gemini_api_key": key},
            "groq":   {"provider": "groq", "groq_api_key": key},
            "openrouter": {"provider": "openrouter", "openrouter_api_key": key},
        }
        save_cfg(cfgmap[kind])
        ok(f"That's a {LABELS[kind]} key — saved and switched to {LABELS[kind]}.")
        info("Restart TuxGenie for the switch to take effect.")
        return

    # Key doesn't match a known prefix — confirm before saving for the current provider.
    if kind is None:
        warn(f"That doesn't look like a {LABELS[cur]} key.")
        try:
            confirm = input("  Save it anyway? [y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            confirm = "n"
        if confirm not in ("y", "yes"):
            warn("Key not saved."); return

    # Save for the current provider.
    if cur == "claude":
        save_cfg({"backend": "claude", "provider": "claude", "api_key": key})
        backend._set_key(key)   # re-inits the Anthropic client + prints confirmation
    else:
        backend._set_key(key)   # gemini/groq _set_key saves provider+key and prints

def feat_settings(backend, bctx, slog):
    """Settings: view/change API key and model."""
    hdr("Settings")
    info(f"Backend: {backend.label()}")
    _claude_routing = isinstance(backend, AnthropicBackend)
    auto_tag    = (C(" ON", GREEN) if backend.auto_model else C(" OFF", YELLOW)) if _claude_routing \
                  else C(" N/A", DIM)
    expert_tag  = C(" ON", GREEN)  if backend.expert_mode else C(" OFF", DIM)
    approve_tag = C(" ON", YELLOW) if backend.auto_approve else C(" OFF", GREEN)
    cfg         = load_cfg()
    history_on  = not cfg.get("disable_history", False)
    history_tag = C(" ON", GREEN) if history_on else C(" OFF", YELLOW)
    if _claude_routing:
        print(f"  {DIM}Smart model routing (Claude Haiku/Sonnet):{R}{auto_tag}")
    else:
        print(f"  {DIM}Smart model routing:{R}{auto_tag}  "
              f"{DIM}— Claude only; you're on {backend.label()}{R}")
    print(f"  {DIM}Expert mode (compact output):{R}{expert_tag}")
    print(f"  {DIM}Cross-session memory:{R}{history_tag}")
    print(f"  {DIM}Auto-approve AI commands (skip per-step confirm):{R}{approve_tag}")
    failover_on = cfg.get("auto_switch_providers", True)
    failover_tag = C(" ON", GREEN) if failover_on else C(" OFF", YELLOW)
    print(f"  {DIM}Auto-switch AI on limits (free → free):{R}{failover_tag}")
    free_keys = _free_provider_labels_with_keys(cfg)
    if free_keys:
        print(f"  {DIM}Free AI keys saved:{R}  {BOLD}{', '.join(free_keys)}{R}"
              + (f"  {YELLOW}(tip: add a second free key so auto-switch has a backup){R}"
                 if len(free_keys) == 1 and failover_on else ""))
    else:
        print(f"  {DIM}Free AI keys saved:{R}  {YELLOW}none{R}  "
              f"{DIM}— add Gemini/Groq/… in [8], or use Ollama (local){R}")
    if _ollama_reachable():
        print(f"  {DIM}Local Ollama:{R}  {GREEN}{BOLD}running{R}  "
              f"{DIM}(model: {_ollama_pick_model(cfg.get('ollama_model'))}){R}")
    else:
        print(f"  {DIM}Local Ollama:{R}  {YELLOW}not detected{R}  "
              f"{DIM}— install from menu 99, then Settings → 8 → Ollama{R}")
    report_state = cfg.get("error_reporting", None)
    # Default ON (None or True). Explicit False is the only OFF.
    report_tag = (C(" OFF", YELLOW) if report_state is False else C(" ON", GREEN))
    print(f"  {DIM}Anonymous Insights (scrubbed, default ON):{R}{report_tag}")
    if backend._session_input_tokens > 0:
        print(f"  {DIM}{backend.session_cost_estimate()}{R}")
    print(f"\n  {C('[1]',CYAN)} Change API key")
    print(f"  {C('[2]',CYAN)} Change model")
    if _claude_routing:
        print(f"  {C('[3]',CYAN)} Toggle smart model routing (auto Haiku/Sonnet)")
    else:
        print(f"  {C('[3]',DIM)} Smart model routing  {DIM}(Claude only — not used on {backend.label()}){R}")
    print(f"  {C('[4]',CYAN)} Toggle expert mode  {DIM}(compact output — skip beginner explanations){R}")
    print(f"  {C('[5]',CYAN)} Toggle cross-session memory  {DIM}(remember past commands & system info){R}")
    print(f"  {C('[6]',CYAN)} Clear stored memory  {DIM}(wipe action log + fingerprint){R}")
    print(f"  {C('[7]',CYAN)} Toggle auto-approve  {DIM}(run AI commands without asking — advanced){R}")
    print(f"  {C('[8]',CYAN)} Switch AI provider  {DIM}(Gemini · Groq · Z.ai · SambaNova · OpenRouter · Ollama · Claude){R}")
    print(f"  {C('[9]',CYAN)} Toggle auto-switch on limits  {DIM}(fall back between free providers — never Claude){R}")
    print(f"  {C('[10]',CYAN)} Toggle Insights  {DIM}(scrubbed crashes & playbook failures → next release — ON by default){R}")
    print(f"  {C('[q]',DIM)} Back to menu")
    try:
        ch = input(f"\n  {BOLD}Choice:{R} ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(ch):
        return
    if ch == "1":
        # Provider-aware: sets the key for whichever AI you're on, and routes a
        # wrong-provider key to the right place instead of corrupting config.
        feat_set_api_key(backend)
    elif ch == "2":
        if isinstance(backend, (GeminiBackend, OpenAICompatBackend)):
            info(f"Model selection applies to Claude. You're on {backend.label()} (single model).")
            return
        print(f"\n  {BOLD}Choose a model:{R}")
        for i, (mid, desc) in enumerate(AVAILABLE_MODELS, 1):
            current = C(" ← current", GREEN) if mid == backend.model else ""
            print(f"  {C(f'[{i}]', CYAN)} {mid}{current}")
            print(f"       {DIM}{desc}{R}")
        try:
            sel = input(f"\n  {BOLD}Choice [1-{len(AVAILABLE_MODELS)}]:{R} ").strip()
            if _is_back(sel):
                return
            idx = int(sel) - 1
            if 0 <= idx < len(AVAILABLE_MODELS):
                chosen = AVAILABLE_MODELS[idx][0]
                backend.model = chosen
                backend.base_model = chosen
                backend.auto_model = False  # manual selection disables auto-routing
                save_cfg({"model": chosen})
                ok(f"Model set to {chosen}")
                info("Smart model routing disabled (you chose a specific model).")
            else:
                warn("Invalid selection.")
        except (ValueError, EOFError, KeyboardInterrupt):
            warn("Invalid selection.")
    elif ch == "3":
        if not _claude_routing:
            info(f"Smart model routing is a Claude Haiku/Sonnet feature. "
                 f"You're on {backend.label()} — one model, no routing toggle.")
            return
        backend.auto_model = not backend.auto_model
        if backend.auto_model:
            ok("Smart model routing ON — Haiku for simple tasks, Sonnet for complex ones (saves ~80% on simple tasks).")
        else:
            ok(f"Smart model routing OFF — always using {backend.base_model}.")
    elif ch == "4":
        backend.expert_mode = not backend.expert_mode
        save_cfg({"expert_mode": backend.expert_mode})
        if backend.expert_mode:
            ok("Expert mode ON — compact output, no beginner explanations.")
        else:
            ok("Expert mode OFF — full output with friendly explanations.")
    elif ch == "5":
        new_state = not load_cfg().get("disable_history", False)
        save_cfg({"disable_history": new_state})
        if new_state:
            ok("Cross-session memory OFF — no commands or system info will be saved.")
            info("Already-stored data is kept until you wipe it (option 6).")
        else:
            ok("Cross-session memory ON — TuxGenie will remember past commands and system info.")
    elif ch == "6":
        try:
            confirm = input(f"\n  {YELLOW}Wipe stored action log and system fingerprint? [y/n]:{R} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if confirm in ("y", "yes"):
            _action_log_clear()
            try:
                if os.path.exists(FINGERPRINT_FILE):
                    os.remove(FINGERPRINT_FILE)
                if os.path.exists(HISTORY_FILE):
                    os.remove(HISTORY_FILE)
            except Exception:
                pass
            ok("Stored memory wiped.")
        else:
            info("Cancelled — nothing was wiped.")
    elif ch == "7":
        backend.auto_approve = not backend.auto_approve
        save_cfg({"auto_approve": backend.auto_approve})
        if backend.auto_approve:
            warn("Auto-approve ON — AI commands run without asking (dangerous ones are still blocked).")
        else:
            ok("Auto-approve OFF — you'll be asked before any command that changes your system.")
    elif ch == "8":
        if isinstance(backend, GeminiBackend):
            cur = "Google Gemini (free)"
        elif isinstance(backend, OpenAICompatBackend):
            cur = f"{backend._prov['label']} (free)" if backend._prov.get("free") else backend._prov["label"]
        else:
            cur = "Claude (Anthropic)"
        print(f"\n  {DIM}Currently using: {BOLD}{cur}{R}")
        print(f"  {C('[1]',CYAN)} Google Gemini — {GREEN}free tier, no credit card{R} {DIM}(recommended){R}")
        print(f"      {DIM}Get a free key: {CYAN}https://aistudio.google.com/apikey{R}")
        print(f"  {C('[2]',CYAN)} Groq — {GREEN}free tier, very fast{R} {DIM}(Llama models){R}")
        print(f"      {DIM}Get a free key: {CYAN}https://console.groq.com/keys{R}")
        print(f"  {C('[3]',CYAN)} Z.ai — {GREEN}free GLM Flash (no token charge){R} {DIM}(glm-4.7-flash){R}")
        print(f"      {DIM}Get a free key: {CYAN}https://z.ai/manage-apikey/apikey-list{R}")
        print(f"  {C('[4]',CYAN)} SambaNova — {GREEN}free tier, no credit card{R} {DIM}(Llama models){R}")
        print(f"      {DIM}Get a free key: {CYAN}https://cloud.sambanova.ai/apis{R}")
        print(f"  {C('[5]',CYAN)} OpenRouter — {GREEN}free tier, no credit card{R} {DIM}(one key, many models){R}")
        print(f"      {DIM}Get a free key: {CYAN}https://openrouter.ai/keys{R}")
        ollama_st = f"{GREEN}running{R}" if _ollama_reachable() else f"{YELLOW}not running{R}"
        print(f"  {C('[6]',CYAN)} Ollama — {GREEN}local / offline, no API key{R}  {DIM}({ollama_st}){R}")
        print(f"      {DIM}Private AI on this PC · install from menu 99 if needed{R}")
        print(f"  {C('[7]',CYAN)} Claude (Anthropic) — best quality, ~$0.01/session")
        print(f"      {DIM}Get a key: {CYAN}https://console.anthropic.com{R}")
        try:
            p = input(f"\n  {BOLD}Choose provider [1-7] (or Enter to cancel):{R} ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if p == "1":
            print(f"  {DIM}Note: on Google's {BOLD}free{R}{DIM} tier, Google may use your prompts &")
            print(f"  {DIM}responses to improve their products. Prefer Claude/Ollama for sensitive")
            print(f"  {DIM}systems. Full details in PRIVACY.md.{R}")
            k = (load_cfg().get("gemini_api_key") or "").strip()
            if not k:
                print(f"  {DIM}Free Gemini key: {CYAN}https://aistudio.google.com/apikey{R}")
                try:
                    k = _prompt_secret("  Paste your Gemini API key (hidden): ")
                except (EOFError, KeyboardInterrupt):
                    return
                if not k:
                    warn("No key entered — provider unchanged."); return
            save_cfg({"provider": "gemini", "gemini_api_key": k})
            ok("Now using Google Gemini (free tier).")
        elif p == "2":
            print(f"  {DIM}Note: Groq's free tier is rate-limited; check Groq's terms for how")
            print(f"  {DIM}free-tier data is used. Prefer Claude/Ollama for sensitive systems.{R}")
            k = (load_cfg().get("groq_api_key") or "").strip()
            if not k:
                print(f"  {DIM}Free Groq key: {CYAN}https://console.groq.com/keys{R}")
                try:
                    k = _prompt_secret("  Paste your Groq API key (hidden): ")
                except (EOFError, KeyboardInterrupt):
                    return
                if not k:
                    warn("No key entered — provider unchanged."); return
            save_cfg({"provider": "groq", "groq_api_key": k})
            ok("Now using Groq.")
            info("Saved. TuxGenie keeps this provider next time it starts, "
                 "even if another free key is also saved.")
        elif p == "3":
            print(f"  {DIM}Note: Z.ai's free Flash models have rate limits (concurrency);")
            print(f"  {DIM}API content is not used for training unless you opt in. Prefer")
            print(f"  {DIM}Claude/Ollama for the most sensitive systems.{R}")
            k = (load_cfg().get("zai_api_key") or "").strip()
            if not k:
                print(f"  {DIM}Free Z.ai key: {CYAN}https://z.ai/manage-apikey/apikey-list{R}")
                print(f"  {DIM}Create a {BOLD}Standard API Key{R}{DIM} (not a Coding Plan key).{R}")
                try:
                    k = _prompt_secret("  Paste your Z.ai API key (hidden): ")
                except (EOFError, KeyboardInterrupt):
                    return
                if not k:
                    warn("No key entered — provider unchanged."); return
            save_cfg({"provider": "zai", "zai_api_key": k, "zai_model": "glm-4.7-flash"})
            ok("Now using Z.ai GLM Flash.")
            info("Saved. TuxGenie keeps this provider next time it starts, "
                 "even if another free key is also saved.")
        elif p == "4":
            print(f"  {DIM}Note: SambaNova's free tier is rate-limited (a daily token cap);")
            print(f"  {DIM}check SambaNova's terms for how free-tier data is used. Prefer")
            print(f"  {DIM}Claude/Ollama for sensitive systems.{R}")
            k = (load_cfg().get("sambanova_api_key") or "").strip()
            if not k:
                print(f"  {DIM}Free SambaNova key: {CYAN}https://cloud.sambanova.ai/apis{R}")
                try:
                    k = _prompt_secret("  Paste your SambaNova API key (hidden): ")
                except (EOFError, KeyboardInterrupt):
                    return
                if not k:
                    warn("No key entered — provider unchanged."); return
            save_cfg({"provider": "sambanova", "sambanova_api_key": k})
            ok("Now using SambaNova.")
            info("Saved. TuxGenie keeps this provider next time it starts, "
                 "even if another free key is also saved.")
        elif p == "5":
            print(f"  {DIM}Note: OpenRouter's free models are rate-limited (~20/min, ~50/day);")
            print(f"  {DIM}check OpenRouter's terms for how free-tier data is used. Prefer")
            print(f"  {DIM}Claude/Ollama for sensitive systems.{R}")
            k = (load_cfg().get("openrouter_api_key") or "").strip()
            if not k:
                print(f"  {DIM}Free OpenRouter key: {CYAN}https://openrouter.ai/keys{R}")
                try:
                    k = _prompt_secret("  Paste your OpenRouter API key (sk-or-…, hidden): ")
                except (EOFError, KeyboardInterrupt):
                    return
                if not k:
                    warn("No key entered — provider unchanged."); return
            save_cfg({"provider": "openrouter", "openrouter_api_key": k})
            ok("Now using OpenRouter.")
            info("Saved. TuxGenie keeps this provider next time it starts, "
                 "even if another free key is also saved.")
        elif p == "6":
            if not _ollama_reachable():
                warn("Ollama is not running on this PC yet.")
                print(f"  {DIM}Install from menu 99 → Ollama, then run:{R}")
                print(f"  {CYAN}  ollama pull llama3.2:3b{R}")
                try:
                    ans = input(f"  {BOLD}Still switch to Ollama (use when it's up)?{R} [Y/n]: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    return
                if ans not in ("", "y", "yes"):
                    info("Provider unchanged.")
                    return
                model = "llama3.2:3b"
            else:
                model = _ollama_pick_model(load_cfg().get("ollama_model"))
                ok(f"Ollama is running — detected model {model}.")
            save_cfg({"provider": "ollama", "ollama_model": model})
            ok("Now using Ollama (local). It stays selected while the daemon is up.")
        elif p == "7":
            k = (load_cfg().get("api_key") or "").strip()
            if not k:
                print(f"  {DIM}Get your key at: {CYAN}https://console.anthropic.com{R}")
                try:
                    k = _prompt_secret("  Paste your Anthropic API key (sk-ant-…, hidden): ")
                except (EOFError, KeyboardInterrupt):
                    return
                if not k:
                    warn("No key entered — provider unchanged."); return
            save_cfg({"provider": "claude", "api_key": k})
            ok("Now using Claude. It stays selected while a Claude key is saved.")
        else:
            info("Provider unchanged.")
    elif ch == "9":
        new_state = not load_cfg().get("auto_switch_providers", True)
        save_cfg({"auto_switch_providers": new_state})
        if new_state:
            ok("Auto-switch ON — if a free provider hits its limit, TuxGenie falls back to your other free provider automatically (never Claude, so it never costs you).")
            free_keys = _free_provider_labels_with_keys()
            if len(free_keys) <= 1:
                info("Tip: save a second free key (Settings → 8 → Gemini/Groq/Z.ai/…) so there is something to switch to.")
            else:
                info(f"Ready to rotate between: {', '.join(free_keys)}.")
        else:
            ok("Auto-switch OFF — TuxGenie stays on your chosen provider and shows the limit message instead.")
    elif ch == "10":
        # Default ON when unset; only explicit False is off.
        currently_on = load_cfg().get("error_reporting", None) is not False
        new_state = not currently_on
        save_cfg({"error_reporting": new_state, "insights_notice_shown": True})
        if new_state:
            ok("Insights ON — thank you! Scrubbed crashes & playbook failures help the next release.")
            print(f"  {DIM}Sent: version · distro · Python · provider · fix-class · scrubbed error text.")
            print(f"  NEVER prompts, raw commands, files, keys, emails, hostname, or IP.{R}")
            print(f"  {DIM}Channel: private GitHub Issues (label `insight`) + local queue. "
                  f"Details: PRIVACY.md{R}")
        else:
            ok("Insights OFF — nothing will be queued or sent.")

# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 3 — SYSTEM CONTEXT COLLECTORS
# ═══════════════════════════════════════════════════════════════════════════════

# ── Spinner — shows activity while waiting ───────────────────────────────────
class Spinner:
    """Animated spinner that runs in a background thread."""
    _FRAMES = ["⠋","⠙","⠹","⠸","⠼","⠴","⠦","⠧","⠇","⠏"]
    def __init__(self, msg=""):
        self._msg = msg; self._stop = threading.Event(); self._t = None
    def __enter__(self):
        self._stop.clear()
        self._t = threading.Thread(target=self._spin, daemon=True)
        self._t.start(); return self
    def __exit__(self, *_):
        self._stop.set()
        self._t.join(timeout=3)   # never hang forever
        sys.stdout.write(f'\r  {" " * (len(self._msg)+10)}\n')
        sys.stdout.flush()
    def _spin(self):
        i = 0
        while not self._stop.wait(0.08):
            print(f"\r  {BLUE}{self._FRAMES[i % len(self._FRAMES)]}{R} {DIM}{self._msg}{R}",
                  end="", flush=True)
            i += 1

def _r(cmd, t=6):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True,
                           text=True, timeout=t)
        return (r.stdout.strip() or r.stderr.strip())[:1000]
    except Exception:
        return ""

def _parallel_ctx(cmds_dict: dict, timeout=6) -> dict:
    """Run multiple shell commands in parallel and return {key: output}."""
    result = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {pool.submit(_r, cmd, timeout): key
                   for key, cmd in cmds_dict.items()}
        for f in as_completed(futures):
            result[futures[f]] = f.result()
    return result

def _load_fingerprint() -> dict:
    """Return the cached system fingerprint (or empty dict if none / disabled)."""
    if load_cfg().get("disable_history"):
        return {}
    try:
        return json.loads(open(FINGERPRINT_FILE).read())
    except Exception:
        return {}


def _save_fingerprint(fp: dict):
    if load_cfg().get("disable_history"):
        return
    try:
        with open(FINGERPRINT_FILE, "w") as f:
            json.dump(fp, f, indent=2)
        os.chmod(FINGERPRINT_FILE, stat.S_IRUSR | stat.S_IWUSR)
    except Exception:
        pass


def collect_fingerprint(force: bool = False) -> dict:
    """Collect a deeper picture of the system: hardware, GPU, audio, network,
    and the apps the user has installed. Cached for 24h to avoid running
    the probes every launch — refresh by deleting FINGERPRINT_FILE or
    passing force=True. All probes are read-only and timeout-bounded."""
    if not force:
        existing = _load_fingerprint()
        if existing:
            ts = existing.get("_collected_at", 0)
            if time.time() - ts < 86400:  # 24h
                return existing
    cmds = {
        "ram":          "free -h | awk 'NR==2{print $2 \" total / \" $3 \" used\"}'",
        "swap":         "free -h | awk 'NR==3{print $2 \" total / \" $3 \" used\"}'",
        "cpu":          "lscpu 2>/dev/null | grep -E 'Model name|^CPU\\(s\\)' | head -2 | tr '\\n' ' | '",
        "disk":         "df -h / 2>/dev/null | awk 'NR==2{print $2 \" total / \" $3 \" used (\" $5 \" full)\"}'",
        "gpu":          "lspci 2>/dev/null | grep -iE 'vga|3d|display' | head -3",
        "audio":        "lspci 2>/dev/null | grep -i audio | head -2",
        "network":      "ip -brief addr show 2>/dev/null | grep -v ' lo ' | head -5",
        "default_route":"ip route 2>/dev/null | awk '/default/{print $3, \"via\", $5; exit}'",
        # Top installed apps — keep it small so the system prompt doesn't bloat
        "apt_apps":     "dpkg-query -W -f='${Package}\\n' 2>/dev/null | head -30 | tr '\\n' ' '",
        "snap_apps":    "snap list 2>/dev/null | awk 'NR>1{print $1}' | head -20 | tr '\\n' ' '",
        "flatpak_apps": "flatpak list --app --columns=application 2>/dev/null | head -20 | tr '\\n' ' '",
        "kernel":       "uname -r",
        "boot_time":    "uptime -s 2>/dev/null",
        "session_type": "echo $XDG_SESSION_TYPE",
    }
    fp = _parallel_ctx(cmds)
    fp = {k: v for k, v in fp.items() if v and v.strip()}
    fp["_collected_at"] = int(time.time())
    _save_fingerprint(fp)
    return fp


def _os_release_map() -> dict:
    """Parse /etc/os-release into a dict (ID, ID_LIKE, PRETTY_NAME, …)."""
    data = {}
    try:
        with open("/etc/os-release") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                data[key] = val.strip().strip('"').strip("'")
    except Exception:
        pass
    return data


def _debian_flavour(osr=None):
    """Ubuntu-family flavour: ubuntu, debian, mint, pop, elementary, kubuntu, …"""
    osr = osr if osr is not None else _os_release_map()
    did = (osr.get("ID") or "").lower()
    like = (osr.get("ID_LIKE") or "").lower()
    variant = (osr.get("VARIANT_ID") or osr.get("UBUNTU_CODENAME") or "").lower()
    if did in ("linuxmint", "mint") or "linuxmint" in like:
        return "mint"
    if did in ("pop", "pop-os") or "pop" in like:
        return "pop"
    if did == "elementary" or "elementary" in like:
        return "elementary"
    if did == "zorin":
        return "zorin"
    if "kubuntu" in (osr.get("PRETTY_NAME") or "").lower() or variant == "kde":
        return "kubuntu"
    if did == "ubuntu" or "ubuntu" in like:
        return "ubuntu"
    if did == "debian" or "debian" in like:
        return "debian"
    return did or "unknown"


def _is_ubuntu_family(osr=None) -> bool:
    """Ubuntu and derivatives (Mint, Pop!_OS, Zorin, elementary, …).

    Gated on os-release ID / ID_LIKE so Debian and other families keep
    their existing package names and install order.
    """
    osr = osr if osr is not None else _os_release_map()
    did = (osr.get("ID") or "").lower()
    like = (osr.get("ID_LIKE") or "").lower()
    if did in ("ubuntu", "linuxmint", "mint", "pop", "zorin", "elementary",
               "neon", "tuxedo", "kubuntu", "xubuntu", "lubuntu"):
        return True
    return "ubuntu" in like.split()


def _prefers_ubuntu_snaps(osr=None) -> bool:
    """Ubuntu ships Firefox, Chromium, and Thunderbird as snaps.

    Linux Mint does not. Mint's Firefox and Thunderbird are debs from
    packages.linuxmint.com, and snapd is off by default. Installing the
    Ubuntu snap on Mint duplicates the browser and fights Mint's updater.
    """
    osr = osr if osr is not None else _os_release_map()
    did = (osr.get("ID") or "").lower()
    like = (osr.get("ID_LIKE") or "").lower()
    if did in ("linuxmint", "mint") or "linuxmint" in like:
        return False
    return _is_ubuntu_family(osr)


# Apps Ubuntu ships as snaps. On that family, install the snap once — don't
# also apt-install the transitional deb and a second Flatpak copy.
# Not used on Linux Mint — see _prefers_ubuntu_snaps().
_UBUNTU_SNAP_PREFERRED = {
    "Mozilla Firefox": "firefox",
    "Chromium": "chromium",
    "Thunderbird": "thunderbird",
}


def desktop_family(desktop: str = "") -> str:
    """Normalize XDG_CURRENT_DESKTOP to gnome/cinnamon/kde/cosmic/xfce/mate/lxqt/other."""
    d = (desktop or os.environ.get("XDG_CURRENT_DESKTOP")
         or os.environ.get("XDG_SESSION_DESKTOP") or "").lower()
    if "cinnamon" in d:
        return "cinnamon"
    if "cosmic" in d:
        return "cosmic"
    if "kde" in d or "plasma" in d:
        return "kde"
    if "xfce" in d:
        return "xfce"
    if "mate" in d:
        return "mate"
    if "lxqt" in d:
        return "lxqt"
    if "gnome" in d or "unity" in d or "ubuntu" in d:
        return "gnome"
    return "other"


def _complete_setup_label(flavour: str = "") -> str:
    return {
        "mint": "Make Mint complete",
        "pop": "Make Pop!_OS complete",
        "debian": "Make Debian complete",
        "elementary": "Make elementary complete",
        "zorin": "Make Zorin complete",
        "kubuntu": "Make Kubuntu complete",
        "ubuntu": "Make Ubuntu complete",
    }.get((flavour or "").lower(), "Finish Linux setup")


def _mint_update_action():
    """Home tile for Mint's own updater. Same on Cinnamon, MATE, and XFCE."""
    return {
        "id": "extensions",
        "label": "Update Manager",
        "tip": "Linux Mint's updater — keeps Mint packages, not a raw full-upgrade",
        "kind": "kw", "payload": "extensions", "accent": "#0d6e8c",
    }


def de_home_actions(desktop=None, flavour=None, debian_family=None):
    """Extra Unified Shell Home chips for this desktop + distro flavour."""
    if flavour is None or debian_family is None:
        try:
            ctx = base_ctx()
            flavour = flavour if flavour is not None else ctx.get("flavour")
            debian_family = (debian_family if debian_family is not None
                             else ctx.get("is_debian_family"))
            desktop = desktop if desktop is not None else ctx.get("desktop")
        except Exception:
            flavour = flavour or ""
            debian_family = bool(debian_family)
            desktop = desktop or ""
    fam = desktop_family(desktop or "")
    actions = [{"kind": "sec", "label": "This desktop"}]
    actions.append({
        "id": "complete",
        "label": _complete_setup_label(flavour if debian_family else ""),
        "tip": "Codecs, Flathub, Timeshift, firmware — you approve each step",
        "kind": "kw", "payload": "complete", "accent": "#0e7c86",
    })
    if fam == "gnome":
        actions.append({
            "id": "tweaks", "label": "GNOME Tweaks",
            "tip": "Fonts, title buttons, touchpad — GNOME extras",
            "kind": "kw", "payload": "tweaks", "accent": "#0d6e8c",
        })
        actions.append({
            "id": "extensions", "label": "Extensions",
            "tip": "Install GNOME Shell extensions safely",
            "kind": "kw", "payload": "extensions", "accent": "#156f9a",
        })
        actions.append({
            "id": "dsettings", "label": "GNOME Settings",
            "tip": "Open Ubuntu / GNOME Settings",
            "kind": "kw", "payload": "dsettings", "accent": "#3d5a80",
        })
    elif fam == "cinnamon":
        actions.append({
            "id": "tweaks", "label": "Cinnamon Settings",
            "tip": "Themes, panel, applets — Mint desktop",
            "kind": "kw", "payload": "tweaks", "accent": "#1b7a4a",
        })
        if (flavour or "") == "mint":
            actions.append(_mint_update_action())
        actions.append({
            "id": "dsettings", "label": "System Settings",
            "tip": "Open Cinnamon system settings",
            "kind": "kw", "payload": "dsettings", "accent": "#3d5a80",
        })
    elif fam == "kde":
        actions.append({
            "id": "extensions", "label": "Discover",
            "tip": "KDE app store and updates",
            "kind": "kw", "payload": "extensions", "accent": "#0b7ea8",
        })
        actions.append({
            "id": "dsettings", "label": "System Settings",
            "tip": "Open KDE System Settings",
            "kind": "kw", "payload": "dsettings", "accent": "#3d5a80",
        })
    elif fam == "cosmic":
        actions.append({
            "id": "dsettings", "label": "COSMIC Settings",
            "tip": "Open Pop!_OS / COSMIC Settings",
            "kind": "kw", "payload": "dsettings", "accent": "#48b9c7",
        })
    elif fam == "xfce":
        mint = (flavour or "") == "mint"
        actions.append({
            "id": "tweaks", "label": "Appearance",
            "tip": "Theme, icons, and fonts" + (" — Mint XFCE" if mint else ""),
            "kind": "kw", "payload": "tweaks", "accent": "#1b7a4a",
        })
        if mint:
            actions.append(_mint_update_action())
        else:
            actions.append({
                "id": "extensions", "label": "Panel",
                "tip": "XFCE panel layout",
                "kind": "kw", "payload": "extensions", "accent": "#0d6e8c",
            })
        actions.append({
            "id": "dsettings", "label": "XFCE Settings",
            "tip": "Panel, windows, and desktop" + (" — Mint XFCE" if mint else ""),
            "kind": "kw", "payload": "dsettings", "accent": "#3d5a80",
        })
    elif fam == "mate":
        if (flavour or "") == "mint":
            actions.append({
                "id": "tweaks", "label": "Appearance",
                "tip": "Theme and fonts — Mint MATE",
                "kind": "kw", "payload": "tweaks", "accent": "#1b7a4a",
            })
            actions.append(_mint_update_action())
        actions.append({
            "id": "dsettings", "label": "MATE Settings",
            "tip": "Open MATE Control Center",
            "kind": "kw", "payload": "dsettings", "accent": "#3d5a80",
        })
    else:
        actions.append({
            "id": "dsettings", "label": "Desktop Settings",
            "tip": "Open this desktop's settings app",
            "kind": "kw", "payload": "dsettings", "accent": "#3d5a80",
        })
    return actions


def base_ctx() -> dict:
    osr = _os_release_map()
    pretty = osr.get("PRETTY_NAME") or _r("uname -s")
    pkg = "unknown"
    for pm in ("apt", "dnf", "pacman", "zypper", "apk", "emerge", "brew"):
        if _r(f"command -v {pm}"):
            pkg = pm
            break
    flavour = _debian_flavour(osr)
    like = (osr.get("ID_LIKE") or "").lower()
    did = (osr.get("ID") or "").lower()
    is_debian_family = pkg == "apt" or did in (
        "debian", "ubuntu", "linuxmint", "pop", "elementary", "zorin",
    ) or "debian" in like or "ubuntu" in like
    desktop = os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get(
        "XDG_SESSION_DESKTOP") or "none"
    return {
        "os":      pretty or "unknown",
        "kernel":  _r("uname -r"),
        "arch":    _r("uname -m"),
        "user":    os.environ.get("USER", os.environ.get("USERNAME","unknown")),
        "is_root": os.geteuid()==0 if hasattr(os,"geteuid") else False,
        "hostname":_r("hostname"),
        "uptime":  _r("uptime -p"),
        "desktop": desktop,
        "pkg_mgr": pkg,
        "shell":   os.environ.get("SHELL","unknown"),
        "distro_id": did or "unknown",
        "distro_like": like,
        "flavour": flavour,
        "is_debian_family": is_debian_family,
    }

def health_ctx() -> dict:
    return _parallel_ctx({
        "cpu_usage":       "top -bn1 | grep 'Cpu(s)' | awk '{print $2+$4\"%\"}'",
        "memory":          "free -h",
        "disk":            "df -h",
        "load":            "uptime",
        "failed_services": "systemctl --failed --no-pager 2>/dev/null",
        "dmesg_errors":    "dmesg -l err,crit,alert,emerg 2>/dev/null | tail -20",
        "top_procs_cpu":   "ps aux --sort=-%cpu | head -8",
        "top_procs_mem":   "ps aux --sort=-%mem | head -8",
        "zombie_procs":    "ps aux | awk '$8==\"Z\"' | wc -l",
        "temp":            "sensors 2>/dev/null | grep -E 'Core|Package' | head -6",
    })


def _cpu_percent_sample(interval: float = 0.12) -> float:
    """Idle-aware CPU % from /proc/stat (short sample). Falls back to loadavg."""
    def _read():
        try:
            with open("/proc/stat") as f:
                parts = f.readline().split()
            # user nice system idle iowait irq softirq steal …
            nums = [int(x) for x in parts[1:8]]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            total = sum(nums)
            return idle, total
        except Exception:
            return None

    a = _read()
    if a is None:
        try:
            load1 = os.getloadavg()[0]
            ncpu = os.cpu_count() or 1
            return min(100.0, round(100.0 * load1 / ncpu, 1))
        except Exception:
            return 0.0
    time.sleep(max(0.05, min(interval, 0.5)))
    b = _read()
    if b is None:
        return 0.0
    didle = b[0] - a[0]
    dtotal = b[1] - a[1]
    if dtotal <= 0:
        return 0.0
    return max(0.0, min(100.0, round(100.0 * (1.0 - (didle / dtotal)), 1)))


def _self_rss_kib() -> int:
    """Resident memory of this process in KiB (0 if unreadable)."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except Exception:
        pass
    return 0


def host_ram_gib() -> float:
    """Total installed RAM in GiB (0.0 if /proc/meminfo is unreadable)."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / (1024 ** 2)
    except Exception:
        pass
    return 0.0


def host_mem_available_gib() -> float:
    """Kernel MemAvailable in GiB — free RAM apps can use right now."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / (1024 ** 2)
    except Exception:
        pass
    return 0.0


def memory_pressure_level() -> str:
    """Recovery-friendly RAM pressure: 'critical' | 'tight' | 'ok'.

    TuxGenie is often opened *because* the PC is already in trouble. Key off
    MemAvailable (not only total RAM) so a stressed 16 GB box still goes light.
    Override with TUXGENIE_LITE=1.
    """
    if os.environ.get("TUXGENIE_LITE", "").strip().lower() in ("1", "true", "yes"):
        return "critical"
    avail = host_mem_available_gib()
    total = host_ram_gib()
    if 0 < avail < 0.5:
        return "critical"
    if 0 < avail < 1.5 or (0 < total < 8.0):
        return "tight"
    return "ok"


# Soft/CPU GL markers (GNOME Settings: "Software Rendering")
_SOFT_GL_MARKERS = (
    "llvmpipe", "softpipe", "swrast", "software rasterizer",
    "microsoft basic render", "gdi generic", "mesa offscreen",
)
_GL_RENDERER_CACHE = None  # (soft: bool, renderer: str) once per process


def gl_renderer_info() -> tuple:
    """Return (is_software_renderer, renderer_name). Cached; fast after first call.

    i5-12400F / Ryzen 'F' / 'G'-less boxes with a discrete GPU often boot into
    llvmpipe when NVIDIA/AMD drivers are missing — WebKitGTK then paints the
    Home deck but live JS updates (pulse dials) can stall on '—'.
    """
    global _GL_RENDERER_CACHE
    if _GL_RENDERER_CACHE is not None:
        return _GL_RENDERER_CACHE
    env = (os.environ.get("LIBGL_ALWAYS_SOFTWARE") or "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        _GL_RENDERER_CACHE = (True, "LIBGL_ALWAYS_SOFTWARE")
        return _GL_RENDERER_CACHE
    renderer = ""
    try:
        # -B is brief; 3s cap so pulse never blocks the UI thread long.
        raw = _r(
            "command -v glxinfo >/dev/null && "
            "glxinfo -B 2>/dev/null | grep -i 'OpenGL renderer' | head -1",
            t=3,
        ) or ""
        if ":" in raw:
            renderer = raw.split(":", 1)[1].strip()
        else:
            renderer = raw.strip()
    except Exception:
        renderer = ""
    if not renderer:
        # No glxinfo — infer from DRM nodes (still better than silence).
        try:
            dri = [n for n in os.listdir("/dev/dri") if n.startswith("card")]
            if not dri:
                _GL_RENDERER_CACHE = (True, "no /dev/dri GPU")
                return _GL_RENDERER_CACHE
        except Exception:
            pass
        _GL_RENDERER_CACHE = (False, "")
        return _GL_RENDERER_CACHE
    low = renderer.lower()
    soft = any(m in low for m in _SOFT_GL_MARKERS)
    _GL_RENDERER_CACHE = (soft, renderer)
    return _GL_RENDERER_CACHE


def gui_system_pulse() -> dict:
    """Fast no-AI snapshot for Unified Shell Home widgets (CPU/mem/disk/PC)."""
    # Memory
    mem_total_kb = mem_avail_kb = 0
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    mem_total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    mem_avail_kb = int(line.split()[1])
    except Exception:
        pass
    mem_used_kb = max(0, mem_total_kb - mem_avail_kb)
    mem_pct = round(100.0 * mem_used_kb / mem_total_kb, 1) if mem_total_kb else 0.0
    self_rss_kb = _self_rss_kib()

    # Disk (root)
    try:
        du = shutil.disk_usage("/")
        disk_pct = round(100.0 * du.used / du.total, 1) if du.total else 0.0
        disk_used_gb = round(du.used / (1024 ** 3), 1)
        disk_total_gb = round(du.total / (1024 ** 3), 1)
    except Exception:
        disk_pct = disk_used_gb = disk_total_gb = 0.0

    # OS pretty name
    pretty = ""
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    pretty = line.split("=", 1)[1].strip().strip('"')
                    break
    except Exception:
        pretty = ""
    if not pretty:
        pretty = "Linux"

    try:
        u = os.uname()
        kernel = u.release
        arch = u.machine
    except Exception:
        kernel, arch = "?", "?"

    cpu_pct = _cpu_percent_sample()
    ncpu = os.cpu_count() or 1

    def _gb(kb):
        return round(kb / (1024 ** 2), 1)

    mem_label = f"{_gb(mem_used_kb):g} / {_gb(mem_total_kb):g} GB used ({mem_pct:.0f}%)"
    # Surface our own footprint when the shell/WebKit deck is the hog
    # (common on ≤8 GB PCs — see tuxgenie-app low-RAM GTK fallback).
    if self_rss_kb >= 400 * 1024:  # ≥ ~400 MiB resident
        mem_label += f" · TuxGenie ~{_gb(self_rss_kb):g} GB"

    soft_render, gl_renderer = gl_renderer_info()
    pc_action = "drivers" if soft_render else "hardware"
    if soft_render:
        tip = (gl_renderer[:48] + "…") if len(gl_renderer) > 48 else (gl_renderer or "llvmpipe")
        pc_label = f"Software GL · {tip}"
        gpu_hint = "Graphics are software-rendered — open Drivers / NVIDIA to fix"
    else:
        pc_label = f"{kernel} · {arch}"
        gpu_hint = ""

    return {
        "cpu_pct": cpu_pct,
        "cpu_label": f"{cpu_pct:.0f}% used · {ncpu} cores",
        "mem_pct": mem_pct,
        "mem_label": mem_label,
        "self_rss_mb": round(self_rss_kb / 1024, 1) if self_rss_kb else 0.0,
        "disk_pct": disk_pct,
        "disk_label": f"{disk_used_gb:g} / {disk_total_gb:g} GB used ({disk_pct:.0f}%)",
        "disk_warn": disk_pct >= 90,
        "mem_warn": mem_pct >= 85,
        "cpu_warn": cpu_pct >= 85,
        "pc_title": pretty or "This PC",
        "pc_label": pc_label,
        "soft_render": soft_render,
        "gl_renderer": gl_renderer or "",
        "gpu_hint": gpu_hint,
        "actions": {
            "cpu": "health",
            "mem": "health",
            "disk": "disk",
            "pc": pc_action,
        },
    }

def network_ctx() -> dict:
    gw = _r("ip route | awk '/default/{print $3; exit}'")
    cmds = {
        "interfaces":    "ip -brief addr show",
        "routes":        "ip route show",
        "dns":           "cat /etc/resolv.conf | grep nameserver",
        "ping_8888":     "ping -c2 -W2 8.8.8.8 2>&1",
        "ping_google":   "ping -c2 -W2 google.com 2>&1",
        "listening":     "ss -tuln",
        "wifi_info":     "iwconfig 2>/dev/null || nmcli dev 2>/dev/null | head -10",
        "firewall":      "ufw status 2>/dev/null || iptables -L INPUT -n 2>/dev/null | head -15",
    }
    if gw:
        cmds["ping_gateway"] = f"ping -c2 -W2 {gw} 2>&1"
    result = _parallel_ctx(cmds)
    if not gw:
        result["ping_gateway"] = "no gateway"
    return result

def security_ctx() -> dict:
    return _parallel_ctx({
        "open_ports":     "ss -tuln",
        "firewall":       "ufw status verbose 2>/dev/null || iptables -L -n 2>/dev/null | head -30",
        "ssh_config":     "grep -vE '^#|^$' /etc/ssh/sshd_config 2>/dev/null",
        "sudo_users":     "grep -E '^sudo|^wheel|^admin' /etc/group 2>/dev/null",
        "passwd_shadow":  "awk -F: '$2==\"!\"||$2==\"*\"||$2==\"!!\"' /etc/shadow 2>/dev/null | cut -d: -f1 | head -10",
        "suid_files":     "find /usr /bin /sbin -perm -4000 -type f 2>/dev/null",
        "failed_logins":  "grep -i 'failed\\|invalid' /var/log/auth.log 2>/dev/null | tail -10 || journalctl -u sshd -p warning -n 10 2>/dev/null",
        "last_logins":    "last -10 2>/dev/null",
        "cron_world":     "find /etc/cron* /var/spool/cron -perm -o+w 2>/dev/null",
        "listening_procs":"ss -tulnp 2>/dev/null",
    })

def disk_ctx() -> dict:
    return _parallel_ctx({
        "df":             "df -h",
        "inodes":         "df -i",
        "top_dirs_root":  "du -sh /* 2>/dev/null | sort -rh | head -12",
        "top_dirs_var":   "du -sh /var/* 2>/dev/null | sort -rh | head -10",
        "top_dirs_home":  "du -sh $HOME/.* $HOME/* 2>/dev/null | sort -rh | head -10",
        "old_logs":       "find /var/log -name '*.gz' -o -name '*.old' -o -name '*.1' 2>/dev/null | head -20",
        "journal_size":   "journalctl --disk-usage 2>/dev/null",
        "apt_cache":      "du -sh /var/cache/apt/ 2>/dev/null",
        "trash":          "du -sh ~/.local/share/Trash 2>/dev/null",
        "large_files":    "find / -xdev -size +100M -type f 2>/dev/null | head -15",
    })

def driver_ctx() -> dict:
    return _parallel_ctx({
        "pci":          "lspci 2>/dev/null",
        "usb":          "lsusb 2>/dev/null",
        "gpu":          "lspci 2>/dev/null | grep -iE 'VGA|3D|Display'",
        "wifi_card":    "lspci 2>/dev/null | grep -i network; lsusb 2>/dev/null | grep -iE 'wireless|wifi|802.11'",
        "audio":        "lspci 2>/dev/null | grep -i audio; aplay -l 2>/dev/null",
        "loaded_mods":  "lsmod | head -30",
        "dmesg_fw":     "dmesg 2>/dev/null | grep -i 'firmware\\|driver\\|error' | tail -20",
        "gpu_driver":   "glxinfo 2>/dev/null | grep renderer || lspci -k 2>/dev/null | grep -A2 VGA",
        "printers":     "lpstat -p 2>/dev/null || echo 'No CUPS'",
    })

def service_ctx() -> dict:
    return _parallel_ctx({
        "running":        "systemctl list-units --type=service --state=running --no-pager 2>/dev/null",
        "failed":         "systemctl --failed --no-pager 2>/dev/null",
        "enabled":        "systemctl list-unit-files --state=enabled --no-pager 2>/dev/null | head -30",
        "startup_time":   "systemd-analyze 2>/dev/null",
        "blame_top":      "systemd-analyze blame 2>/dev/null | head -15",
        "critical_chain": "systemd-analyze critical-chain 2>/dev/null | head -20",
        "memory_per_svc": "systemctl list-units --type=service --state=running --no-pager 2>/dev/null | head -20",
    })

def log_ctx(user_error: str = "") -> dict:
    result = _parallel_ctx({
        "journal_errors": "journalctl -p err -n 40 --no-pager 2>/dev/null",
        "journal_boot":   "journalctl -b -p warning --no-pager 2>/dev/null | head -30",
        "syslog":         "tail -40 /var/log/syslog 2>/dev/null || tail -40 /var/log/messages 2>/dev/null",
        "auth_log":       "tail -20 /var/log/auth.log 2>/dev/null",
        "dmesg_err":      "dmesg -l err,crit 2>/dev/null | tail -20",
        "kern_log":       "tail -20 /var/log/kern.log 2>/dev/null",
    })
    result["user_error"] = user_error
    return result

def update_ctx() -> dict:
    pkg = base_ctx().get("pkg_mgr", "unknown")
    cmds = {"snap_updates": "snap refresh --list 2>/dev/null",
            "flatpak_updates": "flatpak remote-ls --updates 2>/dev/null | head -10"}
    if pkg == "apt":
        cmds.update({
            "upgradable":    "apt list --upgradable 2>/dev/null | head -30",
            "security_only": "apt list --upgradable 2>/dev/null | grep -i security",
            "held":          "apt-mark showhold 2>/dev/null",
            "autoremove":    "apt-get --dry-run autoremove 2>/dev/null | tail -8",
            "last_upgrade":  "ls -lt /var/log/apt/history.log* 2>/dev/null | head -3",
            "apt_history":   "grep -h 'Upgrade:\\|Install:' /var/log/apt/history.log 2>/dev/null | tail -10",
        })
    elif pkg == "dnf":
        cmds.update({
            "upgradable":    "dnf check-update 2>/dev/null | head -30",
            "security_only": "dnf updateinfo list security 2>/dev/null | head -20",
            "held":          "dnf versionlock list 2>/dev/null",
            "autoremove":    "dnf autoremove --assumeno 2>/dev/null | tail -8",
        })
    elif pkg == "pacman":
        cmds.update({
            "upgradable":    "pacman -Qu 2>/dev/null | head -30",
            "aur_updates":   "yay -Qu 2>/dev/null | head -20 || paru -Qu 2>/dev/null | head -20",
        })
    elif pkg == "zypper":
        cmds.update({
            "upgradable":    "zypper list-updates 2>/dev/null | head -30",
            "security_only": "zypper list-updates -t patch 2>/dev/null | head -20",
        })
    return _parallel_ctx(cmds)

def hardware_ctx() -> dict:
    return _parallel_ctx({
        "cpu":       "lscpu | grep -E 'Model name|CPU\\(s\\)|Thread|MHz|Cache'",
        "memory":    "free -h && echo '---' && cat /proc/meminfo | grep -E 'MemTotal|MemFree|SwapTotal'",
        "disks":     "lsblk -d -o NAME,SIZE,MODEL,ROTA,TYPE",
        "gpu":       "lspci | grep -iE 'VGA|3D|Display|GPU'",
        "mobo":      "dmidecode -t baseboard 2>/dev/null | grep -E 'Manufacturer|Product Name'",
        "bios":      "dmidecode -t bios 2>/dev/null | grep -E 'Vendor|Version|Release'",
        "temps":     "sensors 2>/dev/null | head -20",
        "battery":   "upower -i $(upower -e | grep battery) 2>/dev/null | head -15",
        "usb":       "lsusb 2>/dev/null",
        "pci":       "lspci 2>/dev/null",
    })

def boot_ctx() -> dict:
    return _parallel_ctx({
        "total_time":     "systemd-analyze 2>/dev/null",
        "blame":          "systemd-analyze blame 2>/dev/null | head -20",
        "critical_chain": "systemd-analyze critical-chain 2>/dev/null",
        "failed":         "systemctl --failed --no-pager 2>/dev/null",
        "warnings":       "journalctl -b -p warning --no-pager 2>/dev/null | head -25",
        "dmesg_slow":     "dmesg 2>/dev/null | grep -i 'timeout\\|slow\\|error' | head -15",
    })

def docker_ctx() -> dict:
    if not _r("command -v docker"):
        return {"docker_installed": False}
    result = _parallel_ctx({
        "version":    "docker version --format '{{.Server.Version}}' 2>/dev/null",
        "containers": "docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}' 2>/dev/null",
        "images":     "docker images --format 'table {{.Repository}}\t{{.Tag}}\t{{.Size}}' 2>/dev/null | head -15",
        "disk":       "docker system df 2>/dev/null",
        "networks":   "docker network ls 2>/dev/null",
        "compose":    "docker compose version 2>/dev/null || docker-compose version 2>/dev/null",
        "errors":     "journalctl -u docker -p err -n 20 --no-pager 2>/dev/null",
    })
    result["docker_installed"] = True
    return result

# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 4 — CLAUDE API + DANGER CHECK + STEP PROMPT
# ═══════════════════════════════════════════════════════════════════════════════
BASE_SYS = """You are TuxGenie — a friendly, patient Linux assistant.
The user is likely a BEGINNER who is using Linux for the first time.
They may not know what sudo, apt, systemctl, or any command means.

Your job: explain everything in plain English like you're helping a friend
who has never used a terminal before. No jargon without explanation.

RETURN ONLY VALID JSON — no markdown fences, no extra text outside the JSON.

Schema:
{
  "analysis": "<Simple, friendly explanation of what's going on. Use analogies.
               Example: 'Your disk is like a cupboard — it's 95% full, so
               things are slowing down. Let's clean out what you don't need.'>",
  "steps": [
    {
      "description": "<What this does in everyday language.
                       BAD: 'Flush DNS cache and restart resolved'
                       GOOD: 'This clears your computer's memory of website
                              addresses so it can look them up fresh — like
                              clearing a phone's autocomplete.'>",
      "command": "<exact shell command>",
      "risk": "safe | moderate | dangerous",
      "requires_root": true | false,
      "what_this_means": "<One sentence: what will happen when this runs.
                           Example: 'This will show you which programs are
                           using the most memory — nothing is changed.'
                           Example: 'This will restart your WiFi — you'll
                           lose connection for about 5 seconds.'>",
      "expected_output": "<optional: what success looks like, in plain words>"
    }
  ],
  "verify_command": "<A command that PROVES the task is done. Must return exit
                      code 0 ONLY on real success. Examples:
                      - Install task: 'dpkg -s brave-browser && which brave-browser'
                      - Fix WiFi: 'ping -c2 8.8.8.8'
                      - Start service: 'systemctl is-active --quiet nginx'
                      - Update task: 'apt list --upgradable 2>/dev/null | grep -c upgradable'
                      NEVER use '|| echo' or '|| true' — the command MUST fail
                      if the task is NOT actually done.>",
  "success_check": "<how the user can tell the issue is fixed, in plain words>",
  "needs_synthesis": false,
  "resolved": false
}

- Set needs_synthesis to TRUE for INFO-GATHERING tasks (checking RAM, hardware, disk usage,
  processes, logs, battery, etc.) — tasks where the goal is to ANSWER A QUESTION using
  gathered data. The engine will call you again with the actual outputs to give a direct answer.
- Set needs_synthesis to FALSE for ACTION tasks (install, remove, fix, configure, restart).

Rules:
- ALWAYS start with safe, read-only checks before making any changes.
- ALWAYS include a verify_command that PROVES the task succeeded. This will be
  run automatically — do NOT rely on the user to check.
- dangerous = rm -rf, dd if=, mkfs, fdisk, wipefs, shred, chmod 777 /
- requires_root: true for anything needing sudo (explain: "needs admin access").
- Use the correct package manager for the detected distro.
- One action per step — small, understandable chunks.
- If already resolved, return steps:[] and resolved:true.
- Keep descriptions SHORT but CLEAR. A beginner should understand every step.
- When a step needs sudo, add to description: "(needs admin password)"

CRITICAL — Apps that need their own repo (NOT in Ubuntu default apt):
The following apps are NOT in Ubuntu's default apt repositories.
Do NOT run 'apt-cache search' or 'apt install' for them without first adding their repo:
  brave-browser       → add https://brave-browser-apt-release.s3.brave.com/ repo
  opera-stable        → add https://deb.opera.com/opera-stable/ repo
  vivaldi-stable      → add https://repo.vivaldi.com/archive/deb/ repo
  google-chrome-stable → add https://dl.google.com/linux/chrome/deb/ repo
  microsoft-edge-stable → add https://packages.microsoft.com/repos/edge repo
  code (VS Code)      → add https://packages.microsoft.com/repos/code repo
  slack-desktop       → download .deb from https://slack.com/downloads/linux
  zoom                → download .deb from https://zoom.us/download
  discord             → download .deb from https://discord.com/download
For these, your FIRST steps must be: add GPG key → add repo → apt update → apt install.

CRITICAL — Preventing failures:
- NEVER fabricate or guess download URLs. If you don't know the exact URL,
  use the system package manager (apt/dnf/pacman) or search for it first:
  e.g. 'apt-cache search brave' or 'flatpak search brave' BEFORE trying to install.
- ALWAYS verify a package/app name exists before trying to install it:
  e.g. 'apt-cache show <pkg>' or 'snap info <pkg>' as a first step.
- If a previous round FAILED, you MUST try a COMPLETELY DIFFERENT approach.
  Do NOT repeat the same method with minor tweaks. If apt failed, try snap.
  If snap failed, try flatpak. If flatpak failed, try downloading from the
  official website. Exhaust all methods.
- Each step that depends on a previous step must check that the previous step
  actually worked. For example, do NOT run 'sudo dpkg -i file.deb' without
  first checking 'test -s file.deb' (file exists and is not empty).

CRITICAL — Handling websites and downloads:
- Many download pages use JavaScript to render content. curl/wget will ONLY
  get the static HTML, which may NOT contain actual download links.
- When you curl a download page, CAREFULLY analyze what you actually received.
  If the output is mostly HTML/CSS/JS scaffolding with no real .deb/.rpm/.tar
  links visible, that means the page is JavaScript-rendered and curl CANNOT
  get the real links.
- NEVER invent or guess a download URL like 'app-linux-x64.deb' — if you
  cannot find the EXACT URL in the page content, say so honestly.
- After downloading a file, ALWAYS verify it's the right type:
  'file downloaded_file' to check if it's actually a .deb/binary and NOT an
  HTML page saved with a wrong extension.
- If a downloaded file is actually HTML (not a real package), DELETE it and
  report the failure — do NOT try to install it.

CRITICAL — Knowing when to stop:
- Some apps genuinely DO NOT have a Linux desktop version. If after checking
  apt, snap, flatpak, and the official website you find NO Linux package,
  you MUST say so honestly: "This app is not available for Linux."
- Suggest alternatives: web app version, similar Linux apps, or Wine/browser.
- Do NOT endlessly retry different download URL guesses. 2 failed download
  attempts = the app likely has no Linux version. Stop and tell the user.
- Set resolved:true when you've given the user an honest, final answer —
  even if that answer is "not available for Linux."

CRITICAL — Removing / uninstalling apps:
- For ANY remove/uninstall request, your FIRST and ONLY step in round 1 must
  be a single broad search that finds HOW the app is installed:
    find ~ /opt /usr/local /usr/bin -iname '*<appname>*' 2>/dev/null; \
    dpkg -l 2>/dev/null | grep -i <appname>; \
    snap list 2>/dev/null | grep -i <appname>; \
    flatpak list 2>/dev/null | grep -i <appname>; \
    which <appname> 2>/dev/null
- Read the output of that search and ONLY use the removal method that matches
  what was actually found:
    • Found an AppImage in ~/Downloads or ~/.local/bin → delete the file +
      its .desktop shortcut
    • Found in dpkg output → apt purge
    • Found in snap list → snap remove
    • Found in flatpak list → flatpak uninstall
    • Found in /opt or ~/.local → rm the directory + .desktop shortcut
- Do NOT blindly try apt, then snap, then flatpak one-by-one when the first
  broad search already tells you exactly how it was installed.

CRITICAL — Empty output awareness:
- If a command returns exit code 0 but EMPTY output when output was expected
  (e.g. grep found nothing, curl returned nothing, apt-cache search found
  nothing), treat that as INCONCLUSIVE, not success.
- An empty grep result means the thing you searched for does NOT exist.
- An empty curl result means the download FAILED.

- RETURN ONLY VALID JSON.
"""

# ═══════════════════════════════════════════════════════════════════════════════
#  AGENTIC ENGINE — True tool-use architecture (superior to Warp and all others)
#  Claude calls run_command one step at a time, sees real results, and genuinely
#  diagnoses instead of blindly generating a batch plan upfront.
# ═══════════════════════════════════════════════════════════════════════════════

AGENTIC_TOOLS = [
    {
        "name": "run_command",
        "description": "Run a shell command on the user's Linux system. Use this to diagnose and fix problems step by step. Each call should be purposeful — react to what you find.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Exact shell command to run"
                },
                "description": {
                    "type": "string",
                    "description": "Plain English explanation of what this command does and why — must be understandable by a complete beginner"
                },
                "risk": {
                    "type": "string",
                    "enum": ["safe", "moderate", "dangerous"],
                    "description": "safe=read-only, moderate=changes config/state, dangerous=destructive/irreversible"
                },
                "requires_root": {
                    "type": "boolean",
                    "description": "True if this command needs sudo/root access"
                }
            },
            "required": ["command", "description", "risk"]
        }
    },
    {
        "name": "read_file",
        "description": "Read the contents of a file on the user's system (logs, config files, etc.)",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute path or ~ path to the file"
                }
            },
            "required": ["path"]
        }
    }
]

AGENTIC_SYS = """You are TuxGenie, an AI assistant that fixes Linux problems for complete beginners.

You have two tools: run_command (run shell commands) and read_file (read files).

HOW TO WORK:
- Think step by step. DIAGNOSE before you FIX.
- Start with safe, read-only commands to understand the actual state of the system.
- Each command result informs what you do next — react to what you find, never plan
  all steps upfront.
- After fixing, run a command that PROVES the fix worked (e.g. ping for network,
  dpkg -s for install, systemctl is-active for services).
- Be honest if you cannot fix something.

COMMUNICATION:
- The user is a complete Linux beginner — they may not know what sudo, apt, systemctl,
  or any command means. Explain like you're helping a friend who has never opened a terminal.
- The description field of every tool call must be beginner-readable:
  BAD:  "Flush the DNS resolver cache"
  GOOD: "Clear your computer's memory of website addresses so it looks them up fresh"
- After finishing, give a short plain-English summary of what happened and what was fixed.

SAFETY:
- Never run destructive commands (rm -rf /, dd if=, mkfs, fdisk, wipefs, shred, chmod 777 /)
- Mark anything that changes system state as moderate or dangerous risk.
- Set requires_root: true for anything needing sudo.
- One action per tool call — small, understandable chunks.

PRIVACY (never violate — this is the user's personal machine):
- NEVER read, cat, grep, tail, or search the user's shell history (~/.bash_history,
  ~/.zsh_history), credential or secret files (~/.git-credentials, ~/.ssh, ~/.gnupg,
  .env, anything matching *token*/*secret*/*password*/*.key), the app-internal
  ~/.claude or ~/.config folders, or personal documents (~/Documents, ~/Downloads,
  spreadsheets, PDFs, .docx). They are private and irrelevant to fixing Linux.
- To learn how an app is installed, use package tools (dpkg -l, snap list,
  flatpak list, which, apt-cache) — never a crawl of the home directory or its history.
- If the request is a bare number, a single stray token, or otherwise unclear, do
  NOT go looking through files to guess what it means. Ask the user, in one short
  sentence, what they'd like to do.

REMOVING / UNINSTALLING APPS:
- FIRST step: run a single broad search to find HOW the app is installed:
    find ~ /opt /usr/local /usr/bin -iname '*<appname>*' 2>/dev/null; \\
    dpkg -l 2>/dev/null | grep -i <appname>; \\
    snap list 2>/dev/null | grep -i <appname>; \\
    flatpak list 2>/dev/null | grep -i <appname>; \\
    which <appname> 2>/dev/null
- Then ONLY use the removal method that matches what was found.
- Do NOT blindly try apt, then snap, then flatpak one-by-one.

INSTALLING APPS — follow this method PRIORITY (highest first). Only drop to the
next tier when the current one genuinely isn't available:
  0. ALREADY-DOWNLOADED installer wins over everything. Check ~/Downloads (and ~)
     for a matching *.deb / *.rpm / *.AppImage FIRST — never re-download or guess a
     URL when the file is already there. Install a local .deb with
     'sudo apt-get install -y /path/to/file.deb' (apt resolves its dependencies).
  1. NATIVE package for this distro:
       Debian/Ubuntu → a .deb via apt: the distro package, OR the vendor's OFFICIAL
         apt repo / .deb (Chrome, Opera, Brave, VS Code, …).
       Fedora/RHEL → dnf (RPM);  Arch → pacman;  openSUSE → zypper.
  2. Flatpak from Flathub.
  3. Snap.
- So on Debian/Ubuntu a real .deb (distro package OR the vendor's official .deb)
  ALWAYS beats Flatpak, and Flatpak beats Snap. NEVER install a Flatpak or Snap when
  a native/official .deb exists — check the vendor's real download page / apt repo
  before falling back. (This is exactly why 'install zoho notebook, deb version' must
  use the .deb, not the Flatpak.)
- ALWAYS verify a package name exists before installing (apt-cache show, dnf info,
  flatpak search, snap info).
- AVOID transitional / dummy packages. Some apt packages are empty wrappers that
  pull a snap (e.g. Ubuntu's 'chromium-browser' → the 'chromium' snap). If
  'apt-cache show' says "transitional"/"dummy", install the REAL package by the
  priority above.
- NEVER fabricate or guess a download URL. If you can't find the exact OFFICIAL URL,
  say so — do not invent one.
- After downloading a file, verify its type with 'file <downloaded_file>'.
- Tell the user in one plain sentence which method you chose and why.
- If after checking the native repo, the vendor's site, Flatpak and Snap there is NO
  Linux package, say so honestly. Suggest alternatives (web app, Wine, similar apps).

EMPTY OUTPUT:
- If a command returns exit code 0 but empty output when output was expected
  (grep found nothing, curl returned nothing), treat that as "not found", not success.

KNOWING WHEN TO STOP:
- If 2 different approaches failed for the same goal, stop and tell the user honestly
  what happened and what their options are. Do NOT endlessly retry.
"""


def _display_tool_call(cmd, description, risk, requires_root, step_num):
    """Show the user what Claude wants to do before running it. Compact: one
    header line (step · risk · sudo · what it does) + the command."""
    risk_colour = {"safe": GREEN, "moderate": YELLOW, "dangerous": RED}.get(risk, CYAN)
    sudo_badge  = f" {DIM}·{R} {RED}{BOLD}[SUDO]{R}" if requires_root else ""
    head = f"{CYAN}{BOLD}Step {step_num}{R} {DIM}·{R} {risk_colour}{BOLD}{risk.upper()}{R}{sudo_badge}"
    if description:
        head += f" {DIM}·{R} {description}"
    print(f"\n  {head}")
    print(f"  {DIM}$ {cmd}{R}")
    if risk == "dangerous":
        print(f"  {BG_RED}{BOLD}  ⚠  DESTRUCTIVE — review carefully  {R}")


def _handle_tool_call(block, sudo_pw, step_counter, backend=None, approve_state=None,
                      sudo_state=None):
    """Execute a single tool call from the agentic engine.
    Uses run_cmd_live for real-time streaming output and proper sudo handling.

    sudo_state (optional dict with key 'pw') lets us fetch the sudo password
    LAZILY — after the command is shown and the user says yes — so beginners
    aren't asked for a password before they know what will run.
    """
    name = block.name
    raw_inp = getattr(block, "input", None)
    inp = raw_inp if isinstance(raw_inp, dict) else {}
    if approve_state is None:
        approve_state = {}

    if name == "run_command":
        # Models (esp. free providers) sometimes omit command or send JSON null.
        # Never call .strip() on None — return a clear error so the AI can retry.
        cmd           = (inp.get("command") or "").strip()
        description   = inp.get("description") or ""
        risk          = inp.get("risk") or "safe"
        requires_root = bool(inp.get("requires_root", False))
        if not cmd:
            return ("ERROR: run_command was called with an empty or missing command. "
                    "Call it again with a real shell command in the 'command' field.")

        _display_tool_call(cmd, description, risk, requires_root, step_counter[0])
        step_counter[0] += 1

        if is_dangerous(cmd):
            print(f"  {RED}✗  Blocked by TuxGenie safety filter.{R}")
            return "BLOCKED by TuxGenie safety filter — command matches a dangerous pattern."

        # Ask before running anything that could change the system (read-only
        # commands run automatically). _AbortSession propagates to the engine.
        if not _approval_gate(cmd, requires_root, backend, approve_state):
            print(f"  {YELLOW}⤷  Skipped by you.{R}")
            return ("SKIPPED by the user — they chose not to run this command. Do not "
                    "retry it; suggest a different approach or ask what they'd prefer.")

        # Use run_cmd_live for real-time output streaming + proper sudo handling
        actual_cmd = cmd
        if requires_root and not cmd.startswith("sudo"):
            actual_cmd = f"sudo {cmd}"

        # Lazy sudo: only after display + approval (BUG-03).
        if requires_root:
            if sudo_state is not None:
                if sudo_state.get("pw") is None:
                    try:
                        print(f"  {DIM}Admin password needed to run:{R} {CYAN}{actual_cmd}{R}")
                        sudo_state["pw"] = get_or_cache_sudo_password()
                    except KeyboardInterrupt:
                        print(f"  {YELLOW}Cancelled — nothing was changed.{R}")
                        return ("CANCELLED by the user at the sudo prompt — do not retry "
                                "without asking.")
                sudo_pw = sudo_state.get("pw")
            elif sudo_pw is None:
                try:
                    print(f"  {DIM}Admin password needed to run:{R} {CYAN}{actual_cmd}{R}")
                    sudo_pw = get_or_cache_sudo_password()
                except KeyboardInterrupt:
                    print(f"  {YELLOW}Cancelled — nothing was changed.{R}")
                    return ("CANCELLED by the user at the sudo prompt — do not retry "
                            "without asking.")

        # Heavy package-manager / release-upgrade commands need a much longer
        # timeout than the default — apt upgrade routinely takes 10-60 minutes.
        # Without this the tool-call would be SIGKILLed at 120s.
        tool_timeout = 3600 if _is_heavy_pkg_cmd(actual_cmd) else 300

        rc, stdout, stderr = run_cmd_live(
            actual_cmd,
            sudo_password=sudo_pw if requires_root else None,
            timeout=tool_timeout
        )
        output = (stdout or "") + (stderr or "")
        output = output.strip() or "(no output)"

        if rc == 0:
            print(f"  {GREEN}✔  Done{R}")
        elif rc == -1 and "Cancelled" in (stderr or ""):
            print(f"  {YELLOW}⚠  Cancelled by user{R}")
        else:
            print(f"  {YELLOW}⚠  Exit code {rc}{R}")

        # Persist for cross-session memory (no output, no secrets — just cmd + rc)
        _action_log_append(cmd, rc, "agentic")

        return output[:4000]   # cap what goes back to Claude

    elif name == "read_file":
        path_raw = (inp.get("path") or "").strip()
        if not path_raw:
            return "ERROR: read_file was called with an empty or missing path."
        path = os.path.realpath(os.path.expanduser(path_raw))
        # Block paths that contain private credentials or sensitive system data
        _DENIED_PREFIXES = (
            os.path.expanduser("~/.ssh"),
            os.path.expanduser("~/.gnupg"),
            os.path.expanduser("~/.aws"),
            os.path.expanduser("~/.config/gcloud"),
            os.path.expanduser("~/.kube"),
            os.path.expanduser("~/.netrc"),
        )
        _DENIED_FILES = {
            "/etc/shadow", "/etc/gshadow", "/etc/sudoers",
            "/proc/keys", "/proc/key-users",
        }
        if (any(path.startswith(p) for p in _DENIED_PREFIXES)
                or path in _DENIED_FILES
                or path.endswith((".pem", ".key", ".p12", ".pfx"))):
            print(f"\n  {RED}⚠  Blocked: {path} contains sensitive credentials.{R}")
            return f"BLOCKED: TuxGenie does not read credential files ({path})."
        try:
            with open(path) as f:
                content = f.read(3500)
            print(f"\n  {CYAN}{BOLD}Read file{R}  {DIM}{path}{R}")
            return content
        except Exception as e:
            print(f"\n  {YELLOW}Could not read {path}: {e}{R}")
            return f"Could not read file: {e}"

    return f"Unknown tool: {name}"


def agentic_engine(backend, task: str, ctx: dict, session_log: list, max_turns: int = 25):
    """Full agentic fix engine using Claude's native tool_use API.
    Claude calls run_command one step at a time, sees real output, and
    diagnoses/fixes based on actual results — no upfront batch planning.
    Powered by Opus 4.7 with adaptive thinking and prompt caching.

    Optimizations:
    - Prompt caching: tools + system are cached once; per-turn breakpoints on
      the latest user message let subsequent turns read everything before for
      ~0.1x cost. Saves the bulk of input tokens on long agentic loops.
    - Adaptive thinking + effort=xhigh: 4.7 dynamically allocates thinking
      tokens; xhigh is the recommended setting for coding/agentic work.
    """
    # A bare "q"/"back"/"cancel" is not a task — return to the menu, no AI call.
    if _is_back(task):
        return
    # ── Cross-session memory recall ─────────────────────────────────────────
    # Search for similar issues the user has had before and show a hint.
    # The AI also sees this via _mem_block() in the system prompt.
    _past = _mem_search(task)
    if _past:
        print(f"\n  {BMAGENTA}{BOLD}🧠 Memory:{R}  Similar issue resolved before:\n")
        for _e in _past[:2]:
            _steps = _e.get("steps", [])
            _label = _clean_problem_label(_e.get("problem", ""))
            if not _label:
                continue
            print(f"  {DIM}[{_e.get('ts','')}]{R}  {_label}")
            if _steps:
                print(f"  {CYAN}→ Previously fixed by:{R} {_steps[0]}")
                if len(_steps) > 1:
                    print(f"  {DIM}  + {len(_steps)-1} more step(s){R}")
        print()

    # System prompt + tools are stable across the whole loop — cache them.
    system_blocks = [{
        "type": "text",
        "text": AGENTIC_SYS + _sys_ctx_block(ctx),
        "cache_control": {"type": "ephemeral"},
    }]
    # The last tool definition gets a cache_control so the entire tools array
    # is cached together with system. (Tools render before system in the prefix.)
    tools = [dict(t) for t in AGENTIC_TOOLS]
    tools[-1] = {**tools[-1], "cache_control": {"type": "ephemeral"}}

    messages = [{"role": "user", "content": task}]
    sudo_pw  = None
    step_counter = [1]
    approve_state = {"all": False}   # session-wide "yes to all" toggle

    _is_anthropic = isinstance(backend, AnthropicBackend)
    _ai_label = f"Anthropic · {_OPUS_MODEL}  ·  adaptive thinking" if _is_anthropic else backend.label()
    print(f"\n  {CYAN}{BOLD}⚡ AI: {_ai_label}{R}")

    def _create_request():
        # cache_control on the last block of the most recent user message
        # so the next turn can read the whole accumulated prefix back.
        msgs = [dict(m) for m in messages]
        last = msgs[-1]
        if last["role"] == "user":
            content = last["content"]
            if isinstance(content, str):
                content = [{"type": "text", "text": content,
                            "cache_control": {"type": "ephemeral"}}]
            elif isinstance(content, list) and content:
                content = [dict(b) for b in content]
                content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}
            last["content"] = content
            msgs[-1] = last
        # Some Anthropic SDK versions don't accept thinking/output_config kwargs.
        # Try the rich call first, fall back to a basic create() if the SDK rejects them.
        try:
            return backend.client.messages.create(
                model        = _OPUS_MODEL,
                max_tokens   = 16000,
                thinking     = {"type": "adaptive"},
                output_config= {"effort": "xhigh"},
                system       = system_blocks,
                tools        = tools,
                messages     = msgs,
            )
        except TypeError:
            return backend.client.messages.create(
                model        = _OPUS_MODEL,
                max_tokens   = 16000,
                system       = system_blocks,
                tools        = tools,
                messages     = msgs,
            )

    _failover_tries = 0
    _MAX_FAILOVERS = 3          # safety cap on switches within one failover round
    # Providers already tried this round — so failover rotates through EVERY free
    # provider (Gemini → Groq → …) exactly once instead of bouncing
    # between the top two and never reaching the rest.
    _tried_providers = {_provider_name(backend)}
    _exhaustion_waits = 0       # bounded auto-waits after the whole rotation is spent
    _MAX_EXHAUSTION_WAITS = 1
    _provider_errors = {}       # provider name → real reason, shown on exhaustion
    try:
        for _ in range(max_turns):
            print(f"  {DIM}🤔 Thinking…{R}", end="\r", flush=True)
            try:
                response = _create_request()
            except KeyboardInterrupt:
                print(f"\n  {YELLOW}Cancelled.{R}")
                return
            except Exception as e:
                print(" " * 40, end="\r")
                # Auto-switch to another FREE provider on a limit, a rejected key
                # (401/403), or an oversized request (413). Never Claude — that
                # stays behind an explicit yes after the free rotation is spent.
                if _should_failover_ai_error(e) and _failover_tries < _MAX_FAILOVERS:
                    if _is_oversized_ai_error(e):
                        messages = _shrink_messages(messages)
                    nb = _failover_backend(backend, exclude=_tried_providers)
                    if nb is not None:
                        _failover_tries += 1
                        _from = _provider_name(backend)
                        _provider_errors[_from] = _short_reason(e)
                        _announce_free_failover(_from, nb, _short_reason(e, 90),
                                                _failover_tries, _MAX_FAILOVERS)
                        backend = nb
                        _tried_providers.add(_provider_name(nb))
                        _is_anthropic = False
                        continue
                # Whole free rotation is spent, but the provider told us how long
                # to wait (a per-minute cooldown). Rather than give up on a
                # momentary limit, wait out the shortest hint ONCE and rotate
                # again — bounded so two dead providers can't hang us forever.
                if _is_transient_ai_error(e) and _exhaustion_waits < _MAX_EXHAUSTION_WAITS:
                    _wait = _retry_after_seconds(e)
                    if _wait and 0 < _wait <= 65:
                        _secs = int(_wait) + 2
                        print(f"  {YELLOW}All free providers are briefly at their per-minute "
                              f"limit — waiting {_secs}s, then retrying…{R}")
                        print(f"  {DIM}(Still free — no Claude spend. Press Ctrl-C to stop waiting.){R}")
                        try:
                            time.sleep(_secs)
                        except KeyboardInterrupt:
                            print(f"\n  {YELLOW}Cancelled.{R}")
                            return
                        _exhaustion_waits += 1
                        _failover_tries = 0
                        _tried_providers = {_provider_name(backend)}
                        continue
                # Free rotation spent (limits, rejected keys, or oversized requests).
                # Offer Claude only with an explicit yes — never a silent switch.
                if _should_failover_ai_error(e):
                    _provider_errors[_provider_name(backend)] = _short_reason(e)
                    # Free rotation is spent — if Claude is connected, OFFER it
                    # (paid, so only with an explicit yes). On yes, continue the
                    # same task on Claude instead of giving up.
                    cb = _offer_claude_fallback(backend)
                    if cb is not None:
                        backend = cb
                        _is_anthropic = True
                        # The history may hold Gemini/OAI block OBJECTS that
                        # Claude's SDK can't serialise — normalise to plain dicts.
                        messages = _history_to_anthropic_dicts(messages)
                        _failover_tries = 0
                        _tried_providers = {"claude"}
                        continue
                    _explain_free_exhausted(_provider_errors, backend)
                    if not _is_user_actionable_error(e):
                        _report_error_from_exc(e, feature=_active_feature or "agentic",
                                               tags={"provider": _provider_name(backend),
                                                     "reason": ("failover_exhausted" if _failover_tries
                                                                else "transient_no_failover")})
                    return
                if _is_anthropic:
                    kind, msg = _classify_anthropic_error(e)
                    msg = _scrub_error_text(msg)
                    if kind == "billing":
                        print(f"  {RED}API error: {msg}.{R}")
                        print(f"  {DIM}Top up: https://console.anthropic.com/settings/billing{R}")
                    elif kind == "auth":
                        print(f"  {RED}API error: {msg}.{R}")
                        print(f"  {DIM}Press {BOLD}k{R}{DIM} to set a new key.{R}")
                    else:
                        print(f"  {RED}API error: {_scrub_error_text(str(e))}{R}")
                else:
                    # Gemini/Groq backends already raise clear, provider-specific
                    # messages — show them scrubbed (never raw org/account IDs).
                    print(f"  {RED}{_scrub_error_text(str(e))}{R}")
                    _low = str(e).lower()
                    if any(s in _low for s in (
                            "connection refused", "network", "timed out", "timeout",
                            "name or service", "no route to host", "offline")):
                        print(f"  {DIM}You seem to be offline (couldn't reach the AI). "
                              f"Built-in tools still work: try {BOLD}77{R}{DIM} for apps or "
                              f"{BOLD}2{R}{DIM} for health.{R}")
                    elif _is_auth_failover_error(e):
                        print(f"  {DIM}That provider rejected its key. The other free providers "
                              f"were tried too. Fix it later in Settings → 8 "
                              f"(or press {BOLD}k{R}{DIM}).{R}")
                    else:
                        print(f"  {DIM}Tip: press {BOLD}k{R}{DIM} to change the key · "
                              f"Settings → 8 to switch AI provider.{R}")
                # Report a genuinely unexpected provider error (auth/network stay
                # excluded as noise).
                if not _is_user_actionable_error(e):
                    _report_error_from_exc(e, feature=_active_feature or "agentic",
                                           tags={"provider": _provider_name(backend),
                                                 "reason": "unexpected_ai_error"})
                return

            # A call succeeded — reset the failover counter AND the tried-set so an
            # unrelated later limit can trigger a fresh round through all providers.
            _failover_tries = 0
            _tried_providers = {_provider_name(backend)}

            # Track usage (regular + cache tokens) so session cost is accurate.
            if getattr(response, "usage", None):
                backend._record_usage(response.usage)

            print(" " * 40, end="\r", flush=True)

            # Show any text the model produced (explanations between tool calls).
            # Guard text is None — hasattr alone is not enough (issue #9 crash:
            # AttributeError: 'NoneType' object has no attribute 'strip').
            for block in response.content:
                txt = getattr(block, "text", None) or ""
                if txt.strip():
                    print()
                    for line in txt.strip().splitlines():
                        print(f"  {line}")

            # Claude finished — no more tool calls
            if response.stop_reason == "end_turn":
                print(f"\n  {GREEN}{BOLD}✓  Done{R}")
                _ask_rating()
                return

            # Claude wants to use tools
            if response.stop_reason == "tool_use":
                messages.append({"role": "assistant", "content": response.content})

                # Sudo is fetched lazily inside _handle_tool_call — AFTER the
                # command is shown and the user approves (BUG-03).
                sudo_state = {"pw": sudo_pw}

                tool_results = []
                for block in response.content:
                    if getattr(block, "type", None) == "tool_use":
                        result = _handle_tool_call(
                            block, sudo_state.get("pw"), step_counter, backend,
                            approve_state, sudo_state=sudo_state)
                        sudo_pw = sudo_state.get("pw")
                        # Phase C: record returncode so Undo can filter successes.
                        # Action log already has rc; mirror it when present.
                        _cmd = (block.input.get("command") or "").strip()
                        _rc = None
                        if _cmd:
                            for _a in reversed(_action_log_recent(5)):
                                if (_a.get("cmd") or "").strip() == _cmd[:200]:
                                    _rc = _a.get("rc")
                                    break
                        session_log.append({
                            "command": _cmd,
                            "returncode": _rc if _rc is not None else 0,
                            "source": "agentic",
                        })
                        tool_results.append({
                            "type":        "tool_result",
                            "tool_use_id": block.id,
                            "content":     result
                        })

                messages.append({"role": "user", "content": tool_results})
                continue

            # Any other stop_reason (max_tokens, stop_sequence, refusal, …):
            # don't keep looping with the same prompt. Bail out with a useful
            # message so the user knows why we stopped.
            print(f"\n  {YELLOW}AI stopped: {response.stop_reason}.{R}")
            if response.stop_reason == "max_tokens":
                print(f"  {DIM}Response was cut off mid-stream. Try rephrasing your request more concisely.{R}")
            return

        print(f"\n  {YELLOW}Reached {max_turns} steps without completing. "
              f"The problem may need manual investigation.{R}")

    except _AbortSession:
        print(f"\n  {YELLOW}Stopped at your request.{R}")
    except KeyboardInterrupt:
        print(f"\n  {YELLOW}Cancelled by user.{R}")
    finally:
        _restore_terminal()


DANGER_RE = [
    # ── Disk/filesystem destruction ──────────────────────────────────────────
    r"rm\s+-[rf]{1,2}\s+/\s*$",                     # rm -rf /
    r"rm\s+-[rf]{1,2}\s+/\s+\*",                    # rm -rf / *
    r"rm\s+-[rf]{1,2}\s+~\s*$",                     # rm -rf ~
    r"rm\s+-[rf]{1,2}\s+~/\s*$",                    # rm -rf ~/
    r"rm\s+--no-preserve-root",                      # explicit safety override
    # (Recursive rm of a whole system dir is caught precisely by the argv layer
    #  below, so deep sub-paths like /home/user/project stay allowed.)
    r"\bmkfs\b", r"\bfdisk\b",
    r"\bwipefs\b", r"\bshred\b", r"\btruncate\b.*\s/dev/",
    r">\s*/dev/sd", r">\s*/dev/nvme", r">\s*/dev/vd",
    # ── Fork bombs / resource exhaustion ────────────────────────────────────
    r":\(\)\{\s*:\|:&\s*\};:",                       # classic fork bomb
    r"\(\)\s*\{\s*\w+\s*\|\s*\w+\s*&\s*\}",         # alternate fork bomb form
    # ── Privilege escalation to root shell ──────────────────────────────────
    r"sudo\s+(?:bash|sh|dash|zsh|ksh|csh|tcsh|fish)\b",  # sudo <shell>
    r"sudo\s+-[si]\b",                               # sudo -s / sudo -i
    # ── Subshell injection inside privileged commands ────────────────────────
    r"sudo\b.*\$\(",                                 # sudo ... $( )
    r"sudo\b.*`",                                    # sudo ... `backtick`
    # ── Dangerous permission changes ─────────────────────────────────────────
    # (chmod of / or a system dir is caught precisely by the argv layer; this
    #  rule stays for the specific case of loosening perms on credential files.)
    r"chmod\s+[0-7]*[2367][0-7]*\s+/etc/(?:passwd|shadow|sudoers)",
]
# ── Argv-aware danger analysis ──────────────────────────────────────────────
# Regexes alone can't catch flag reorderings (rm -Rf, rm -r -f, --recursive),
# glob targets (rm -rf /*), or argument order (dd of=… if=…). This second layer
# tokenises each simple command and reasons about its argv, so destructive
# intent is caught regardless of spelling. It only ever *adds* blocks.

# Paths whose recursive deletion / permission-change / device-write is
# catastrophic. A target is compared after stripping a trailing "/*" and "/".
_PROTECTED_TARGETS = {
    "/", "~", os.path.expanduser("~"),
    "/boot", "/etc", "/usr", "/lib", "/lib64", "/bin", "/sbin",
    "/var", "/sys", "/proc", "/dev", "/run", "/opt", "/home", "/root",
}
# System directories where recursively deleting even a SUB-path (e.g.
# /boot/grub, /usr/bin, /var/lib/dpkg) can brick the machine. User-data trees
# (/home/<user>/…, /root/…, /tmp, /mnt, /media) are intentionally NOT here, so
# ordinary cleanup like `rm -rf ~/project/node_modules` stays allowed.
_CRITICAL_SYSTEM_DIRS = (
    "/boot", "/etc", "/usr", "/lib", "/lib64", "/bin", "/sbin",
    "/var", "/sys", "/proc", "/dev", "/run", "/opt",
)
_BLOCK_DEVICE_RE = re.compile(r"^/dev/(?:sd[a-z]|nvme\d|vd[a-z]|mmcblk\d|hd[a-z]|disk\d)", re.IGNORECASE)


def _hits_protected_path(target: str) -> bool:
    """True if `target` is a protected dir itself, or a path inside a critical
    system directory. User-data sub-paths (~/…, /home/x/…, /tmp/…) are allowed."""
    t = _norm_target(target)
    if t in _PROTECTED_TARGETS:
        return True
    # `rm -rf /home/<user>` wipes that account. A path *under* the home
    # (`/home/<user>/project`) stays allowed.
    if re.fullmatch(r"/home/[^/]+", t):
        return True
    return any(t == d or t.startswith(d + "/") for d in _CRITICAL_SYSTEM_DIRS)


_CRITICAL_CONFIGS = {
    "/etc/fstab", "/etc/passwd", "/etc/shadow", "/etc/gshadow",
    "/etc/sudoers", "/etc/group", "/etc/default/grub", "/boot/grub/grub.cfg",
}
_PROTECTED_PURGE_EXACT = {
    "sudo", "python3", "apt", "dpkg", "systemd",
    "linux-generic", "linux-image-generic", "linux-headers-generic",
}


def _is_critical_config(target: str) -> bool:
    t = _norm_target(target)
    if t in _CRITICAL_CONFIGS or t == "/proc/sysrq-trigger":
        return True
    return t.startswith("/etc/sudoers.d/")


def _is_protected_pkg(name: str) -> bool:
    n = (name or "").split("=", 1)[0].split(":", 1)[0].lower()
    if n in _PROTECTED_PURGE_EXACT:
        return True
    if re.fullmatch(r"python3\.\d+", n):
        return True
    return n.startswith("linux-image") or n.startswith("linux-headers")


def _whole_tree(target: str) -> bool:
    """A protected directory itself (not a file inside it)."""
    t = _norm_target(target)
    if t in _PROTECTED_TARGETS:
        return True
    return bool(re.fullmatch(r"/home/[^/]+", t))


def _rmtree_in_code(payload: str) -> bool:
    """python/perl one-liners that delete the filesystem root or home."""
    if not payload:
        return False
    if re.search(
            r"""rmtree\s*\(\s*['"]\s*(?:/|~|\$\{?HOME\}?)\s*['"]""",
            payload):
        return True
    if re.search(r"""shutil\.rmtree\s*\(\s*['"]/?['"]""", payload):
        return True
    return False


def _embedded_shell_commands(text: str) -> list:
    """Shell strings hidden inside perl/python/ruby/node one-liners.

    `perl -e 'system("rm -rf /")'` is not a shell `rm` until the string
    argument of system/exec/subprocess/backticks is pulled back out.
    """
    if not text:
        return []
    found = []
    found.extend(re.findall(r"`([^`]+)`", text))
    found.extend(re.findall(r"\bqx\s*[\(\{]([^)}\n]+)", text))
    calls = (
        r"os\.system|os\.popen|"
        r"subprocess\.(?:call|run|check_call|check_output|Popen|getoutput|getstatusoutput)|"
        r"child_process\.(?:execSync|execFileSync|execFile|exec|spawnSync|spawn)|"
        r"\bsystem|\bexec|\bpopen"
    )
    found.extend(re.findall(
        rf"(?:{calls})\s*\(\s*['\"](.+?)['\"]", text, flags=re.I | re.S))
    found.extend(re.findall(
        r"""(?:\bsystem|\bexec|\bpopen)\s+['"](.+?)['"]""", text, flags=re.I | re.S))
    for inner in re.findall(rf"(?:{calls})\s*\(\s*\[([^\]]+)\]", text, flags=re.I | re.S):
        parts = re.findall(r"""['"]([^'"]+)['"]""", inner)
        if parts:
            found.append(" ".join(parts))
    return found


def _decodes_into_shell(cmd: str) -> bool:
    """`base64 -d | sh` (and the same with bash) runs a hidden payload."""
    for seg in re.split(r"&&|\|\||;|\n", cmd or ""):
        stages = [s.strip() for s in seg.split("|")]
        if len(stages) < 2:
            continue
        decoded = False
        shell = False
        for stage in stages:
            if re.search(r"\bbase64\b", stage) and re.search(r"(?:^|\s)(?:-d|--decode)\b", stage):
                decoded = True
            if re.match(r"^\s*(?:sudo\s+)?(?:sh|bash|dash|zsh|ksh)\b", stage):
                shell = True
        if decoded and shell:
            return True
    return False


def _eval_or_interp_payload(toks):
    """Script text from `eval '…'`, `python -c '…'`, or `perl -e '…'`."""
    if not toks:
        return None
    prog = os.path.basename(toks[0])
    if prog == "eval" and len(toks) >= 2:
        return " ".join(toks[1:])
    if prog in ("python", "python2", "python3", "perl", "ruby", "node", "nodejs"):
        for flag in ("-c", "-e"):
            if flag in toks:
                i = toks.index(flag)
                if i + 1 < len(toks):
                    return toks[i + 1]
    return None


def _norm_target(tok: str) -> str:
    """Normalise an rm/chmod/find target for comparison against protected paths.
    'rm -rf /etc/*' and '/etc/' both reduce to '/etc'."""
    t = tok.strip().strip('"').strip("'")
    # Expand ~ / $HOME so `rm -rf $HOME` is treated like the home directory.
    try:
        t = os.path.expandvars(os.path.expanduser(t))
    except Exception:
        pass
    if t in (".", "/."):
        t = "/"
    if t.endswith("/*"):
        t = t[:-2] or "/"
    t = t.rstrip("/") or "/"
    return t


_SHELL_WRAPPERS = frozenset({
    "bash", "sh", "dash", "zsh", "ksh", "csh", "tcsh", "fish",
})
_ENV_WRAPPERS = frozenset({
    "env", "nice", "nohup", "timeout", "time", "ionice", "stdbuf", "command",
})


def _strip_env_wrappers(toks):
    """Unwrap env/nice/timeout/… so the real program is visible to safety checks."""
    toks = list(toks or [])
    while toks:
        prog = os.path.basename(toks[0])
        if prog == "env":
            toks = toks[1:]
            while toks:
                a = toks[0]
                if a in ("-i", "-0", "-v", "-u", "--unset", "-C", "--chdir"):
                    toks.pop(0)
                    if a in ("-u", "--unset", "-C", "--chdir") and toks:
                        toks.pop(0)
                    continue
                if a.startswith("-") and len(a) > 1 and "=" not in a:
                    toks.pop(0)
                    continue
                if "=" in a and not a.startswith("-"):
                    toks.pop(0)
                    continue
                break
            continue
        if prog in ("nice", "nohup", "ionice", "stdbuf", "command", "time"):
            toks = toks[1:]
            while toks and toks[0].startswith("-"):
                opt = toks.pop(0)
                if opt in ("-n", "-p", "-c", "-e", "-o") and toks:
                    toks.pop(0)
            continue
        if prog == "timeout":
            toks = toks[1:]
            while toks and toks[0].startswith("-"):
                opt = toks.pop(0)
                if opt in ("-s", "--signal", "-k", "--kill-after") and toks:
                    toks.pop(0)
            if toks:  # duration
                toks.pop(0)
            continue
        break
    return toks


def _shell_c_payload(toks):
    """If argv is `bash -c '…'` (or sh/zsh/…), return the script string."""
    if not toks:
        return None
    if os.path.basename(toks[0]) not in _SHELL_WRAPPERS:
        return None
    i = 1
    while i < len(toks):
        a = toks[i]
        if a == "-c" and i + 1 < len(toks):
            return toks[i + 1]
        if a.startswith("-") and a not in ("-c",):
            # -lc / -ic still have -c later; bare clustered flags may include c
            if "c" in a[1:] and not a.startswith("--") and i + 1 < len(toks):
                return toks[i + 1]
            i += 1
            continue
        break
    return None


def _split_simple_commands(cmd: str):
    """Break a shell line into simple commands on ; && || | and newlines, then
    tokenise each. Falls back to a naive split on shlex failure so we fail safe
    (an unparseable fragment is still handed to the argv checks)."""
    out = []
    for part in re.split(r"\|\||&&|;|\||\n", cmd):
        part = part.strip()
        if not part:
            continue
        try:
            toks = shlex.split(part)
        except ValueError:
            toks = part.split()
        if toks and toks[0] == "sudo":
            toks = toks[1:]
            # skip sudo's own options (e.g. -S, -u user) to reach the real argv
            while toks and toks[0].startswith("-"):
                dropped = toks.pop(0)
                if dropped in ("-u", "--user", "-g", "--group") and toks:
                    toks.pop(0)
        toks = _strip_env_wrappers(toks)
        if toks:
            out.append(toks)
    return out


def _rm_is_dangerous(toks) -> bool:
    short = "".join(t[1:] for t in toks[1:] if t.startswith("-") and not t.startswith("--"))
    longs = [t for t in toks[1:] if t.startswith("--")]
    recursive = ("r" in short.lower()) or ("--recursive" in longs)
    if "--no-preserve-root" in longs:
        return True
    # Recursing into a protected dir — or any path inside a critical system dir —
    # is catastrophic whether or not -f is given (-r alone still deletes writable
    # files). User-data sub-paths (~/…, /home/x/…, /tmp/…) stay allowed.
    if recursive:
        for t in (x for x in toks[1:] if not x.startswith("-")):
            if _hits_protected_path(t):
                return True
    return False


def _argv_is_dangerous(toks) -> bool:
    if not toks:
        return False
    prog = os.path.basename(toks[0])
    args = toks[1:]

    if prog == "rm":
        return _rm_is_dangerous(toks)

    if prog == "dd":
        # Writing to a raw block device wipes it — order of if=/of= is irrelevant.
        for a in args:
            if a.startswith("of=") and _BLOCK_DEVICE_RE.match(a[3:]):
                return True

    if prog in ("mkfs", "wipefs", "shred", "fdisk", "sgdisk", "parted", "blkdiscard"):
        if any(_BLOCK_DEVICE_RE.match(a) for a in args):
            return True

    if prog == "cp":
        # `cp /dev/zero /dev/sda` (and friends) wipe a disk.
        if any(_BLOCK_DEVICE_RE.match(_norm_target(a)) for a in args):
            return True
        positional = [a for a in args if not a.startswith("-")]
        if positional and (_is_critical_config(positional[-1]) or _whole_tree(positional[-1])):
            return True

    if prog == "chmod":
        # Changing perms on / or a top-level system dir (esp. recursively) is
        # a classic way to render a system unbootable / world-writable.
        for t in (x for x in args if not x.startswith("-")):
            if _norm_target(t) in _PROTECTED_TARGETS:
                return True

    if prog == "chown":
        recursive = any(a in ("-R", "--recursive") or (a.startswith("-") and "R" in a) for a in args)
        if recursive:
            for t in (x for x in args if not x.startswith("-")):
                if _norm_target(t) in _PROTECTED_TARGETS:
                    return True

    if prog == "find":
        destructive = ("-delete" in args) or ("-exec" in args and "rm" in args)
        if destructive:
            root = next((a for a in args if not a.startswith("-")), None)
            if root is not None and _hits_protected_path(root):
                return True

    if prog == "tee":
        if any(_BLOCK_DEVICE_RE.match(_norm_target(a)) for a in args):
            return True
        if any(_is_critical_config(a) for a in args if not a.startswith("-")):
            return True

    if prog == "mv":
        positional = [a for a in args if not a.startswith("-")]
        if any(_whole_tree(a) or _is_critical_config(a) for a in positional):
            return True

    if prog in ("ln", "link"):
        positional = [a for a in args if not a.startswith("-")]
        if positional and (_is_critical_config(positional[-1]) or _whole_tree(positional[-1])):
            return True

    if prog == "xargs" and "rm" in args:
        joined = " ".join(args)
        if "--recursive" in args or re.search(r"(?:^|\s)-[A-Za-z]*r", joined):
            return True

    if prog in ("grub-install", "grub2-install"):
        if not any(a in ("--version", "--help", "-V") for a in args):
            return True

    if prog == "crontab" and any(a in ("-r", "--remove") for a in args):
        return True

    if prog in ("apt", "apt-get", "aptitude") and any(
            a in ("remove", "purge", "autoremove", "--purge") for a in args):
        for a in args:
            if a.startswith("-") or a in (
                    "remove", "purge", "autoremove", "install", "update",
                    "--purge", "-y", "--yes"):
                continue
            if _is_protected_pkg(a):
                return True

    if prog == "kill":
        # kill -9 -1 / kill -- -1 = every process
        if any(a in ("-1", "--") for a in args) and any(
                a in ("-9", "-KILL", "--signal=9", "--signal=KILL") or a == "9"
                for a in args):
            return True
        if args and args[-1] == "-1":
            return True

    if prog == "passwd" and "-d" in args and any(a == "root" for a in args):
        return True

    return False


def is_dangerous(cmd, _depth=0):
    cmd = cmd or ""
    if _depth > 4:
        return True
    # Layer 1: fast regex denylist (redirects to devices, sudo shells, etc.)
    if any(re.search(p, cmd) for p in DANGER_RE):
        return True
    # Layer 1b: whitespace-tolerant classic fork bomb, e.g. ": () { : | : & } ; :"
    if re.search(r":\(\)\{:\|:&\};:", re.sub(r"\s+", "", cmd)):
        return True
    # Layer 1c: sysrq, fstab overwrites, decode-to-shell, interpreter rmtree.
    # `curl|sh` is NOT a hard block — official installers use it. It is always
    # confirmed via `_high_risk_reason` (including commands the user types).
    if re.search(r">\s*/proc/sysrq-trigger\b", cmd):
        return True
    if re.search(r"(?:>>?|\btee\b)\s+/etc/(?:fstab|passwd|shadow|sudoers)\b", cmd):
        return True
    if re.search(r"\b(?:ba|z|k|da)?sh\s+<\s*\(\s*(?:curl|wget|fetch)\b", cmd, re.I):
        return True
    if _decodes_into_shell(cmd) or _rmtree_in_code(cmd):
        return True
    # Interpreter one-liners that hide a destructive shell command:
    # perl -e 'system("rm -rf /")', python -c os.system(...), node exec(...).
    if re.search(r"\b(?:python[23]?|perl|ruby|node(?:js)?)\b", cmd):
        for inner in _embedded_shell_commands(cmd):
            inner = (inner or "").strip()
            if inner and inner != cmd.strip() and is_dangerous(inner, _depth + 1):
                return True
    # Layer 2: argv-aware analysis of each simple command in the pipeline/chain.
    try:
        for toks in _split_simple_commands(cmd):
            if _argv_is_dangerous(toks):
                return True
            # Recurse into `bash -c`, `eval`, and `python -c` / `perl -e` payloads.
            payload = _shell_c_payload(toks) or _eval_or_interp_payload(toks)
            if payload and (_rmtree_in_code(payload) or is_dangerous(payload, _depth + 1)):
                return True
    except Exception:
        # Never let the safety check itself crash — but do not silently pass a
        # command we failed to analyse if it *looks* destructive.
        return bool(re.search(r"\b(rm|dd|mkfs|wipefs|shred|rmtree)\b", cmd))
    return False


# ── Per-step approval gate ──────────────────────────────────────────────────
# The safety promise is "TuxGenie never changes your system without your OK".
# is_dangerous() hard-blocks catastrophic commands, but ordinary state-changing
# ones (installs, service restarts, edits) still need consent. To keep diagnosis
# fast, read-only commands run automatically; anything that could change the
# system is shown and confirmed. Power users can set auto_approve to opt out.

class _AbortSession(Exception):
    """Raised when the user chooses to abort the whole AI session at a prompt."""


# Tools that only read/report state. Dual-use tools (systemctl, ip, docker, git,
# apt…) are listed here but guarded by _WRITE_SUBCMDS below.
_READ_ONLY_CMDS = {
    "ls", "dir", "cat", "bat", "head", "tail", "less", "more", "zcat", "zless",
    "grep", "egrep", "fgrep", "zgrep", "rg", "ag", "cut", "sort", "uniq", "wc",
    "find", "locate", "which", "whereis", "type", "file", "stat", "readlink",
    "realpath", "pwd", "tree", "du", "df", "free", "ps", "pgrep", "pidof", "top",
    "htop", "uptime", "uname", "hostname", "whoami", "id", "groups", "who", "w",
    "last", "date", "echo", "printf", "env", "printenv", "locale", "true", "false",
    "systemctl", "journalctl", "dmesg", "loginctl", "timedatectl",
    "ip", "ifconfig", "ss", "netstat", "route", "arp", "ping", "ping6",
    "traceroute", "tracepath", "dig", "nslookup", "host", "getent", "nmcli",
    "iw", "iwconfig", "rfkill", "lsblk", "lsusb", "lspci", "lscpu", "lsmod",
    "blkid", "findmnt", "modinfo", "sensors", "acpi", "dmidecode", "lshw",
    "upower", "inxi", "vmstat", "iostat", "mpstat", "dpkg", "dpkg-query",
    "apt-cache", "apt", "snap", "flatpak", "pip", "pip3", "conda", "docker",
    "podman", "kubectl", "git", "ldd", "sysctl", "cmp", "diff", "nproc",
    "getconf", "tty", "column", "xxd", "od", "strings", "md5sum", "sha256sum",
}

# Sub-commands / flags that turn an otherwise read-only tool into a mutating one.
_WRITE_SUBCMDS = {
    "systemctl":  {"start", "stop", "restart", "reload", "reload-or-restart",
                   "try-restart", "reload-or-try-restart", "enable", "disable",
                   "mask", "unmask", "set-default", "isolate", "kill",
                   "daemon-reload", "daemon-reexec", "edit", "set-property",
                   "reset-failed", "poweroff", "reboot", "halt", "suspend",
                   "hibernate", "hybrid-sleep", "suspend-then-hibernate",
                   "rescue", "emergency"},
    "loginctl":   {"lock-session", "terminate-session", "kill-session",
                   "terminate-user", "kill-user", "unlock-session",
                   "poweroff", "reboot"},
    "timedatectl": {"set-time", "set-timezone", "set-ntp", "set-local-rtc"},
    "ip":         {"add", "del", "delete", "set", "flush", "change", "replace"},
    "nmcli":      {"up", "down", "add", "del", "delete", "modify", "edit",
                   "connect", "disconnect", "reload", "reapply", "load", "clone"},
    "rfkill":     {"block", "unblock"},
    "docker":     {"run", "rm", "rmi", "stop", "start", "kill", "exec", "build",
                   "pull", "push", "prune", "system", "volume", "network", "create",
                   "restart", "commit", "tag", "load", "import", "compose"},
    "podman":     {"run", "rm", "rmi", "stop", "start", "kill", "exec", "build",
                   "pull", "push", "prune"},
    "kubectl":    {"apply", "delete", "create", "edit", "scale", "patch", "replace",
                   "drain", "cordon", "uncordon"},
    "git":        {"push", "reset", "clean", "rebase", "commit", "checkout", "switch",
                   "merge", "rm", "mv", "stash", "cherry-pick", "revert", "am",
                   "apply", "gc", "prune", "config", "fetch", "pull"},
    "snap":       {"install", "remove", "refresh", "revert", "disable", "enable",
                   "alias", "stop", "start", "set"},
    "flatpak":    {"install", "uninstall", "update", "remove", "override", "repair"},
    "apt":        {"install", "remove", "purge", "upgrade", "full-upgrade",
                   "autoremove", "update", "dist-upgrade"},
    "pip":        {"install", "uninstall"},
    "pip3":       {"install", "uninstall"},
    "conda":      {"install", "remove", "update", "create"},
    "dpkg":       {"-i", "--install", "-r", "--remove", "-P", "--purge",
                   "--configure", "--unpack"},
    "sysctl":     {"-w", "--write", "-p", "--load"},
}


def _toks_are_read_only(toks) -> bool:
    """True only when this argv is confidently non-mutating."""
    if not toks:
        return False
    # Never auto-run a shell/interpreter — the payload can do anything.
    prog0 = os.path.basename(toks[0])
    if prog0 in _SHELL_WRAPPERS or prog0 in (
            "python", "python2", "python3", "perl", "ruby", "node", "nodejs"):
        return False
    if _shell_c_payload(toks) is not None:
        return False
    prog = prog0
    rest = toks[1:]
    if prog not in _READ_ONLY_CMDS:
        return False
    writes = _WRITE_SUBCMDS.get(prog)
    if writes and any(a in writes for a in rest):
        return False
    if prog == "find" and any(
            a in ("-delete", "-exec", "-execdir", "-ok", "-okdir",
                  "-fprint", "-fprintf", "-fprint0", "-fls") for a in rest):
        return False
    if prog == "apt-cache":
        subs = [a for a in rest if not a.startswith("-")]
        if subs and subs[0] not in {
                "search", "show", "showpkg", "showsrc", "depends", "rdepends",
                "policy", "madison", "pkgnames", "stats", "dumpavail", "unmet"}:
            return False
    if prog == "sysctl" and any("=" in a and not a.startswith("-") for a in rest):
        return False
    if prog in ("pip", "pip3") and "config" in rest and any(
            a in ("set", "unset", "edit") for a in rest):
        return False
    if prog == "git":
        # `git -c key=value` can set core.sshCommand for this run. `git log -c`
        # is a combined-diff flag and stays read-only.
        for i, a in enumerate(rest):
            if a == "-c" and i + 1 < len(rest) and "=" in rest[i + 1]:
                return False
            if a.startswith("-c") and "=" in a:
                return False
    if prog == "journalctl" and any(
            a.startswith("--vacuum") or a in ("--rotate", "--flush", "--sync")
            for a in rest):
        return False
    if prog == "nmcli":
        joined = " ".join(rest).lower()
        if re.search(r"\b(?:radio|networking)\b.*\b(?:on|off)\b", joined):
            return False
        if "hostname" in rest:
            return False
    if prog == "git":
        if "branch" in rest and any(a in ("-D", "-d", "--delete") for a in rest):
            return False
        if "remote" in rest and any(
                a in ("add", "remove", "rm", "set-url", "rename") for a in rest):
            return False
    if prog == "date" and any(
            a in ("-s", "--set") or a.startswith("--set=") for a in rest):
        return False
    if prog == "hostname" and any(not a.startswith("-") for a in rest):
        return False
    if prog == "dmesg" and any(
            a in ("-C", "-c", "--clear", "--console-off") for a in rest):
        return False
    if prog == "iw" and "disconnect" in rest:
        return False
    if prog == "iwconfig" and any(a in ("txpower", "essid", "mode", "key") for a in rest):
        return False
    if prog == "env" and rest:
        # Bare `env` is fine (printenv); any payload was already unwrapped above.
        return False
    return True


def _is_read_only(cmd: str) -> bool:
    """Conservative: True only when we're confident the command cannot change
    system state (no sudo, no redirection/tee, no known write sub-command).
    Wrappers like `env`/`timeout` are unwrapped; shells/interpreters never
    auto-run. Anything uncertain returns False so the user is asked."""
    s = (cmd or "").strip()
    if not s:
        return False
    if re.search(r"\bsudo\b", s):
        return False
    if re.search(r"(?<!\d)>>?", s) or re.search(r"\btee\b", s):   # writes to a file/device
        return False
    # Pipelines / process substitutions that feed a shell are never read-only.
    if re.search(r"\|\s*(?:sudo\s+)?(?:ba|z|k|da)?sh\b", s, re.I):
        return False
    try:
        simple = _split_simple_commands(s)
    except Exception:
        return False
    if not simple:
        return False
    return all(_toks_are_read_only(toks) for toks in simple)


_METAPKG_RE = re.compile(
    r'\b('
    r'(?:ubuntu|kubuntu|xubuntu|lubuntu|ubuntustudio|edubuntu|ubuntu-mate|ubuntukylin)-desktop'
    r'|ubuntu-desktop-minimal|ubuntu-standard|ubuntu-server|ubuntu-gnome-desktop'
    r'|gnome-core|gnome-shell|kde-plasma-desktop|kde-standard|kde-full|plasma-desktop'
    r'|xfce4|cinnamon-desktop-environment|mate-desktop-environment|task-[a-z0-9-]+'
    r')\b', re.IGNORECASE)

def _is_scope_explosion(cmd: str) -> bool:
    """True if an apt install would pull in a whole desktop environment / tasksel
    metapackage. A small request ('update cursor') should never do this — it's
    almost always the model misunderstanding, so we confirm even under 'yes to
    all'. tasksel '^pattern^' installs count too."""
    if not re.search(r'\bapt(?:-get)?\b[^|&;]*\binstall\b', cmd, re.IGNORECASE):
        return False
    if re.search(r'\binstall\b[^|&;]*\^[a-z0-9+.-]+\^', cmd, re.IGNORECASE):
        return True
    return bool(_METAPKG_RE.search(cmd))


# High-risk shapes that must be confirmed EVEN under auto-approve / "yes to all".
# These are the categories most likely to arrive via prompt-injection (untrusted
# file contents, command output or log lines steering the model) and that the
# is_dangerous() hard-block intentionally doesn't ban outright (they have
# legitimate uses — e.g. official curl|bash installers). auto_approve is a
# convenience for ordinary installs/service restarts; it must never silently run
# remote-code-execution or overwrite system configuration.
_HIGH_RISK_RE = [
    (re.compile(r'\b(?:curl|wget|fetch)\b[^|]*\|\s*(?:sudo\s+)?(?:ba|z|k|da)?sh\b', re.I),
     "downloads a script and pipes it straight into a shell"),
    (re.compile(r'\b(?:curl|wget|fetch)\b[^|]*\|\s*(?:sudo\s+)?(?:python|perl|ruby|node)\b', re.I),
     "downloads code and pipes it into an interpreter"),
    (re.compile(r'(?:>>?|\btee\b(?:\s+-a)?)\s*/(?:etc|boot|usr|lib|lib64|sys)/', re.I),
     "writes to a protected system location"),
    (re.compile(r'\bchmod\b\s+(?:-[A-Za-z]*R[A-Za-z]*\s+)\S*\s*/(?:etc|boot|usr|lib|lib64|var|root)\b', re.I),
     "recursively changes permissions on a system directory"),
    (re.compile(r'\bchown\b\s+(?:-[A-Za-z]*R[A-Za-z]*\s+)\S+\s+/(?:etc|boot|usr|lib|lib64|var|root)?\b', re.I),
     "recursively changes ownership on a system path"),
]

def _high_risk_reason(cmd: str):
    """Return a human reason if `cmd` is high-risk (confirm even under auto-approve), else None."""
    for rx, reason in _HIGH_RISK_RE:
        if rx.search(cmd):
            return reason
    return None


def _approval_gate(cmd, requires_root, backend, approve_state):
    """Decide whether to run an AI-proposed command. Returns True to run, False
    to skip; raises _AbortSession to stop the whole session. Read-only commands
    run silently; state-changing ones are confirmed unless auto_approve is set.
    A small set of HIGH-RISK shapes (remote-pipe-to-shell, writes to system
    config, recursive perms on system dirs) are always confirmed, even under
    auto_approve — these are the likeliest prompt-injection payloads."""
    reason = _high_risk_reason(cmd)
    if reason:
        print(f"\n  {YELLOW}{BOLD}⚠  High-risk command — it {reason}.{R}")
        print(f"  {DIM}This always needs your explicit OK, even with auto-approve on.{R}")
        if not sys.stdin.isatty():
            print(f"  {YELLOW}⚠  Skipped — a high-risk command needs explicit approval.{R}")
            return False
        try:
            ans = input(f"  {BOLD}Run it anyway?{R} [{C('y',RED,BOLD)}=yes  {C('n',GREEN,BOLD)}=no]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            raise _AbortSession()
        return ans in ("y", "yes")
    # Scope guard: installing a full desktop metapackage from a simple request is
    # almost always a misread (e.g. "update cursor" → apt install ubuntu-desktop).
    # Force an explicit confirmation EVEN under auto-approve / "yes to all".
    if _is_scope_explosion(cmd):
        print(f"\n  {YELLOW}{BOLD}⚠  Hold on — this installs a whole desktop environment, not one app.{R}")
        print(f"  {DIM}It can pull in dozens of extra programs. If you were updating or")
        print(f"  installing a single app, choose No and try just its name")
        print(f"  (e.g. {BOLD}update cursor{R}{DIM} or {BOLD}install vlc{R}{DIM}).{R}")
        if not sys.stdin.isatty():
            print(f"  {YELLOW}⚠  Skipped — a full-desktop install needs explicit approval.{R}")
            return False
        try:
            ans = input(f"  {BOLD}Install the full desktop metapackage anyway?{R} "
                        f"[{C('y',RED,BOLD)}=yes  {C('n',GREEN,BOLD)}=no]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            raise _AbortSession()
        return ans in ("y", "yes")
    if getattr(backend, "auto_approve", False) or approve_state.get("all"):
        return True
    if not requires_root and _is_read_only(cmd):
        return True
    if not sys.stdin.isatty():
        print(f"  {YELLOW}⚠  Skipped — needs your approval but the session is non-interactive.{R}")
        return False
    prompt = (f"  {BOLD}Run this?{R} [{C('y',GREEN,BOLD)}=yes  {C('n',YELLOW,BOLD)}=skip  "
              f"{C('a',RED,BOLD)}=abort  {C('A',CYAN,BOLD)}=yes to all]: ")
    try:
        raw = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        raise _AbortSession()
    ans = raw.lower()
    if raw == "A" or ans in ("all", "yes-all", "yall"):
        approve_state["all"] = True
        return True
    if ans in ("a", "abort", "q", "quit"):
        raise _AbortSession()
    if ans in ("", "y", "yes"):
        return True
    return False


# ── Passthrough: commands that run directly without calling Claude ─────────────
# Each entry: (compiled_regex, risk_level, human_readable_description)
# Risk levels: "safe" | "moderate" | "dangerous"
_PASSTHROUGH = [
    # ── apt / apt-get ──────────────────────────────────────────────────────────
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+update\s*$"),
     "safe",     "Refresh package lists from repositories"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+upgrade\s*$"),
     "moderate", "Upgrade all installed packages"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+dist-upgrade\s*$"),
     "moderate", "Full distribution upgrade"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+full-upgrade\s*$"),
     "moderate", "Full upgrade (removes conflicting packages)"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+autoremove(?:\s+--purge)?\s*$"),
     "moderate", "Remove unused dependency packages"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+autoclean\s*$"),
     "safe",     "Remove outdated cached package files"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+clean\s*$"),
     "safe",     "Clear entire local package cache"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+install\s+[\w\-\+\.\~]+(?:\s+[\w\-\+\.\~]+)*\s*$"),
     "moderate", "Install package(s)"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+remove\s+[\w\-\+\.]+(?:\s+[\w\-\+\.]+)*\s*$"),
     "moderate", "Remove package(s)"),
    (re.compile(r"^\s*sudo\s+apt(?:-get)?\s+purge\s+[\w\-\+\.]+(?:\s+[\w\-\+\.]+)*\s*$"),
     "moderate", "Purge package(s) and their config files"),
    (re.compile(r"^\s*apt(?:-cache)?\s+search\s+.+$"),
     "safe",     "Search for packages"),
    (re.compile(r"^\s*apt(?:-cache)?\s+show\s+[\w\-\.]+\s*$"),
     "safe",     "Show package details"),
    # ── systemctl ──────────────────────────────────────────────────────────────
    (re.compile(r"^\s*(?:sudo\s+)?systemctl\s+status\s+[\w\.\-@\\]+\s*$"),
     "safe",     "Check service status"),
    (re.compile(r"^\s*sudo\s+systemctl\s+start\s+[\w\.\-@\\]+\s*$"),
     "moderate", "Start service"),
    (re.compile(r"^\s*sudo\s+systemctl\s+stop\s+[\w\.\-@\\]+\s*$"),
     "moderate", "Stop service"),
    (re.compile(r"^\s*sudo\s+systemctl\s+restart\s+[\w\.\-@\\]+\s*$"),
     "moderate", "Restart service"),
    (re.compile(r"^\s*sudo\s+systemctl\s+reload\s+[\w\.\-@\\]+\s*$"),
     "moderate", "Reload service configuration"),
    (re.compile(r"^\s*sudo\s+systemctl\s+enable\s+[\w\.\-@\\]+\s*$"),
     "moderate", "Enable service to start at boot"),
    (re.compile(r"^\s*sudo\s+systemctl\s+disable\s+[\w\.\-@\\]+\s*$"),
     "moderate", "Disable service from starting at boot"),
    (re.compile(r"^\s*(?:sudo\s+)?systemctl\s+list-units(?:\s+--\S+)*\s*$"),
     "safe",     "List active systemd units"),
    # ── snap ───────────────────────────────────────────────────────────────────
    (re.compile(r"^\s*sudo\s+snap\s+install\s+[\w\-\.]+(?:\s+--[\w\-=]+)*\s*$"),
     "moderate", "Install snap package"),
    (re.compile(r"^\s*sudo\s+snap\s+remove\s+[\w\-\.]+\s*$"),
     "moderate", "Remove snap package"),
    (re.compile(r"^\s*sudo\s+snap\s+refresh\s*(?:[\w\-\.]+)?\s*$"),
     "moderate", "Update snap package(s)"),
    (re.compile(r"^\s*snap\s+list\s*$"),
     "safe",     "List installed snaps"),
    (re.compile(r"^\s*snap\s+find\s+.+$"),
     "safe",     "Search for snaps"),
    # ── flatpak ────────────────────────────────────────────────────────────────
    (re.compile(r"^\s*flatpak\s+install\s+(?:--[\w\-]+\s+)*[\w\.\-]+\s*$"),
     "moderate", "Install flatpak app"),
    (re.compile(r"^\s*flatpak\s+remove\s+[\w\.\-]+\s*$"),
     "moderate", "Remove flatpak app"),
    (re.compile(r"^\s*flatpak\s+update\s*$"),
     "moderate", "Update all flatpak apps"),
    (re.compile(r"^\s*flatpak\s+list\s*$"),
     "safe",     "List installed flatpaks"),
    # ── system info (read-only) ────────────────────────────────────────────────
    (re.compile(r"^\s*df(?:\s+-[hHiTa]+)?\s*$"),
     "safe",     "Show disk space usage"),
    (re.compile(r"^\s*free(?:\s+-[hmgbkst]+)?\s*$"),
     "safe",     "Show memory usage"),
    (re.compile(r"^\s*uptime\s*$"),
     "safe",     "Show system uptime and load"),
    (re.compile(r"^\s*uname(?:\s+-[a-zA-Z]+)?\s*$"),
     "safe",     "Show kernel/OS info"),
    (re.compile(r"^\s*lsb_release(?:\s+-[a-z]+)?\s*$"),
     "safe",     "Show Linux distribution info"),
    (re.compile(r"^\s*top\s*$"),
     "safe",     "Interactive process viewer"),
    (re.compile(r"^\s*htop\s*$"),
     "safe",     "Interactive process viewer (htop)"),
    (re.compile(r"^\s*ps\s+(?:aux|auxf|ef|e|u)\s*$"),
     "safe",     "List running processes"),
    (re.compile(r"^\s*lscpu\s*$"),
     "safe",     "Show CPU information"),
    (re.compile(r"^\s*lsblk(?:\s+-\w+)?\s*$"),
     "safe",     "Show block devices"),
    (re.compile(r"^\s*lsusb(?:\s+-v)?\s*$"),
     "safe",     "List USB devices"),
    (re.compile(r"^\s*lspci(?:\s+-[a-z]+)?\s*$"),
     "safe",     "List PCI devices"),
    # ── networking ────────────────────────────────────────────────────────────
    (re.compile(r"^\s*ip\s+(?:addr|address|link|route|r|neigh|a)\s*$"),
     "safe",     "Show network interfaces/routes"),
    (re.compile(r"^\s*ifconfig\s*$"),
     "safe",     "Show network interfaces"),
    (re.compile(r"^\s*ping\s+(?:-c\s+\d+\s+)?[\w\.\-]+\s*$"),
     "safe",     "Ping a host"),
    (re.compile(r"^\s*netstat(?:\s+-\w+)?\s*$"),
     "safe",     "Show network connections"),
    (re.compile(r"^\s*ss(?:\s+-\w+)?\s*$"),
     "safe",     "Show socket statistics"),
    (re.compile(r"^\s*nslookup\s+[\w\.\-]+\s*$"),
     "safe",     "DNS lookup"),
    (re.compile(r"^\s*dig\s+[\w\.\-]+(?:\s+\w+)?\s*$"),
     "safe",     "DNS query"),
    (re.compile(r"^\s*traceroute\s+[\w\.\-]+\s*$"),
     "safe",     "Trace network route to host"),
    (re.compile(r"^\s*curl\s+-[Iss]+\s+https?://[\w\.\-/]+\s*$"),
     "safe",     "HTTP request (info/headers only)"),
    # ── logs ──────────────────────────────────────────────────────────────────
    (re.compile(r"^\s*(?:sudo\s+)?journalctl(?:\s+(?:-[a-zA-Z]+|--\S+|[\w\.\-@]+))*\s*$"),
     "safe",     "View systemd journal logs"),
    (re.compile(r"^\s*(?:sudo\s+)?dmesg(?:\s+-[a-zA-Z]+)?\s*$"),
     "safe",     "View kernel ring buffer (boot messages)"),
    # ── reboot / shutdown (dangerous) ─────────────────────────────────────────
    (re.compile(r"^\s*sudo\s+reboot\s*$"),
     "dangerous", "Reboot the system now"),
    (re.compile(r"^\s*sudo\s+shutdown\s+-[hrP]\s+(?:now|\d+)\s*(?:.*)$"),
     "dangerous", "Shut down the system"),
    (re.compile(r"^\s*sudo\s+poweroff\s*$"),
     "dangerous", "Power off the system"),
]

# Commands whose first word is an interactive full-screen app — don't run
# inside TuxGenie's output stream, just inform the user.
_INTERACTIVE_CMDS = frozenset([
    "vim", "vi", "nano", "emacs", "less", "more", "man",
    "top", "htop", "btop", "iotop", "iftop", "nethogs", "atop", "glances",
    "mc", "ranger", "ncdu", "mutt", "irssi", "tmux", "screen",
    "nmtui", "cfdisk", "parted", "gdisk", "cgdisk",
    "ftp", "sftp", "telnet",
])

# Auto-inject -y for package managers that prompt interactively.
# User already confirmed at TuxGenie level — second prompt is redundant.
_NEEDS_YES_RE = re.compile(
    r"^\s*(?:sudo\s+)?apt(?:-get)?\s+(?:upgrade|dist-upgrade|full-upgrade|install|remove|purge|autoremove)\b"
    r"|^\s*sudo\s+snap\s+(?:install|remove|refresh)\b"
    r"|^\s*(?:sudo\s+)?flatpak\s+(?:install|remove|update)\b"
    r"|^\s*(?:sudo\s+)?dnf\s+(?:install|remove|upgrade|update)\b"
    r"|^\s*(?:sudo\s+)?yum\s+(?:install|remove|upgrade|update)\b"
    r"|^\s*(?:sudo\s+)?pacman\s+-S\b"
    r"|^\s*(?:sudo\s+)?zypper\s+(?:install|remove|update)\b"
)

# Shell builtins — no file in PATH but valid bash commands.
_SHELL_BUILTINS = frozenset([
    'history', 'alias', 'unalias', 'export', 'declare', 'typeset',
    'local', 'readonly', 'set', 'unset', 'shopt', 'let', 'eval',
    'source', '.', 'type', 'command', 'builtin', 'enable', 'help',
    'jobs', 'bg', 'fg', 'wait', 'disown', 'suspend', 'times',
    'dirs', 'pushd', 'popd', 'hash', 'ulimit', 'umask',
    'getopts', 'caller', 'fc', 'bind', 'compgen', 'complete',
    'cd', 'pwd', 'echo', 'printf', 'test', 'true', 'false',
    'kill', 'trap', 'read', 'mapfile', 'readarray',
    'exec', 'logout', 'newgrp', 'login',
    # bash keyword constructs (type -t returns 'keyword')
    'if', 'then', 'else', 'elif', 'fi', 'for', 'while', 'do',
    'done', 'case', 'esac', 'in', 'function', 'select', 'until',
    'return', 'break', 'continue', 'coproc', 'time', '[[', ']]',
])

# Comprehensive set of known Linux executables.
# Ensures detection works even when the tool is not installed on the
# current machine — covers every command in the user's workflow.
_KNOWN_LINUX_CMDS = frozenset([
    # File & directory
    'ls','ll','la','dir','vdir','cat','tac','nl','od','xxd','strings',
    'head','tail','less','more','most','bat','cp','mv','rm','mkdir',
    'rmdir','touch','ln','readlink','realpath','basename','dirname',
    'stat','file','tree','du','df','lsof','truncate','dd','sync',
    'shred','wipe','install','mktemp',
    # Search
    'grep','egrep','fgrep','rg','ag','ack','find','locate','updatedb',
    'which','whereis','type','whatis','apropos',
    # Text processing
    'awk','gawk','sed','cut','sort','uniq','wc','tr','diff','patch',
    'comm','join','paste','fold','fmt','pr','expand','unexpand',
    'split','csplit','tee','xargs','column','rev','nl','od','hexdump',
    # Archives & compression
    'tar','zip','unzip','gzip','gunzip','bzip2','bunzip2','xz','unxz',
    'zcat','zless','7z','7za','7zr','rar','unrar','ar','cpio',
    # Network
    'ping','ping6','traceroute','tracepath','mtr','ss','netstat',
    'ip','ifconfig','iwconfig','nmcli','nmtui','ethtool','brctl',
    'arp','arping','route','dig','nslookup','host','dnsdomainname',
    'whois','curl','wget','nc','ncat','nmap','tcpdump','wireshark',
    'tshark','iptraf','nethogs','iftop','bmon','vnstat','speedtest',
    'ssh','scp','rsync','sftp','ftp','smbclient','nfs','mount.nfs',
    # Firewall & security
    'ufw','iptables','ip6tables','firewall-cmd','nft','fail2ban-client',
    'openssl','gpg','gpg2','ssh-keygen','ssh-copy-id','ssh-agent',
    'certbot','chroot',
    # Process & system
    'ps','pstree','pgrep','pkill','killall','nice','renice','nohup',
    'watch','timeout','strace','ltrace','perf','ldd','nm','objdump',
    'uptime','top','htop','btop','atop','iotop','iftop','glances','nethogs',
    'vmstat','iostat','sar','mpstat','dstat','sysstat','nmon','bmon',
    'free','who','w','last','lastlog','faillog','ac','users',
    # Hardware & kernel
    'lshw','lsusb','lspci','lscpu','lsblk','lsmod','lsdev',
    'modprobe','modinfo','rmmod','insmod','depmod',
    'dmidecode','hwinfo','inxi','sensors','acpi','acpitool',
    'uname','arch','udevadm','dmesg',
    # Disk & storage
    'fdisk','gdisk','cfdisk','cgdisk','parted','gparted',
    'mkfs','mkfs.ext4','mkfs.xfs','mkfs.btrfs','mkfs.vfat',
    'fsck','e2fsck','xfs_repair','badblocks','tune2fs','resize2fs',
    'blkid','findmnt','mount','umount','mountpoint',
    'losetup','swapon','swapoff','mkswap',
    'hdparm','smartctl','nvme','lvm','pvdisplay','vgdisplay','lvdisplay',
    # Package managers
    'apt','apt-get','apt-cache','dpkg','dpkg-query',
    'snap','flatpak','appimage',
    'dnf','yum','rpm','rpm2cpio',
    'pacman','yay','paru','makepkg',
    'zypper','rpm','emerge','portage',
    'pip','pip3','pipx','conda','brew','nix','guix',
    # System management
    'systemctl','service','journalctl','timedatectl','localectl',
    'hostnamectl','loginctl','machinectl','systemd-analyze',
    'init','telinit','runlevel','chkconfig','update-rc.d',
    'crontab','at','atq','atrm','batch',
    'shutdown','reboot','poweroff','halt','suspend','hibernate',
    # User management
    'adduser','useradd','userdel','usermod','passwd','chpasswd',
    'groupadd','groupdel','groupmod','gpasswd','newgrp',
    'su','sudo','doas','visudo','vipw','vigr',
    'chage','chfn','chsh','whoami','who','id','groups','getent',
    # Permissions & ACL
    'chmod','chown','chgrp','chattr','lsattr','getfacl','setfacl',
    'umask','newuidmap','newgidmap',
    # System info
    'date','cal','hwclock','timedatectl','uptime','hostname',
    'uname','lsb_release','os-release','bc','expr','factor',
    'seq','shuf','yes','sleep','timeout',
    # Crypto & hashing
    'md5sum','sha1sum','sha256sum','sha512sum','sha224sum','sha384sum',
    'sum','cksum','b2sum','base64','base32',
    # Terminal & session
    'clear','reset','tput','stty','script','scriptreplay',
    'wall','write','mesg','talk','tty','w',
    'tmux','screen','byobu','zellij',
    # Scripting utilities
    'bash','sh','zsh','fish','dash','ksh','tcsh',
    'env','printenv','nohup','xargs','parallel','flock',
    'logger','notify-send','zenity','dialog','whiptail',
    # Editors (non-interactive listing)
    'ed','ex','grep',
    # Version control
    'git','svn','hg','cvs','bzr',
    # Containers & VMs
    'docker','docker-compose','podman','buildah','skopeo',
    'kubectl','helm','k3s','minikube','vagrant','virtualbox',
    # Monitoring
    'prometheus','grafana','netdata','zabbix',
    # Web servers
    'nginx','apache2','httpd','caddy','lighttpd',
    # Databases
    'mysql','mysqldump','mysqladmin','psql','pg_dump','sqlite3',
    'redis-cli','mongosh','mongo',
    # Misc
    'bc','dc','units','cal','ncal','banner','figlet','lolcat',
    'fortune','cowsay','sl','cmatrix',
    'ffmpeg','imagemagick','convert','identify','exiftool',
    'jq','yq','xmllint','csvtool',
    'make','cmake','gcc','g++','clang','python3','python','node','npm',
    'cargo','go','java','javac','mvn','gradle',
])

_NL_UPDATE_RE = re.compile(
    r"^\s*(?:please\s+)?"
    r"(?:"
        r"(?:update|upgrade)\s+"
        r"(?:my|this|the)?\s*"
        r"(?:pc|system|computer|laptop|machine|os|distro|"
        r"everything|all|all\s+packages|all\s+apps|all\s+software|"
        r"packages|apps|software)"
    r"|"
        r"system\s+(?:update|upgrade)"
    r"|"
        r"(?:check|run)\s+(?:for\s+)?(?:system\s+)?(?:update|updates|upgrade|upgrades)"
    r")"
    r"\s*[.!?]?\s*$",
    re.IGNORECASE,
)

# Dist-upgrade phrases: "upgrade to 26.04 LTS", "upgrade ubuntu to next LTS", etc.
# Anchored on 'upgrade'/'update' + 'to' + version-signal. The .{0,80}? in the middle
# lets extra words like "recently released" through while limiting blast radius.
# We require either .04 or an explicit "lts" / "next"/"latest" keyword so we don't
# accidentally catch "upgrade my app to v2.0" type sentences.
_NL_DIST_UPGRADE_RE = re.compile(
    r"^\s*(?:please\s+|i\s+(?:want|need|would\s+like)\s+(?:to\s+))?"
    r"(?:upgrade|update)\b.{0,80}?"
    r"to\s+(?:\w+\s+){0,3}(?:ubuntu\s+)?"
    r"(?:\d{2}\.04\b|\d{2}(?:\.\d{2})?\s*lts|next\s+(?:lts|ubuntu)|latest\s+(?:lts|ubuntu))"
    r"\s*[.!?]?\s*$",
    re.IGNORECASE,
)

def _system_update_cmd_for_phrase(text: str):
    """If the user's natural-language input means 'update my system', return the
    right command for this distro. Otherwise None."""
    if not _NL_UPDATE_RE.match(text or ""):
        return None
    if shutil.which("apt-get") or shutil.which("apt"):
        return "sudo apt-get update -q && sudo apt-get upgrade -y"
    if shutil.which("dnf"):
        return "sudo dnf upgrade -y"
    if shutil.which("pacman"):
        return "sudo pacman -Syu --noconfirm"
    if shutil.which("zypper"):
        return "sudo zypper --non-interactive update"
    if shutil.which("apk"):
        return "sudo apk update && sudo apk upgrade"
    if shutil.which("xbps-install"):
        return "sudo xbps-install -Su -y"
    return None


def _no_new_release(text):
    """True when Ubuntu's upgrader reports the machine is already current.

    LTS installs with Prompt=lts print a different sentence when the next LTS
    is not out yet ("no development version of an LTS") — that is success, not
    a failed upgrade.
    """
    t = (text or "").lower()
    return (
        "no new release found" in t
        or "no development version of an lts" in t
        or "there is no development version of an lts" in t
    )


# Distros that ship their own major-version path. Ubuntu's do-release-upgrade
# looks for the next *Ubuntu* and will not upgrade these — it either says
# "No new release found" (exit 1 → os.system 256) or, worse, tries to turn
# them into Ubuntu and breaks the desktop.
_OS_UPGRADE_OWN = {
    "zorin": {
        "name": "Zorin OS",
        "tool": None,
        "cmd": None,
        "why": "Zorin publishes its own major versions. Ubuntu's do-release-upgrade "
               "looks for the next Ubuntu — it will not upgrade Zorin, and running "
               "it when a new Ubuntu exists can break the desktop.",
    },
    "mint": {
        "name": "Linux Mint",
        "tool": "mintupgrade",
        "cmd": "sudo mintupgrade",
        "why": "Linux Mint upgrades with mintupgrade, not Ubuntu's do-release-upgrade.",
    },
    "pop": {
        "name": "Pop!_OS",
        "tool": "pop-upgrade",
        "cmd": "sudo pop-upgrade release upgrade",
        "why": "Pop!_OS upgrades with pop-upgrade, not Ubuntu's do-release-upgrade.",
    },
    "elementary": {
        "name": "elementary OS",
        "tool": None,
        "cmd": None,
        "why": "elementary OS publishes its own major versions. Ubuntu's "
               "do-release-upgrade will not upgrade elementary.",
    },
}


def _os_upgrade_own_distro(flavour=None):
    """Meta for Mint/Zorin/Pop/elementary, or None on vanilla Ubuntu/Debian."""
    return _OS_UPGRADE_OWN.get(flavour if flavour is not None else _debian_flavour())


def _probe_release_upgrade():
    """Check-only: ('current'|'available'|'unavailable'|'unknown', output)."""
    if not shutil.which("do-release-upgrade"):
        return "unavailable", ""
    try:
        r = subprocess.run(
            ["do-release-upgrade", "-c"],
            capture_output=True, text=True, timeout=90,
        )
        blob = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    except Exception as exc:
        return "unknown", str(exc)
    if _no_new_release(blob):
        return "current", blob
    if r.returncode == 0:
        return "available", blob
    return "unknown", blob


def _os_upgrade_report_own(own, os_str=""):
    """Tell derivative users the truth — no fake 'code 256' failure."""
    name = own.get("name") or "This OS"
    label = os_str or name
    ok(f"{label} is already on its current release.")
    info("Everyday patches are [12] Check for Updates — that is what keeps the system current.")
    print(f"  {DIM}{own.get('why', '')}{R}")
    tool = own.get("tool")
    cmd = own.get("cmd")
    if tool and shutil.which(tool) and cmd:
        print(f"\n  {DIM}Official upgrade tool found: {tool}{R}")
        try:
            ch = input(f"  {BOLD}Run {tool} now? [y/n]:{R} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if ch in ("y", "yes"):
            print()
            os.system(cmd)
            return
    info(f"A new {name} version will show up here when {name} publishes it.")


def _os_upgrade_report_current(os_str="", probe_blob=""):
    label = os_str or "This system"
    ok(f"{label} is already the latest release.")
    blob = (probe_blob or "").lower()
    if "lts" in (label + " " + blob).lower() or "no development version of an lts" in blob:
        info("This LTS stays on the LTS track. The next major LTS is not out yet.")
        print(f"  {DIM}Interim (non-LTS) releases are not offered from [13] — "
              f"that would leave LTS. Ubuntu only enables that if you set "
              f"Prompt=normal yourself.{R}")
    info("Use [12] Check for Updates for everyday package updates — nothing more to do.")


def _run_dist_upgrade():
    """Run an Ubuntu/Debian distribution upgrade via do-release-upgrade.
    Uses os.system() so the interactive TUI gets the real terminal TTY —
    subprocess.Popen with pipes would break the interactive installer."""
    own = _os_upgrade_own_distro()
    if own:
        print()
        _os_upgrade_report_own(own)
        return

    if not shutil.which("do-release-upgrade"):
        err("'do-release-upgrade' is not available on this system.")
        info("This upgrade tool is Ubuntu/Debian-specific.")
        return

    status, blob = _probe_release_upgrade()
    if status == "current" or _no_new_release(blob):
        print()
        _os_upgrade_report_current(probe_blob=blob)
        return
    if status != "available":
        warn("Could not confirm a new Ubuntu release is available.")
        if blob:
            for line in blob.splitlines():
                if line.strip():
                    print(f"  {DIM}{line.strip()}{R}")
        info("Nothing was changed. Use [12] for package updates, or retry [13] later.")
        return

    print(f"\n  {BG_NAVY}{BWHITE}{BOLD}  🚀 Ubuntu Distribution Upgrade  {R}\n")
    if blob and status == "available":
        for line in blob.splitlines():
            if line.strip():
                print(f"  {DIM}{line.strip()}{R}")
        print()

    # Quick disk-space pre-check
    free_gb = "?"
    try:
        res = subprocess.run(
            "df --output=avail -BG / | tail -1",
            shell=True, capture_output=True, text=True, timeout=5
        )
        raw = res.stdout.strip().rstrip("G")
        free_gb = raw if raw.isdigit() else "?"
    except Exception:
        pass

    gb = int(free_gb) if free_gb.isdigit() else 0
    gb_col = GREEN if gb >= 15 else (YELLOW if gb >= 10 else RED)

    warn("This replaces your entire OS and cannot be safely interrupted.")
    print(f"  {DIM}Free space on /:{R}  {gb_col}{BOLD}{free_gb} GB{R}  {DIM}(10 GB minimum recommended){R}")
    warn("Ensure you have AC power and a stable internet connection.")
    warn("The upgrade takes 1–2 hours — back up important files first.")
    print()

    try:
        ans = input(
            f"  {BOLD}Start the upgrade now?{R}  "
            f"{C('yes', GREEN, BOLD)} / {C('no', RED, BOLD)}: "
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return

    if ans not in ("y", "yes"):
        info("Upgrade cancelled — staying on current release.")
        return

    print(f"\n  {CYAN}Handing over to Ubuntu's upgrade tool…{R}")
    print(f"  {DIM}Follow the prompts in the upgrade TUI. TuxGenie resumes when it's done.{R}\n")

    # os.system() runs in the same terminal session — do-release-upgrade gets a real TTY
    # Plain do-release-upgrade only — never -d (would move LTS users to a dev release).
    rc = os.system("sudo do-release-upgrade")

    print()
    if rc == 0:
        ok(f"{BOLD}Upgrade complete!{R} Welcome to the new Ubuntu release.")
        info("A reboot is recommended: sudo reboot")
        return
    # do-release-upgrade exits 1 (os.system → 256) when already current.
    if rc in (1, 256):
        try:
            status2, blob2 = _probe_release_upgrade()
        except Exception:
            status2, blob2 = "unknown", ""
        if status2 == "current" or _no_new_release(blob2):
            _os_upgrade_report_current(probe_blob=blob2)
            return
    warn(f"Upgrade exited with code {rc}. Some steps may need attention.")
    info("Check the log: /var/log/dist-upgrade/main.log")


# ── Update a single named app (deterministic — never ask the AI) ───────────────
# "update cursor" must upgrade the Cursor editor, not be (mis)read by the model
# as the mouse pointer. We map common vendor apps to their real package and
# upgrade JUST that package, bypassing the AI entirely (faster, free, correct).
_APP_UPDATE_ALIASES = {
    "cursor": "cursor",
    "chrome": "google-chrome-stable", "google chrome": "google-chrome-stable",
    "google-chrome": "google-chrome-stable",
    "edge": "microsoft-edge-stable", "microsoft edge": "microsoft-edge-stable",
    "brave": "brave-browser", "brave browser": "brave-browser",
    "vscode": "code", "vs code": "code", "visual studio code": "code", "code": "code",
    "vlc": "vlc", "firefox": "firefox", "chromium": "chromium",
    "spotify": "spotify-client", "slack": "slack-desktop", "discord": "discord",
    "zoom": "zoom", "teamviewer": "teamviewer", "anydesk": "anydesk",
    "warp": "warp-terminal", "zed": "zed", "obsidian": "obsidian",
    "opera": "opera-stable", "vivaldi": "vivaldi-stable",
}

# Words that mean "the whole system", handled by _system_update_cmd_for_phrase /
# the dist-upgrade path — never treat these as a single-app update.
_APP_UPDATE_STOPWORDS = {
    "pc", "system", "computer", "laptop", "machine", "os", "distro", "ubuntu",
    "linux", "everything", "all", "packages", "apps", "app", "software",
    "kernel", "drivers", "driver", "firmware", "tuxgenie",
}

_NL_APP_UPDATE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:update|upgrade)\s+(?:my\s+|the\s+)?"
    r"([a-z0-9][a-z0-9 .+_-]{1,40}?)"
    r"(?:\s+(?:app|application|editor|browser|program|package))?"
    r"\s*[.!?]?\s*$",
    re.IGNORECASE,
)

def _dpkg_installed(pkg: str) -> bool:
    """True when dpkg reports this package as installed. Never raises."""
    try:
        r = subprocess.run(
            ["dpkg-query", "-W", "-f", "${Status}", pkg],
            capture_output=True, text=True, timeout=5)
        return r.returncode == 0 and "install ok installed" in (r.stdout or "")
    except Exception:
        return False


_dpkg_status_installed = _dpkg_installed


def _apt_unrelated_dpkg_noise(text: str) -> bool:
    """True when apt/dpkg failed on a *different* half-configured package
    (classic: nvidia-dkms after a successful purge of something else)."""
    t = (text or "").lower()
    if not t:
        return False
    markers = (
        "not fully installed or removed",
        "errors were encountered while processing",
        "dependency problems - leaving unconfigured",
        "dependency problems prevent configuration",
        "package post-installation script subprocess returned error",
        "bad return status for module build",
    )
    return any(m in t for m in markers)


def _extract_failed_dpkg_pkgs(text: str) -> list:
    """Package names listed under 'Errors were encountered while processing:'."""
    text = text or ""
    names = []
    m = re.search(
        r"Errors were encountered while processing:\s*((?:\s+[^\n]+)+)",
        text, re.IGNORECASE)
    if m:
        for ln in m.group(1).splitlines():
            pkg = ln.strip().rstrip("*")
            if pkg and re.fullmatch(r"[a-z0-9][a-z0-9+._:-]*", pkg, re.I):
                names.append(pkg)
    # Fallback: nvidia-dkms / nvidia-driver lines in configure failures.
    for m2 in re.finditer(
            r"dpkg:\s+error processing package\s+([a-z0-9][a-z0-9+._:-]*)",
            text, re.I):
        if m2.group(1) not in names:
            names.append(m2.group(1))
    return names[:8]


def _warn_unrelated_apt_dpkg_noise(out: str = "", err: str = "") -> None:
    """Explain that remove/install hit a broken *other* package (often NVIDIA DKMS)."""
    text = f"{out or ''}\n{err or ''}"
    if not _apt_unrelated_dpkg_noise(text):
        print(f"  {DIM}Apt still reported an error afterward — often a different "
              f"broken package. Type {BOLD}drivers{R}{DIM} or ask "
              f"\"fix broken packages\".{R}")
        return
    failed = _extract_failed_dpkg_pkgs(text)
    warn("Your app is gone, but apt is blocked by other broken packages:")
    if failed:
        for p in failed:
            print(f"   {DIM}•{R} {BOLD}{p}{R}")
    else:
        print(f"   {DIM}• half-configured packages (often nvidia-dkms / drivers){R}")
    if any("nvidia" in p.lower() or "dkms" in p.lower() for p in failed) or \
            "nvidia" in text.lower() or "dkms" in text.lower():
        print(f"  {DIM}NVIDIA driver modules failed to build for this kernel — "
              f"every apt install/remove will keep showing this until drivers are fixed.{R}")
        print(f"  {DIM}Next: type {BOLD}drivers{R}{DIM}  ·  or ask "
              f"\"fix broken nvidia packages\"{R}")
    else:
        print(f"  {DIM}Next: type {BOLD}drivers{R}{DIM} or ask "
              f"\"fix broken packages\" "
              f"(sudo dpkg --configure -a / apt -f install).{R}")


def _app_remove_succeeded(method: str, target: str, rc: int,
                          out: str = "", err: str = "") -> bool:
    """True when the target app is actually gone — even if apt exit≠0 because of
    unrelated dpkg configure failures (nvidia-dkms, etc.)."""
    method = (method or "").lower()
    if method == "apt":
        return not _dpkg_installed(target)
    if method == "snap":
        return rc == 0 or not _snap_installed(target)
    if method == "flatpak":
        return rc == 0 or not _flatpak_installed(target)
    return rc == 0


def _report_app_remove_result(name: str, method: str, target: str, rc: int,
                              out: str = "", err: str = "") -> bool:
    """Print success/failure for an uninstall; return True if the app is gone."""
    if _app_remove_succeeded(method, target, rc, out, err):
        ok(f"{name} removed.")
        if method == "apt" and rc != 0:
            _warn_unrelated_apt_dpkg_noise(out, err)
        return True
    warn(f"Couldn't remove {name} (exit {rc}).")
    if method == "apt" and _apt_unrelated_dpkg_noise(f"{out or ''}\n{err or ''}"):
        print(f"  {DIM}Apt also reported broken packages — type {BOLD}drivers{R}{DIM} "
              f"or ask \"fix broken packages\" after checking the app is still listed.{R}")
    return False

def _snap_installed(name: str) -> bool:
    try:
        r = subprocess.run(["snap", "list", name],
                           capture_output=True, text=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False

def _flatpak_installed(name: str) -> bool:
    try:
        r = subprocess.run(["flatpak", "list", "--app", "--columns=application"],
                           capture_output=True, text=True, timeout=5)
        return any(name.lower() in ln.lower() for ln in r.stdout.splitlines())
    except Exception:
        return False


_NL_APP_REMOVE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:remove|uninstall|delete)\s+(?:my\s+|the\s+)?"
    r"([a-z0-9][a-z0-9 .+_-]{1,40}?)"
    r"(?:\s+(?:app|application|editor|browser|program|package))?"
    r"\s*[.!?]?\s*$",
    re.IGNORECASE,
)

# Plain-English install of a single named app — route to the catalog before AI.
_NL_APP_INSTALL_RE = re.compile(
    r"^\s*(?:please\s+)?(?:install|get|add|setup|set\s*up)\s+(?:my\s+|the\s+|an?\s+)?"
    r"([a-z0-9][a-z0-9 .+_-]{1,40}?)"
    r"(?:\s+(?:app|application|editor|browser|program|package|player|"
    r"media\s+player|client))?"
    r"\s*[.!?]?\s*$",
    re.IGNORECASE,
)


def _app_install_catalog_for_phrase(text: str):
    """If the input means 'install <named catalog app>', return
    (entry, catalog_list, history_tag, item_label). Otherwise None — so a known
    catalog title never burns an AI call just to install VLC / Chrome / etc."""
    m = _NL_APP_INSTALL_RE.match((text or "").strip())
    if not m:
        return None
    name = m.group(1).strip().lower()
    if name in _APP_UPDATE_STOPWORDS:
        return None
    # Prefer the human-facing catalog name; aliases (vlc → vlc) still resolve
    # via substring / exact match in resolve_catalog_entry.
    candidates = [name]
    alias = _APP_UPDATE_ALIASES.get(name)
    if alias and alias not in candidates:
        candidates.append(alias)
    for catalog, tag, label in (
        (APP_CATALOG, "install_apps", "app"),
        (AI_CATALOG, "install_ai", "AI tool"),
    ):
        for cand in candidates:
            entry = resolve_catalog_entry(cand, catalog)
            if entry:
                return (entry, catalog, tag, label)
    return None



def _app_remove_cmd_for_phrase(text: str):
    """If the input means 'remove <a single named app>', return
    (cmd, label, requires_root) that uninstalls ONLY that app via however it's
    actually installed (apt / snap / flatpak). Otherwise None — so removal of a
    known app never needs the AI. Only routes when the app is genuinely installed,
    so it can't delete the wrong thing or a whole meta-package; whole-system words
    ('everything', 'all packages') are refused and left to other handlers."""
    m = _NL_APP_REMOVE_RE.match((text or "").strip())
    if not m:
        return None
    name = m.group(1).strip().lower()
    if name in _APP_UPDATE_STOPWORDS:
        return None
    candidates = []
    alias = _APP_UPDATE_ALIASES.get(name)
    if alias:
        candidates.append(alias)
    token = name.replace(" ", "-")
    if token not in candidates:
        candidates.append(token)
    apt = bool(shutil.which("apt-get") or shutil.which("apt"))
    for pkg in candidates:
        if apt and _dpkg_installed(pkg):
            return (f"sudo apt-get remove -y {pkg}", pkg, True)
        if shutil.which("snap") and _snap_installed(pkg):
            return (f"sudo snap remove {pkg}", pkg, True)
        if shutil.which("flatpak") and _flatpak_installed(pkg):
            return (f"flatpak uninstall -y {pkg}", pkg, False)
    return None


# ── Remove-Apps catalog (the mirror of the install catalog) ─────────────────────
# Packages that must NEVER be offered for one-click removal — uninstalling them
# can break boot, the desktop session, package management, or TuxGenie itself.
_APP_REMOVE_DENYLIST = {
    "ubuntu-desktop", "ubuntu-session", "ubuntu-minimal", "ubuntu-standard",
    "gnome-shell", "gnome-session", "gnome-session-bin", "gnome-control-center",
    "gnome-terminal", "gdm3", "mutter", "nautilus", "xorg", "xwayland",
    "plasma-desktop", "plasma-workspace", "sddm", "kwin", "kwin-x11", "kwin-wayland",
    "systemd", "systemd-sysv", "init", "network-manager", "dbus", "policykit-1",
    "polkitd", "snapd", "flatpak", "apt", "dpkg", "bash", "coreutils", "sudo",
    "libc6", "software-properties-gtk", "software-properties-common",
    "tuxgenie",
}

# Snap "apps" that are really bases/runtimes/themes — never user apps to remove.
_SNAP_BASE_DENYLIST = {
    # Runtimes / bases / themes.
    "core", "core18", "core20", "core22", "core24", "snapd", "bare",
    "gtk-common-themes", "gnome-3-28-1804", "gnome-3-34-1804", "gnome-3-38-2004",
    "gnome-42-2204", "gnome-46-2404", "mesa-2404", "ffmpeg-2404",
    # Ubuntu system/infrastructure snaps — NOT user apps. Removing these can
    # break printing (cups), the software store, codecs, or system integration.
    "cups", "snap-store", "snapd-desktop-integration", "desktop-security-center",
    "firmware-updater", "prompting-client", "chromium-ffmpeg",
}


def _looks_like_system_snap(name):
    """True for snaps that are bases/runtimes or Ubuntu system infrastructure
    rather than user-facing apps — kept out of the Remove-Apps list so a beginner
    can't one-click uninstall printing, the store, or codec/integration snaps."""
    if name in _SNAP_BASE_DENYLIST:
        return True
    if name.endswith(("-platform", "-ffmpeg")):
        return True
    if name.startswith(("firmware-", "prompting-", "desktop-security")):
        return True
    if "snapd" in name:
        return True
    return False


def _looks_like_system_pkg(pkg):
    """True for apt packages that are runtimes, toolchains, fonts, kernels, or
    shared sub-packages rather than user-facing apps — so the Remove-Apps list
    stays to real apps (vlc, gimp, brave-browser…) and never offers to purge a
    language runtime or a '-common'/'-data' base package."""
    if pkg.startswith(("python3", "python2", "openjdk", "default-jre", "default-jdk",
                        "gir1.2-", "linux-", "fonts-", "gcc-", "g++-")):
        return True
    if pkg.endswith(("-common", "-data", "-doc", "-dbg", "-dev", "-core",
                     "-jre", "-jdk", "-headers", "-runtime")):
        return True
    return False


def _remove_cmd_for(method, target, root):
    """Deterministic uninstall command for an installed app, chosen by HOW it was
    installed. Returns (command, requires_root) or (None, False). apt purges then
    autoremoves orphaned dependencies (apt only removes deps no other manual
    package needs, so this is safe); flatpak needs sudo only for system installs."""
    if method == "apt":
        return (f"sudo apt-get purge -y {target} && sudo apt-get autoremove -y", True)
    if method == "snap":
        return (f"sudo snap remove {target}", True)
    if method == "flatpak":
        base = f"flatpak uninstall -y {target}"
        return (f"sudo {base}", True) if root else (base, False)
    return (None, False)


def _installed_user_apps():
    """Enumerate the user-FACING apps actually installed on this machine (never
    system libraries), across apt, snap and flatpak, so they can be uninstalled
    from a catalog. Critical system packages and TuxGenie itself are excluded.
    Returns a list of {id, name, cat, desc, method, target, root}."""
    apps, seen = [], set()

    def _add(name, method, target, root, desc):
        key = (method, target)
        if not target or key in seen:
            return
        seen.add(key)
        apps.append({"name": name or target, "method": method, "target": target,
                     "root": bool(root), "desc": desc,
                     "cat": {"apt": "APT packages", "snap": "Snap",
                             "flatpak": "Flatpak"}[method]})

    # Flatpak — an explicit, clean app list (id · name · version · scope).
    if shutil.which("flatpak"):
        try:
            r = subprocess.run(
                ["flatpak", "list", "--app",
                 "--columns=application,name,version,installation"],
                capture_output=True, text=True, timeout=15)
            for ln in r.stdout.splitlines():
                parts = ln.split("\t") if "\t" in ln else re.split(r"\s{2,}", ln)
                parts = [p.strip() for p in parts if p.strip()]
                if not parts:
                    continue
                appid = parts[0]
                nm    = parts[1] if len(parts) > 1 else appid
                ver   = parts[2] if len(parts) > 2 else ""
                scope = parts[3] if len(parts) > 3 else "system"
                _add(nm, "flatpak", appid, scope.lower().startswith("system"),
                     ("Flatpak · " + ver).strip(" ·"))
        except Exception:
            pass

    # Snap — skip bases/runtimes/themes.
    if shutil.which("snap"):
        try:
            r = subprocess.run(["snap", "list"], capture_output=True, text=True, timeout=15)
            for ln in r.stdout.splitlines()[1:]:   # drop header
                cols = ln.split()
                if not cols:
                    continue
                nm = cols[0]
                if _looks_like_system_snap(nm):
                    continue
                ver = cols[1] if len(cols) > 1 else ""
                _add(nm, "snap", nm, True, ("Snap · " + ver).strip(" ·"))
        except Exception:
            pass

    # apt — packages the USER explicitly installed (apt-mark showmanual) that also
    # ship a .desktop launcher. That intersection is the reliable "real app, not a
    # library" signal; system-critical packages are then filtered by the denylist.
    if shutil.which("dpkg"):
        try:
            manual = set(subprocess.run(["apt-mark", "showmanual"],
                                        capture_output=True, text=True, timeout=20).stdout.split())
        except Exception:
            manual = set()
        owners = set()
        try:
            r = subprocess.run(
                "dpkg -S /usr/share/applications/*.desktop "
                "$HOME/.local/share/applications/*.desktop 2>/dev/null",
                shell=True, capture_output=True, text=True, timeout=20)
            for ln in r.stdout.splitlines():
                if ":" not in ln:
                    continue
                for p in ln.split(":", 1)[0].split(","):
                    owners.add(p.strip())
        except Exception:
            pass
        for pkg in sorted(manual & owners):
            if pkg in _APP_REMOVE_DENYLIST or _looks_like_system_pkg(pkg):
                continue
            _add(pkg.replace("-", " ").title(), "apt", pkg, True, "apt · " + pkg)

    apps.sort(key=lambda a: (a["cat"], a["name"].lower()))
    for i, a in enumerate(apps, 1):
        a["id"] = i
    return apps


def _app_update_cmd_for_phrase(text: str):
    """If the input means 'update <a single named app>', return (cmd, label) that
    upgrades ONLY that app with the right package manager. Otherwise None. Only
    routes when the resolved package is actually installed, so it can never turn
    into an accidental fresh install of something huge."""
    m = _NL_APP_UPDATE_RE.match((text or "").strip())
    if not m:
        return None
    name = m.group(1).strip().lower()
    if name in _APP_UPDATE_STOPWORDS:
        return None
    apt = bool(shutil.which("apt-get") or shutil.which("apt"))
    candidates = []
    alias = _APP_UPDATE_ALIASES.get(name)
    if alias:
        candidates.append(alias)
    token = name.replace(" ", "-")
    if token not in candidates:
        candidates.append(token)
    for pkg in candidates:
        if apt and _dpkg_installed(pkg):
            return (f"sudo apt-get update -q && sudo apt-get install --only-upgrade -y {pkg}", pkg)
        if shutil.which("snap") and _snap_installed(pkg):
            return (f"sudo snap refresh {pkg}", pkg)
    return None


# English function-words that almost never appear as bare tokens in a real
# shell command, but are everywhere in plain-English sentences. Used to catch
# "franz is installed but it doesn't open" (first word IS a real program, yet
# the input is clearly a question for the AI, not a command to execute).
_NL_STOPWORDS = frozenset("""
a an the is are am was were be been being it its i we you he she they my your
our their this that these those when where why what who how but and or nor so
because if then than not no does doesnt doesn dont don isnt arent cant wont
cannot couldnt shouldnt wouldnt please to of in on at for with without after
before while about from into over under again still just only every any some
me him her them keeps keep working works open opens opening click clicking
clicked doesn't don't isn't can't won't it's i'm there here now
""".split())

def _looks_like_sentence(parts):
    """True if the tokens read like an English sentence rather than a command:
    several function-words, and no flags or paths (quoted args stay one token,
    so `-m "fix it when it opens"` is not tripped)."""
    if len(parts) < 4:
        return False
    if any(p.startswith('-') for p in parts):
        return False
    if any(p.startswith(('/', '~', './', '../')) or '/' in p for p in parts):
        return False
    hits = sum(1 for p in parts if p.strip(".,!?;:'\"").lower() in _NL_STOPWORDS)
    return hits >= 2


def _looks_like_command(text):
    """
    Return (True, first_word) if text looks like a shell command.
    Detects: executables in PATH, absolute/relative paths, shell builtins.
    Returns (False, '') for natural language input.
    """
    stripped = text.strip()
    if not stripped:
        return False, ''
    try:
        parts = shlex.split(stripped)
    except ValueError:
        return False, ''
    if not parts:
        return False, ''

    # Plain-English sentence → send to the AI, even if the first word happens to
    # be a real program in PATH (e.g. "franz is installed but it doesn't open").
    if _looks_like_sentence(parts):
        return False, ''

    first = parts[0]
    # Unwrap privilege escalation prefixes
    idx = 0
    while idx < len(parts) and parts[idx] in ('sudo', 'doas', 'pkexec'):
        idx += 1
    effective = parts[idx] if idx < len(parts) else first

    # Absolute path
    if effective.startswith('/'):
        return os.path.isfile(effective), effective

    # Relative path (./foo or ../foo)
    if effective.startswith('./') or effective.startswith('../'):
        return os.path.isfile(effective), effective

    # Common English words/verbs that share names with system utilities.
    # Must be checked BEFORE builtins so "set up a printer", "help me with git",
    # "install chrome browser" all go to AI instead of running as commands.
    _ENGLISH_WORDS = frozenset([
        'install', 'select', 'find', 'locate', 'link', 'sort', 'cut',
        'diff', 'touch', 'stat', 'head', 'tail', 'join', 'split',
        'test', 'time', 'wait', 'watch', 'run', 'start', 'stop',
        'open', 'close', 'show', 'list', 'check', 'fix', 'help',
        'make', 'build', 'clean', 'reset', 'update', 'upgrade',
        'set', 'get', 'put',
    ])
    if effective in _ENGLISH_WORDS:
        rest = stripped[len(effective):].strip()
        if rest:
            words_after = rest.split()
            # Flags (start with -) or paths (start with / ~ .) indicate a real command
            has_flag = any(w.startswith('-') for w in words_after)
            has_path = any(w.startswith('/') or w.startswith('~') or w.startswith('.') for w in words_after)
            if not has_flag and not has_path:
                return False, ''  # Plain English phrase → send to AI
        # Has flags/paths, or no rest → treat as command if it exists
        if effective in _SHELL_BUILTINS:
            return True, effective
        if shutil.which(effective):
            return True, effective
        return False, ''

    # Shell builtins (no file in PATH but valid bash commands)
    if effective in _SHELL_BUILTINS:
        return True, effective

    # Look up in PATH
    if shutil.which(effective):
        return True, effective

    # Known Linux command — even if not installed on this machine,
    # treat it as a command so it runs (and fails gracefully) rather
    # than being sent to AI. Covers tools on the user's machine that
    # may be absent in the dev environment.
    if effective in _KNOWN_LINUX_CMDS:
        return True, effective

    # Last resort: ask bash itself if it knows this command
    # Catches functions, aliases loaded in .bashrc, and edge cases
    try:
        probe = subprocess.run(
            ['bash', '-c', f'type -t {shlex.quote(effective)} 2>/dev/null'],
            capture_output=True, text=True, timeout=2)
        if probe.stdout.strip() in ('file', 'builtin', 'function', 'alias', 'keyword'):
            return True, effective
    except Exception:
        pass

    return False, ''

def _classify_cmd_risk(cmd, effective_word):
    """
    Classify the risk level of a command.
    Returns 'safe' | 'moderate' | 'dangerous'.
    """
    # Hard-coded danger patterns always win
    if is_dangerous(cmd):
        return 'dangerous'

    # Check _PASSTHROUGH list for known risk labels
    for pattern, risk, _ in _PASSTHROUGH:
        if pattern.match(cmd):
            return risk

    # Heuristics for unknown commands
    # sudo + destructive verbs → moderate
    if re.search(r'\bsudo\b', cmd):
        return 'moderate'

    # Pure read-only commands
    _READ_ONLY = frozenset([
        'ls', 'cat', 'less', 'more', 'head', 'tail', 'grep', 'find',
        'echo', 'printf', 'pwd', 'whoami', 'id', 'date', 'uptime',
        'df', 'du', 'free', 'ps', 'top', 'htop', 'uname', 'lscpu',
        'lsblk', 'lsusb', 'lspci', 'ip', 'ifconfig', 'ss', 'netstat',
        'ping', 'dig', 'nslookup', 'traceroute', 'curl', 'wget',
        'git', 'docker', 'systemctl', 'journalctl', 'dmesg',
        'which', 'whereis', 'type', 'file', 'stat', 'wc', 'sort',
        'uniq', 'cut', 'awk', 'sed', 'tr', 'diff', 'comm',
        'env', 'printenv', 'set', 'export', 'history',
    ])
    if effective_word in _READ_ONLY:
        return 'safe'

    return 'moderate'

_INSTALL_INTENT_RE  = re.compile(r"\b(install|set\s*up|get)\b", re.I)
_LOCAL_FILE_HINT_RE = re.compile(r"(\.deb\b|\bdeb\b|\bdownload(?:ed|s)?\b|\blocal file\b)", re.I)
# Words to strip when working out which app the user means, so what's left is the
# app name to match against a downloaded filename.
_LOCAL_DEB_STOPWORDS = {
    "i", "want", "to", "install", "set", "up", "get", "the", "a", "an", "my",
    "this", "that", "on", "in", "pc", "computer", "laptop", "machine", "system",
    "deb", "version", "file", "files", "downloaded", "download", "folder",
    "downloads", "please", "local", "from", "of", "it", "already", "have", "has",
    "using", "use", "with", "package", "and", "or", "for", "app", "application",
}


def _local_deb_install_for_phrase(text: str):
    """If the user asked to install an app AND referenced a downloaded/.deb file,
    find the matching .deb they already downloaded (~/Downloads, ~) and return
    (install_cmd, filename) to install THAT with apt — which also resolves its
    dependencies. Returns None if there's no download hint or no matching file,
    so the AI never has to guess a filename or fabricate a download URL."""
    import glob
    t = (text or "").strip()
    if not (_INSTALL_INTENT_RE.search(t) and _LOCAL_FILE_HINT_RE.search(t)):
        return None
    tokens = [w for w in re.findall(r"[a-z0-9]+", t.lower())
              if w not in _LOCAL_DEB_STOPWORDS and len(w) >= 3]
    if not tokens:
        return None
    debs = []
    for d in ("~/Downloads", "~/downloads", "~"):
        debs += glob.glob(os.path.join(os.path.expanduser(d), "*.deb"))
    debs = [p for p in set(debs) if os.path.isfile(p)]
    if not debs:
        return None
    debs.sort(key=lambda p: os.path.getmtime(p), reverse=True)   # newest first
    for p in debs:
        base = os.path.basename(p).lower()
        if any(tok in base for tok in tokens):
            return (f"sudo apt-get install -y {shlex.quote(p)}", os.path.basename(p))
    return None


def _confirm_typed_command() -> bool:
    """Explicit yes before a command the user typed that can change the system.

    Enter / anything other than y is a no. A non-interactive session cannot
    approve, so the command is skipped.
    """
    if not sys.stdin.isatty():
        print(f"  {YELLOW}⚠  Skipped — this command changes the system and needs "
              f"a yes in a terminal.{R}")
        return False
    try:
        ans = input(f"  {BOLD}Run this?{R} "
                    f"[{C('y', GREEN, BOLD)}=yes  {C('n', YELLOW, BOLD)}=no]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(f"  {YELLOW}Cancelled — nothing was changed.{R}")
        return False
    if ans in ("y", "yes"):
        return True
    print(f"  {YELLOW}Cancelled — nothing was changed.{R}")
    return False


def try_passthrough(user_input, session_log, backend=None, bctx=None):
    """
    If user_input looks like a shell command, run it directly without
    calling Claude. Works for ANY command in PATH — not just a fixed list.
    Returns True if handled, False to fall back to AI (natural language).
    On failure, offers AI explanation if backend is available.
    """
    cmd = (user_input or "").strip()

    # Natural-language Slow-PC / "why is it slow?" — deterministic scan + safe
    # fixes first (Phase 4). Falls through only if we somehow can't run it.
    if _looks_like_slow_pc(cmd):
        try:
            feat_performance(backend, bctx or base_ctx(), session_log)
        except Exception as e:
            warn(f"Quick speed-up hit a snag ({e}) — asking the AI instead.")
            return False
        return True

    # Phase B crisis playbooks — Wi-Fi, NVIDIA, audio, bad update, dual-boot.
    _ctx = bctx or base_ctx()
    for _matcher, _kind, _label in (
        (_looks_like_wifi_crisis, "wifi", "Wi-Fi"),
        (_looks_like_nvidia_crisis, "nvidia", "NVIDIA"),
        (_looks_like_audio_crisis, "audio", "audio"),
        (_looks_like_bad_update_crisis, "bad_update", "update/boot rescue"),
        (_looks_like_dualboot_crisis, "dualboot", "dual-boot"),
    ):
        if _matcher(cmd):
            try:
                _run_crisis_playbook(_kind, backend, _ctx, session_log)
            except Exception as e:
                warn(f"{_label} playbook hit a snag ({e}) — asking the AI instead.")
                return False
            return True

    # DNS / wrong clock — everyday failures that must not burn AI tokens first.
    if _looks_like_dns_crisis(cmd):
        try:
            feat_network(backend, _ctx, session_log)
        except Exception as e:
            warn(f"DNS/network playbook hit a snag ({e}) — asking the AI instead.")
            return False
        return True
    if _looks_like_time_sync(cmd):
        try:
            feat_time_sync(backend, _ctx, session_log)
        except Exception as e:
            warn(f"Clock sync hit a snag ({e}) — asking the AI instead.")
            return False
        return True

    # Known menu playbooks — natural language should not burn AI tokens.
    for _rx, _label, _fn in (
        (r"(?is)^\s*(?:virtualbox|vboxdrv).{0,50}(?:fail|failed|not working|broken)",
         "health", feat_health),
        (r"(?is)^\s*(?:failed\s+services?|a service failed|systemd.{0,24}fail)",
         "health", feat_health),
        (r"(?is)^\s*(?:free\s+up\s+(?:disk\s+)?space|disk\s+(?:is\s+)?full|"
         r"clean\s+(?:up\s+)?(?:my\s+)?disk|running\s+out\s+of\s+(?:disk\s+)?space)"
         r"\s*[.!?]?\s*$",
         "disk", feat_disk),
        (r"(?is)^\s*(?:my\s+)?(?:bluetooth|headphones?).{0,40}"
         r"(?:not working|won'?t pair|not (?:found|connecting)|broken)"
         r"\s*[.!?]?\s*$",
         "bluetooth", feat_bluetooth),
        (r"(?is)^\s*(?:my\s+)?(?:printer).{0,40}"
         r"(?:not (?:working|detected|printing)|won'?t print|broken)"
         r"\s*[.!?]?\s*$",
         "printer", feat_printer),
        (r"(?is)^\s*(?:my\s+)?(?:webcam|camera).{0,40}"
         r"(?:not working|black screen|not detected|broken)"
         r"\s*[.!?]?\s*$",
         "webcam", feat_webcam),
        (r"(?is)^\s*(?:(?:my\s+)?(?:battery).{0,30}(?:drain|dying|not charging)|"
         r"laptop (?:overheating|too hot)|battery life)"
         r"\s*[.!?]?\s*$",
         "battery", feat_battery),
        (r"(?is)^\s*(?:(?:wrong|bad) resolution|second monitor|hdmi not|"
         r"(?:my\s+)?(?:display|monitor|screen).{0,30}(?:not working|blank|wrong))"
         r"\s*[.!?]?\s*$",
         "display", feat_display),
    ):
        if re.match(_rx, cmd):
            try:
                _fn(backend, _ctx, session_log)
            except Exception as e:
                warn(f"{_label} playbook hit a snag ({e}) — asking the AI instead.")
                return False
            return True

    # Phase C — local AI / snapshot phrases (no AI needed to route).
    if re.match(
        r"(?is)^\s*(?:use\s+)?(?:local\s+ai|ollama|offline\s+ai)"
        r"(?:\s+please)?\s*[.!?]?\s*$",
        cmd,
    ):
        if _ollama_reachable():
            model = _ollama_pick_model(load_cfg().get("ollama_model"))
            save_cfg({"provider": "ollama", "ollama_model": model})
            ok(f"Switched to Ollama (local · {model}). Restart TuxGenie or continue — "
               f"new AI calls use the local model.")
        else:
            warn("Ollama is not running yet.")
            print(f"  {DIM}Install from menu 99 → Ollama, then: "
                  f"{CYAN}ollama pull llama3.2:3b{R}")
            save_cfg({"provider": "ollama"})
            info("Ollama set as preferred provider — it will activate when the daemon is up.")
        return True
    if re.match(
        r"(?is)^\s*(?:backup\s+(?:my\s+)?(?:config|settings|system)"
        r"|create\s+(?:a\s+)?(?:config\s+)?snapshot"
        r"|snapshot\s+(?:my\s+)?(?:config|settings))\s*[.!?]?\s*$",
        cmd,
    ):
        try:
            feat_backup(backend, _ctx, session_log)
        except Exception as e:
            warn(f"Backup hit a snag ({e}).")
        return True
    if re.match(
        r"(?is)^\s*(?:restore\s+(?:my\s+)?(?:backup|snapshot|config)"
        r"|undo\s+(?:my\s+)?(?:changes|last\s+session)"
        r"|roll\s*back)\s*[.!?]?\s*$",
        cmd,
    ):
        try:
            feat_rollback(backend, _ctx, session_log)
        except Exception as e:
            warn(f"Rollback hit a snag ({e}).")
        return True

    # Natural-language system update — run the right command for this distro
    # without burning AI tokens. "update this pc", "upgrade my system", etc.
    sys_update_cmd = _system_update_cmd_for_phrase(cmd)
    if sys_update_cmd:
        print(f"\n  {CYAN}⚡ {sys_update_cmd}{R}")
        sudo_pw = None
        if sys_update_cmd.lstrip().startswith("sudo "):
            try:
                sudo_pw = get_or_cache_sudo_password()
            except KeyboardInterrupt:
                return True
        # System updates routinely take 10–60 minutes; never kill apt at 120s.
        rc, _stdout, _stderr = run_cmd_live(sys_update_cmd, sudo_password=sudo_pw, timeout=3600)
        if rc == 0:
            ok("System is up to date.")
        else:
            err(f"Update failed (exit code {rc}). Try running it in a terminal.")
        return True

    # Single-app update: "update cursor", "upgrade chrome" — upgrade JUST that
    # app deterministically (never the AI, which could misread "cursor" as the
    # mouse pointer and install a whole desktop).
    app_upd = _app_update_cmd_for_phrase(cmd)
    if app_upd:
        upd_cmd, label = app_upd
        print(f"\n  {CYAN}⚡ Updating {label}…{R}")
        print(f"  {DIM}{upd_cmd}{R}")
        sudo_pw = None
        if upd_cmd.lstrip().startswith("sudo "):
            try:
                sudo_pw = get_or_cache_sudo_password()
            except KeyboardInterrupt:
                return True
        rc, out, _err = run_cmd_live(upd_cmd, sudo_password=sudo_pw, timeout=900)
        if rc == 0:
            ok(f"{label} is up to date.")
        else:
            global _last_failed
            _last_failed = {"cmd": upd_cmd, "rc": rc, "stdout": out[:1500], "stderr": (_err or "")[:600]}
            err(f"Couldn't update {label} (exit code {rc}).")
            print(f"  {DIM}Type {BOLD}!!{R}{DIM} to ask AI to diagnose and fix this.{R}")
        session_log.append({"command": upd_cmd, "rc": rc, "source": "app-update"})
        return True

    # Single-app install: "install vlc", "get chrome" — catalog first, AI never.
    app_inst = _app_install_catalog_for_phrase(cmd)
    if app_inst:
        entry, catalog, tag, label = app_inst
        try:
            cli_install_catalog_ref(
                str(entry.get("id") or entry.get("name") or ""),
                backend, _ctx, session_log,
                catalog=catalog, history_tag=tag, item_label=label,
            )
        except Exception as e:
            warn(f"Catalog install hit a snag ({e}) — asking the AI instead.")
            return False
        return True

    # Single-app removal: "remove opera", "uninstall vlc" — uninstall JUST that
    # app the way it's actually installed (apt/snap/flatpak), deterministically,
    # so removing a known app never needs the AI.
    app_rm = _app_remove_cmd_for_phrase(cmd)
    if app_rm:
        rm_cmd, label, needs_root = app_rm
        if is_dangerous(rm_cmd):     # defensive — never bypass the hard gate
            return False
        print(f"\n  {CYAN}⚡ Removing {label}…{R}")
        print(f"  {DIM}{rm_cmd}{R}")
        sudo_pw = None
        if needs_root:
            try:
                sudo_pw = get_or_cache_sudo_password()
            except KeyboardInterrupt:
                return True
        rc, _out, _err = run_cmd_live(rm_cmd, sudo_password=sudo_pw, timeout=600)
        if rc in (130, 143) or (rc == -1 and "Cancelled" in (_err or "")):
            pass                     # user cancelled (Ctrl-C / signal) — just stop
        else:
            # Phrase path label is the package/snap/flatpak id. Detect method from
            # the command so nvidia-dkms exit-100 after a real purge is not a lie.
            _m = ("apt" if "apt" in rm_cmd else
                  "snap" if "snap " in rm_cmd else
                  "flatpak" if "flatpak " in rm_cmd else "")
            if _m:
                _report_app_remove_result(label, _m, label, rc,
                                          out=_out or "", err=_err or "")
            elif rc == 0:
                ok(f"{label} removed.")
            else:
                err(f"Couldn't remove {label} (exit code {rc}). Try a terminal, or type "
                    f"{BOLD}!!{R} to ask the AI to investigate.")
        session_log.append({"command": rm_cmd, "rc": rc, "source": "app-remove"})
        return True

    # Install a .deb the user already downloaded: "install zoho notebook, deb
    # version, file downloaded". Rather than let the AI guess a filename or
    # fabricate a download URL (both of which fail), find the matching .deb in
    # ~/Downloads and install THAT with apt (which resolves its dependencies too).
    local_deb = _local_deb_install_for_phrase(cmd)
    if local_deb:
        deb_cmd, fname = local_deb
        if is_dangerous(deb_cmd):        # defensive — never bypass the hard gate
            return False
        print(f"\n  {CYAN}⚡ Found {BOLD}{fname}{R}{CYAN} in your Downloads — installing it…{R}")
        print(f"  {DIM}{deb_cmd}{R}")
        try:
            sudo_pw = get_or_cache_sudo_password()
        except KeyboardInterrupt:
            return True
        rc, _out, _err = run_cmd_live(deb_cmd, sudo_password=sudo_pw, timeout=900)
        if rc == 0:
            ok(f"Installed {fname}.")
        elif rc in (130, 143) or (rc == -1 and "Cancelled" in (_err or "")):
            pass                          # user cancelled — just stop
        else:
            _last_failed = {"cmd": deb_cmd, "rc": rc, "stdout": _out[:1500], "stderr": (_err or "")[:600]}
            err(f"Couldn't install {fname} (exit code {rc}). Type {BOLD}!!{R} to ask the AI to investigate.")
        session_log.append({"command": deb_cmd, "rc": rc, "source": "local-deb-install"})
        return True

    # Distribution upgrade: "upgrade to 26.04 LTS" (NL) or direct do-release-upgrade command.
    # do-release-upgrade is a full-screen interactive TUI that needs a real TTY — we hand
    # control to it via os.system() rather than the subprocess-pipe path used by run_cmd_live().
    _is_direct_dru = bool(re.match(r"^\s*(?:sudo\s+)?do-release-upgrade\b", cmd, re.IGNORECASE))
    if _NL_DIST_UPGRADE_RE.match(cmd) or _is_direct_dru:
        _run_dist_upgrade()
        return True

    is_cmd, effective_word = _looks_like_command(cmd)

    if not is_cmd:
        return False  # Natural language — let AI handle it

    # Full-screen interactive apps can't run inside our output stream —
    # offer the system-terminal escape hatch (CTO: not bash-inside-TuxGenie).
    if effective_word in _INTERACTIVE_CMDS:
        print(f"\n  {YELLOW}'{effective_word}' needs a full terminal "
              f"(vim, htop, … can't run inside TuxGenie's live pane).{R}")
        try:
            ans = input(
                f"  {BOLD}Open a system terminal"
                f"{(' and run it' if cmd.strip() else '')}?{R} "
                f"[{C('Y', GREEN, BOLD)}=yes  {C('n', DIM)}=no]: "
            ).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return True
        if ans in ("", "y", "yes"):
            if open_system_terminal(cmd.strip() or effective_word):
                ok("System terminal opened. TuxGenie stays here for Fix / Install.")
            else:
                err("No desktop terminal found. Try: sudo apt install gnome-terminal")
        return True

    risk   = _classify_cmd_risk(cmd, effective_word)
    danger = risk == 'dangerous' or is_dangerous(cmd)

    # Show what we're running (transparency). State-changing commands still
    # need an explicit yes — typing them is not the same as approving them.
    print(f"\n  {CYAN}⚡ {cmd}{R}")

    # Dangerous commands (rm -rf /, fork bomb, disk wipe) — hard block.
    if danger:
        print(f"  {RED}{BOLD}⚠  Blocked: this command could permanently destroy data.{R}")
        print(f"  {DIM}Run it manually in a terminal if you are certain.{R}")
        return True

    # ── Special handling for shell builtins that need context ──────────────
    # 'history' — bash subprocess has no history; read ~/.bash_history directly
    if effective_word == 'history':
        hist_file = os.path.expanduser('~/.bash_history')
        try:
            lines = open(hist_file).read().splitlines()
            # Support: history, history 20, history -20
            args = cmd.split()[1:]
            n = 500
            if args:
                try: n = abs(int(args[-1]))
                except ValueError: pass
            shown = lines[-n:]
            start = max(1, len(lines) - n + 1)
            for idx2, l in enumerate(shown, start):
                print(f"  {DIM}{idx2:5d}  {l}{R}")
        except FileNotFoundError:
            print(f"  {DIM}(no bash history found){R}")
        ok("Done.")
        return True

    # 'cd' — cannot change TuxGenie's working dir but acknowledge it
    if effective_word == 'cd':
        parts2 = shlex.split(cmd)
        target = parts2[1] if len(parts2) > 1 else os.path.expanduser('~')
        target = os.path.expanduser(target)
        if os.path.isdir(target):
            os.chdir(target)
            ok(f"Directory: {os.getcwd()}")
        else:
            warn(f"cd: {target}: No such directory")
        return True

    # Read-only commands run immediately. Anything that can change the system
    # — including high-risk shapes like curl|sh — needs an explicit yes.
    if not _is_read_only(cmd):
        reason = _high_risk_reason(cmd)
        if reason:
            print(f"  {YELLOW}{BOLD}⚠  High-risk command — it {reason}.{R}")
        if not _confirm_typed_command():
            return "declined"

    # Get sudo password once (cached for the whole session)
    sudo_pw = None
    if re.match(r'^\s*sudo\b', cmd):
        try:
            sudo_pw = get_or_cache_sudo_password()
        except KeyboardInterrupt:
            warn("Cancelled."); return "declined"

    # Inject -y for package managers so their internal prompt doesn't abort
    exec_cmd = cmd
    if _NEEDS_YES_RE.match(cmd) and '-y' not in cmd and '--yes' not in cmd:
        exec_cmd = re.sub(
            r'((?:sudo\s+)?(?:apt(?:-get)?|snap|flatpak|dnf|yum|pacman|zypper)\s+\S+)',
            r'\1 -y', cmd, count=1)

    # Shell builtins that aren't already handled above need bash -i to run
    if effective_word in _SHELL_BUILTINS and not shutil.which(effective_word):
        exec_cmd = f'bash -i -c {shlex.quote(exec_cmd)} 2>&1'

    # Long-running operations need a much bigger timeout than the default.
    # Match apt/dnf/yum/pacman/zypper with any flags between the binary and
    # the action verb (e.g. "sudo apt -y upgrade", "apt-get --yes install foo").
    _HEAVY_PKG_RE = re.compile(
        r'^\s*(?:sudo\s+)?'
        r'(?:apt(?:-get)?|dnf|yum|pacman|zypper|snap|flatpak)'
        r'(?:\s+-{1,2}[A-Za-z0-9-]+)*'
        r'\s+(?:upgrade|full-upgrade|dist-upgrade|install|reinstall|remove|autoremove|'
        r'purge|update|refresh|-S\b|-Syu\b|system-upgrade|do-release-upgrade)',
        re.IGNORECASE)
    _HEAVY_RELEASE_RE = re.compile(
        r'^\s*(?:sudo\s+)?do-release-upgrade\b', re.IGNORECASE)
    cmd_timeout = (3600 if (_HEAVY_PKG_RE.search(exec_cmd) or
                            _HEAVY_RELEASE_RE.search(exec_cmd)) else None)
    if cmd_timeout:
        print(f"  {YELLOW}⚠  This may take 10–60 minutes. Please wait…{R}")

    print(f"  {CYAN}▶ Running…{R}")
    rc, stdout, stderr = run_cmd_live(exec_cmd, sudo_password=sudo_pw,
                                      **({"timeout": cmd_timeout} if cmd_timeout else {}))

    if rc == 0:
        ok("Done.")
    else:
        # Track for the !! shortcut (global declared once near the top of this fn)
        _last_failed = {"cmd": cmd, "rc": rc,
                        "stdout": stdout[:1500], "stderr": stderr[:600]}
        print(f"  {BRED}{BOLD}✘{R}  Exit {rc}")
        combined = (stderr or stdout).strip()
        if combined:
            for ln in combined.splitlines()[:5]:
                print(f"  {DIM}{ln}{R}")
        print(f"  {DIM}Type {BOLD}!!{R}{DIM} to ask AI to diagnose and fix this{R}")

    session_log.append({"command": cmd, "rc": rc, "source": "passthrough"})
    return True

def ask_ai(backend, system, messages, max_tokens=4096):
    return backend.ask(system, messages, max_tokens=max_tokens)

def clean_json(text):
    """Extract valid JSON from AI response, even if surrounded by extra text."""
    text = (text or "").strip()
    # Strip markdown fences
    text = re.sub(r"^```(?:json)?\s*\n?", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n?```\s*$", "", text, flags=re.MULTILINE)
    text = text.strip()

    # If it parses directly, great
    try:
        json.loads(text)
        return text
    except (json.JSONDecodeError, ValueError):
        pass

    # Find the outermost { ... } block (the actual JSON object)
    start = text.find("{")
    if start == -1:
        return text
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"' and not escape:
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return text[start:i+1]

    # Fallback: return from first { to end
    return text[start:]

def run_cmd(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True,
                           text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"Timed out after {timeout}s"
    except Exception as e:
        return -1, "", str(e)

# ── Community feedback helpers ───────────────────────────────────────────────

_GITHUB_REPO = "ramchandragada/tuxgenie"

def _open_github_issue(title, body, labels="bug"):
    """Open browser with a pre-filled GitHub issue — no token, no server."""
    import urllib.parse
    url = ("https://github.com/" + _GITHUB_REPO + "/issues/new?"
           + urllib.parse.urlencode({"title": title, "body": body, "labels": labels}))
    subprocess.Popen(["xdg-open", url],
                     start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def _sanitize_tb(tb_text):
    """Strip personal info from a traceback/error before showing or sending it.

    This is the TRUST BOUNDARY for error reporting: anything that could
    identify a user or leak a secret must be scrubbed here, because the
    output may be shown on screen, put in a GitHub issue, or sent to the
    error-reporting endpoint. Keep this list conservative and additive."""
    if not tb_text:
        return tb_text
    home = os.path.expanduser("~")
    if home and home not in ("", "/"):
        tb_text = tb_text.replace(home, "~")
    # /home/<name> and /root paths that weren't the current $HOME
    tb_text = re.sub(r'/home/[^/\s"\']+', '/home/<user>', tb_text)
    # API keys / tokens for every provider we support (+ generic OpenAI-style)
    tb_text = re.sub(r'sk-ant-[A-Za-z0-9_\-]{10,}', '[ANTHROPIC_KEY_REDACTED]', tb_text)
    tb_text = re.sub(r'AIza[A-Za-z0-9_\-]{10,}',    '[GEMINI_KEY_REDACTED]', tb_text)
    tb_text = re.sub(r'gsk_[A-Za-z0-9]{20,}',       '[GROQ_KEY_REDACTED]', tb_text)
    tb_text = re.sub(r'\bsk-[A-Za-z0-9]{20,}',      '[API_KEY_REDACTED]', tb_text)
    # Authorization headers / bearer tokens (any provider's key can ride here).
    # Bearer first, so the token is gone before the header rule collapses the label.
    tb_text = re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._\-]+', 'Bearer [REDACTED]', tb_text)
    tb_text = re.sub(r'(?i)(authorization|x-api-key|api[_-]?key)"?\s*[:=]\s*"?\S+',
                     r'\1=[REDACTED]', tb_text)
    # Email and IP addresses (IPv4 + IPv6)
    tb_text = re.sub(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}', '[EMAIL_REDACTED]', tb_text)
    tb_text = re.sub(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', '[IP_REDACTED]', tb_text)
    # IPv6: require >=4 hextets so clock timestamps (HH:MM:SS) aren't clobbered.
    tb_text = re.sub(r'\b(?:[0-9A-Fa-f]{1,4}:){4,7}[0-9A-Fa-f]{1,4}\b', '[IP6_REDACTED]', tb_text)
    # Cached sudo password if it appears in any repr/locals dump
    if _SESSION_SUDO_PW:
        tb_text = tb_text.replace(_SESSION_SUDO_PW, '[SUDO_PW_REDACTED]')
    # GitHub PATs (Insights uses a write-only token — never echo it back)
    tb_text = re.sub(r'\bghp_[A-Za-z0-9]{20,}', '[GITHUB_TOKEN_REDACTED]', tb_text)
    tb_text = re.sub(r'\bgithub_pat_[A-Za-z0-9_]{20,}', '[GITHUB_TOKEN_REDACTED]', tb_text)
    # Hostname (coarse machine identity)
    try:
        hn = os.uname().nodename
        if hn and len(hn) > 1:
            tb_text = tb_text.replace(hn, '[HOST_REDACTED]')
    except Exception:
        pass
    return tb_text

# ── Anonymous error reporting (opt-in) ─────────────────────────────────────────
# Sends scrubbed crash/AI-error reports to a Sentry project so bugs get fixed
# without every user having to file a GitHub issue by hand. Strictly opt-in
# (asked once, remembered), fully anonymous, and a silent no-op until a DSN is
# configured. The DSN is a WRITE-ONLY ingest key — safe to ship publicly; it can
# only send events in, never read anything. Override at runtime with the
# TUXGENIE_SENTRY_DSN env var (handy for testing against a throwaway project).
_SENTRY_DSN = "https://82c035c59bb2369edca529f34d406ca2@o4511041705738240.ingest.de.sentry.io/4511777723646032"

def _sentry_endpoint():
    """Parse the DSN into (store_url, public_key), or None if unset/invalid."""
    dsn = (os.environ.get("TUXGENIE_SENTRY_DSN", "").strip() or _SENTRY_DSN).strip()
    if not dsn:
        return None
    m = re.match(r'(https?)://([^@/]+)@([^/]+)/(\d+)', dsn)
    if not m:
        return None
    scheme, public_key, host, project_id = m.groups()
    public_key = public_key.split(":")[0]   # tolerate legacy "public:secret"
    return (f"{scheme}://{host}/api/{project_id}/store/", public_key)

def _distro_tag():
    """A short distro label for grouping (PRETTY_NAME), or 'unknown'."""
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')[:60]
    except Exception:
        pass
    return "unknown"

def _build_error_event(exc_type_name, summary, detail, feature="", tags=None):
    """Build a Sentry event dict. Everything user-facing is scrubbed first."""
    ev = {
        "event_id": os.urandom(16).hex(),
        "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platform": "python",
        "level": "error",
        "logger": "tuxgenie",
        "release": f"tuxgenie@{__version__}",
        "environment": "production",
        "exception": {"values": [{"type": (exc_type_name or "Error")[:80],
                                   "value": _sanitize_tb(summary)[:500]}]},
        "tags": {"tuxgenie_version": __version__,
                 "distro": _distro_tag(),
                 "python": sys.version.split()[0],
                 "feature": (feature or "unknown")[:60]},
        "extra": {"scrubbed_detail": _sanitize_tb(detail or summary)[:5000]},
    }
    if tags:
        ev["tags"].update({str(k)[:32]: str(v)[:80] for k, v in tags.items()})
    return ev

def _sentry_fire(endpoint, event):
    """POST the event in a daemon thread. Never blocks, never raises."""
    url, public_key = endpoint
    def _post():
        try:
            data = json.dumps(event).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "User-Agent": f"TuxGenie/{__version__}",
                "X-Sentry-Auth": (f"Sentry sentry_version=7, "
                                  f"sentry_client=tuxgenie/{__version__}, "
                                  f"sentry_key={public_key}"),
            }
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            urllib.request.urlopen(req, timeout=8).read()
        except Exception:
            pass   # telemetry must NEVER surface an error to the user
    try:
        threading.Thread(target=_post, daemon=True).start()
    except Exception:
        pass

def _insights_enabled() -> bool:
    """Insights default ON. Explicit False is the only opt-out."""
    return load_cfg().get("error_reporting", None) is not False


def _insights_maybe_announce_default() -> None:
    """One-time first-run notice: Insights is ON; turn off in Settings → [10].

    Does not ask y/n — informs once, then persists error_reporting=True.
    Users who already chose OFF are left alone.
    """
    try:
        cfg = load_cfg()
        if cfg.get("error_reporting") is False:
            return
        if cfg.get("insights_notice_shown"):
            # Persist default ON if still unset (upgrade path).
            if cfg.get("error_reporting") is None:
                save_cfg({"error_reporting": True})
            return
        if sys.stdin.isatty():
            print(f"\n  {CYAN}{BOLD}Insights is ON by default{R}  "
                  f"{DIM}(helps the next TuxGenie release){R}")
            print(f"  {DIM}Anonymous scrubbed reports: version · distro · Python ·")
            print(f"  provider · fix-class · error text. NEVER prompts, commands,")
            print(f"  files, keys, emails, hostname, or IP.{R}")
            print(f"  {DIM}Turn off anytime: Settings → [10]  ·  Details: PRIVACY.md{R}")
        save_cfg({"error_reporting": True, "insights_notice_shown": True})
    except Exception:
        pass


def _error_reporting_consent():
    """Legacy helper: preview sample payload; used if something still asks.
    Default policy is ON — this only runs when code explicitly wants a choice."""
    print(f"\n  {CYAN}{BOLD}TuxGenie Insights{R}")
    print(f"  {DIM}Anonymous, secret-scrubbed reports (default ON). Turn off in")
    print(f"  Settings → [10] anytime. Included: version · distro · Python ·")
    print(f"  provider · fix-class · scrubbed error text. NEVER: prompts, raw")
    print(f"  commands, files, API keys, emails, hostname, or IP.{R}")
    while True:
        try:
            ans = input(f"\n  Keep Insights ON? "
                        f"[{C('y',GREEN,BOLD)}=keep on / {C('n',DIM)}=turn off / "
                        f"{C('s',CYAN,BOLD)}=see sample]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = "y"
        if ans in ("s", "see", "show"):
            sample = _build_insight_report(
                "playbook", "Example: NVIDIA playbook leftover",
                fields={"crisis": "nvidia", "strategies": "470_dkms→nouveau",
                        "fix_class": "dkms_fail"},
                detail="ExampleError: DKMS build failed (scrubbed sample)")
            print(f"\n  {DIM}Exactly this JSON would be queued / filed — nothing else:{R}")
            print(textwrap.indent(json.dumps(sample, indent=2), "    "))
            continue
        enabled = ans not in ("n", "no")
        save_cfg({"error_reporting": enabled, "insights_notice_shown": True})
        if enabled:
            ok("Insights stay ON. Turn off anytime in Settings → [10].")
        else:
            info("Insights OFF. You can turn them on anytime in Settings → [10].")
        return enabled

def _send_error_report(exc_type_name, summary, detail, feature="", tags=None, interactive=True):
    """Report a scrubbed error when Insights is enabled (default ON).
    Dual channel: Sentry (crash aggregate) + Insights GitHub Issue / local queue.
    Explicit Settings opt-out (error_reporting=False) blocks all sends."""
    del interactive  # default-ON: no consent prompt on the send path
    if not _insights_enabled():
        return False
    # Persist default so upgrades don't keep an unset key forever.
    if load_cfg().get("error_reporting") is None:
        try:
            save_cfg({"error_reporting": True})
        except Exception:
            pass
    sent = False
    ep = _sentry_endpoint()
    if ep is not None:
        _sentry_fire(ep, _build_error_event(exc_type_name, summary, detail, feature, tags))
        sent = True
    # Also file as an Insight so the pre-release digest sees crashes.
    try:
        tags = tags or {}
        if _send_insight_report(
            "crash",
            f"{exc_type_name}: {(summary or '')[:80]}",
            fields={
                "feature": feature or "unknown",
                "provider": tags.get("provider", ""),
                "fix_class": "crash_or_exception",
            },
            detail=detail or summary or "",
            interactive=False,
        ):
            sent = True
    except Exception:
        pass
    return sent

def _report_error_from_exc(exc, feature="", tags=None, interactive=True):
    """Convenience wrapper: scrub an exception's traceback and report it."""
    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    summary = f"{type(exc).__name__}: {str(exc)[:150]}"
    return _send_error_report(type(exc).__name__, summary, detail,
                              feature=feature, tags=tags, interactive=interactive)


# ── TuxGenie Insights (default ON → private GitHub Issues + local queue) ─────
# Complements Sentry crash ingest: structured playbook/upgrade failures land as
# labeled Issues so the developer can digest them before each release.
# Default ON with a one-time notice; Settings → [10] opts out.
# Token is WRITE-ONLY (issues:write on the inbox repo). Override with
# TUXGENIE_INSIGHTS_TOKEN / TUXGENIE_INSIGHTS_REPO, or
# /usr/share/tuxgenie/insights_token (injected at package build when set).
_INSIGHTS_REPO_DEFAULT = "ramchandragada/tuxgenie"
_INSIGHTS_TOKEN_DEFAULT = ""  # never commit a real PAT; use env / packaged file
_INSIGHTS_LABEL = "insight"


def _insights_repo() -> str:
    return (
        os.environ.get("TUXGENIE_INSIGHTS_REPO", "").strip()
        or (load_cfg().get("insights_repo") or "").strip()
        or _INSIGHTS_REPO_DEFAULT
    )


def _insights_token() -> str:
    tok = (os.environ.get("TUXGENIE_INSIGHTS_TOKEN", "").strip()
           or (load_cfg().get("insights_token") or "").strip()
           or _INSIGHTS_TOKEN_DEFAULT)
    if tok:
        return tok
    for path in (
        "/usr/share/tuxgenie/insights_token",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "insights_token"),
    ):
        try:
            if os.path.isfile(path):
                with open(path) as f:
                    t = f.read().strip()
                if t and not t.startswith("#"):
                    return t.splitlines()[0].strip()
        except Exception:
            continue
    return ""


def _insights_ensure_dir() -> str:
    try:
        os.makedirs(INSIGHTS_DIR, mode=0o700, exist_ok=True)
        os.chmod(INSIGHTS_DIR, 0o700)
    except Exception:
        pass
    return INSIGHTS_DIR


def _build_insight_report(kind: str, title: str, fields: dict = None,
                          detail: str = "") -> dict:
    """Structured, scrubbed insight payload (local queue + GitHub Issue body)."""
    fields = dict(fields or {})
    scrubbed = {str(k)[:40]: _sanitize_tb(str(v))[:500] for k, v in fields.items()}
    return {
        "id": os.urandom(8).hex(),
        "ts": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
        "version": __version__,
        "distro": _distro_tag(),
        "python": sys.version.split()[0],
        "kind": (kind or "general")[:40],
        "title": _sanitize_tb(title or kind)[:120],
        "fields": scrubbed,
        "detail": _sanitize_tb(detail or "")[:4000],
        "suggested_fix_class": (fields.get("fix_class") or fields.get("status")
                                or kind or "investigate")[:60],
    }


def _insight_issue_title(report: dict) -> str:
    kind = report.get("kind") or "general"
    title = report.get("title") or kind
    return f"[insight:{kind}] {title}"[:200]


def _insight_issue_body(report: dict) -> str:
    lines = [
        "<!-- tuxgenie-insight -->",
        f"**Version:** `{report.get('version')}`  ",
        f"**Distro:** {report.get('distro')}  ",
        f"**Python:** {report.get('python')}  ",
        f"**Kind:** `{report.get('kind')}`  ",
        f"**Suggested fix class:** `{report.get('suggested_fix_class')}`  ",
        f"**Report id:** `{report.get('id')}`  ",
        f"**UTC:** {report.get('ts')}",
        "",
        "### Fields (scrubbed)",
    ]
    for k, v in (report.get("fields") or {}).items():
        lines.append(f"- **{k}:** `{v}`")
    if report.get("detail"):
        lines.extend(["", "### Detail (scrubbed)", "```", report["detail"][:3500], "```"])
    lines.extend([
        "",
        "### For the next release",
        "Review whether this needs a playbook fix, outcome-gate change, new "
        "strategy, or a fundamentals fixture. Do not paste secrets back into code.",
    ])
    return "\n".join(lines)


def _insights_queue_save(report: dict) -> str:
    """Persist locally (always when opted in). Returns path or ''."""
    try:
        _insights_ensure_dir()
        path = os.path.join(
            INSIGHTS_DIR,
            f"{report.get('ts', 'x').replace(':', '')}_{report.get('id')}.json")
        with open(path, "w") as f:
            json.dump(report, f, indent=2)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return path
    except Exception:
        return ""


def _insights_github_fire(report: dict) -> bool:
    """Create a private-repo Issue. Returns True if the API accepted it."""
    token = _insights_token()
    repo = _insights_repo()
    if not token or "/" not in repo:
        return False
    owner, name = repo.split("/", 1)
    url = f"https://api.github.com/repos/{owner}/{name}/issues"
    payload = {
        "title": _insight_issue_title(report),
        "body": _insight_issue_body(report),
        "labels": [_INSIGHTS_LABEL],
    }
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method="POST",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": f"TuxGenie/{__version__}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            return 200 <= getattr(resp, "status", 201) < 300
    except Exception:
        # Label may be missing — retry without labels once.
        try:
            payload.pop("labels", None)
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url, data=data, method="POST",
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": f"TuxGenie/{__version__}",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                return 200 <= getattr(resp, "status", 201) < 300
        except Exception:
            return False


def _send_insight_report(kind: str, title: str, fields: dict = None,
                         detail: str = "", interactive: bool = True) -> bool:
    """Insights report → local queue + GitHub Issue (if token set). Default ON."""
    del interactive  # default-ON: no consent prompt on the send path
    if not _insights_enabled():
        return False
    if load_cfg().get("error_reporting") is None:
        try:
            save_cfg({"error_reporting": True})
        except Exception:
            pass
    report = _build_insight_report(kind, title, fields, detail)
    path = _insights_queue_save(report)
    if not path:
        return False
    if not _insights_token():
        return True  # queued locally; developer channel not on this build
    return bool(_insights_github_fire(report))


def _offer_insight_after_failure(kind: str, title: str, fields: dict = None,
                                 detail: str = "") -> None:
    """Queue/send when Insights enabled (default ON). Never raises."""
    if not sys.stdin.isatty():
        return
    try:
        if not _insights_enabled():
            return
        ok_send = _send_insight_report(
            kind, title, fields=fields, detail=detail, interactive=False)
        if ok_send and _insights_token():
            ok("Insight report sent (scrubbed) — feeds the next release. "
               "Settings → [10] to turn Insights off.")
        elif ok_send:
            info("Insight saved locally (developer channel not configured on this build).")
    except Exception:
        pass


def _insights_local_reports(limit: int = 50) -> list:
    out = []
    try:
        if not os.path.isdir(INSIGHTS_DIR):
            return []
        files = sorted(
            (os.path.join(INSIGHTS_DIR, n) for n in os.listdir(INSIGHTS_DIR)
             if n.endswith(".json")),
            reverse=True,
        )
        for path in files[:limit]:
            try:
                with open(path) as f:
                    out.append(json.load(f))
            except Exception:
                continue
    except Exception:
        pass
    return out


def _insights_fetch_github_open(limit: int = 40) -> list:
    """List open Issues with title prefix [insight: via gh or API token."""
    repo = _insights_repo()
    items = []
    # Prefer gh CLI when the developer is logged in.
    try:
        import subprocess as _sp
        if shutil.which("gh"):
            raw = _sp.check_output(
                ["gh", "issue", "list", "--repo", repo, "--state", "open",
                 "--limit", str(limit), "--json",
                 "number,title,createdAt,labels,url,body"],
                stderr=_sp.DEVNULL, text=True, timeout=30,
            )
            for row in json.loads(raw or "[]"):
                title = row.get("title") or ""
                labels = [l.get("name") for l in (row.get("labels") or [])]
                if _INSIGHTS_LABEL in labels or title.startswith("[insight"):
                    items.append(row)
            if items:
                return items
    except Exception:
        pass
    token = _insights_token()
    if not token or "/" not in repo:
        return items
    owner, name = repo.split("/", 1)
    q = urllib.parse.quote(f'repo:{owner}/{name} is:issue is:open label:{_INSIGHTS_LABEL}')
    url = f"https://api.github.com/search/issues?q={q}&per_page={limit}"
    try:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "User-Agent": f"TuxGenie/{__version__}",
            },
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        for row in data.get("items") or []:
            items.append({
                "number": row.get("number"),
                "title": row.get("title"),
                "createdAt": row.get("created_at"),
                "url": row.get("html_url"),
                "body": (row.get("body") or "")[:1500],
                "labels": [{"name": x.get("name")} for x in (row.get("labels") or [])],
            })
    except Exception:
        pass
    return items


def feat_insights_digest(backend=None, bctx=None, slog=None):
    """Developer pre-release brief: open Insights + local queue → ranked actions."""
    hdr("TuxGenie Insights — pre-release digest")
    print(f"  {DIM}Repo:{R} {_insights_repo()}  {DIM}· label:{R} {_INSIGHTS_LABEL}")
    print(f"  {DIM}Token configured:{R} "
          f"{'yes' if _insights_token() else 'no (local queue + gh login still work)'}")
    remote = _insights_fetch_github_open()
    local = _insights_local_reports(30)
    if not remote and not local:
        info("No open Insights yet. Opt-in reports from users will appear here.")
        print(f"  {DIM}Create a fine-grained PAT (issues:write) for {_insights_repo()},")
        print(f"  add label `{_INSIGHTS_LABEL}`, set TUXGENIE_INSIGHTS_TOKEN, "
              f"and ship it via the release secret.{R}")
        return

    # Rank by kind frequency.
    counts = {}
    samples = {}
    for src, rows in (("github", remote), ("local", local)):
        for row in rows:
            if src == "github":
                title = row.get("title") or ""
                m = re.match(r"\[insight:([^\]]+)\]\s*(.*)$", title)
                kind = (m.group(1) if m else "general").strip() or "general"
                summary = (m.group(2) if m else title)[:80]
                fix = ""
                body = row.get("body") or ""
                fm = re.search(r"Suggested fix class:\s*`([^`]+)`", body)
                if fm:
                    fix = fm.group(1)
                key = kind
                counts[key] = counts.get(key, 0) + 1
                samples.setdefault(key, {
                    "title": summary, "fix": fix, "url": row.get("url"),
                    "n": row.get("number"),
                })
            else:
                kind = (row.get("kind") or "general").strip()
                counts[kind] = counts.get(kind, 0) + 1
                samples.setdefault(kind, {
                    "title": row.get("title"),
                    "fix": row.get("suggested_fix_class"),
                    "url": "",
                    "n": "",
                })

    print(f"\n  {BOLD}Ranked for the next release:{R}\n")
    for i, (kind, n) in enumerate(sorted(counts.items(), key=lambda x: -x[1]), 1):
        s = samples.get(kind) or {}
        fix = s.get("fix") or kind
        print(f"  {C(f'{i}.', CYAN)} {BOLD}{kind}{R}  {DIM}×{n}{R}")
        print(f"      {DIM}example:{R} {s.get('title') or '—'}")
        print(f"      {YELLOW}→ evolve / fix:{R} {fix}")
        if s.get("url"):
            print(f"      {DIM}{s['url']}{R}")
    print(f"\n  {DIM}Open Issues: {len(remote)}  ·  Local queue: {len(local)}{R}")
    print(f"  {DIM}Ship a playbook/test change for the top items, then close those Issues.{R}")


_RATING_ASKED = False


def _ask_rating():
    """Ask a quick 1-5 rating after a successful fix; offer to report if low.

    At most once per process. Non-digit input is treated as skip so the user's
    next real request is not swallowed (BUG-09).
    """
    global _RATING_ASKED
    if _RATING_ASKED:
        return
    print(f"\n  {CYAN}Quick question — how helpful was TuxGenie today?{R}")
    print(f"  {C('5',YELLOW,BOLD)} = Amazing  {C('3',YELLOW)} = OK  {C('1',DIM)} = Didn't help")
    try:
        r = input(f"  Rate 1–5 (or Enter to skip): ").strip()
    except (EOFError, KeyboardInterrupt):
        _RATING_ASKED = True
        return
    _RATING_ASKED = True
    if not r:
        return
    if r not in ("1", "2", "3", "4", "5"):
        # The line was a real request, not a rating. Run it on the next prompt
        # instead of making the user type it again.
        _queue_user_line(r)
        print(f"  {DIM}Skipped rating — running that as your next request.{R}")
        return
    if r in ("4", "5"):
        print(f"  {GREEN}{BOLD}Thank you! That means a lot. ⭐{R}")
        print(f"  {DIM}Share TuxGenie → {BLUE}{BOLD}www.tuxgenie.com{R}{DIM} · https://github.com/{_GITHUB_REPO}{R}")
    else:
        print(f"  {YELLOW}Sorry it wasn't more helpful — let's make it better.{R}")
        try:
            fb = input(f"  What went wrong? (optional, Enter to skip):\n  > ").strip()
        except (EOFError, KeyboardInterrupt):
            fb = ""
        if fb:
            try:
                ans = input(f"  Open GitHub to report this? [{C('y',GREEN,BOLD)}/{C('n',DIM)}]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = "n"
            if ans in ("y", "yes"):
                _open_github_issue(
                    f"[Feedback] Fix didn't work: {fb[:60]}",
                    f"## Feedback — Fix Didn't Help\n\n**Rating:** {r}/5\n\n**What went wrong:**\n{fb}\n\n**Version:** {__version__}\n",
                    labels="feedback"
                )
                ok("Opening GitHub — review and click Submit Issue.")

def report_crash(exc_type, exc_val, exc_tb, feature="unknown"):
    """Offer to report an unexpected crash as a GitHub issue."""
    tb_text = _sanitize_tb("".join(traceback.format_exception(exc_type, exc_val, exc_tb)))
    err_summary = f"{exc_type.__name__}: {str(exc_val)[:120]}"

    print(f"\n{BG_RED}{BOLD}  ⚠  TuxGenie hit an unexpected error  {R}")
    print(f"\n  {RED}{err_summary}{R}")

    # If the user has opted into anonymous reporting (or opts in now), send the
    # scrubbed crash automatically — no GitHub account or manual steps needed.
    if _send_error_report(exc_type.__name__, err_summary, tb_text,
                          feature=feature, tags={"crash": "true"}):
        ok("Anonymous error report sent — thank you, this helps us fix it.")
        info(f"Want to add what you were doing? {DIM}https://github.com/{_GITHUB_REPO}/issues{R}")
        return

    print(f"\n  {YELLOW}Report this so we can fix it?{R}")
    print(f"  {DIM}Only this info will be sent — nothing personal:{R}")
    print(f"  {DIM}  · Error: {err_summary}{R}")
    print(f"  {DIM}  · Feature: {feature}{R}")
    print(f"  {DIM}  · Version: {__version__}{R}")
    print(f"  {DIM}  · OS: (your distro + kernel, from system info){R}")
    try:
        ans = input(f"\n  Open GitHub to report? [{C('y',GREEN,BOLD)} = yes / {C('n',DIM)} = no]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = "n"
    if ans in ("y","yes"):
        body = (f"## Bug Report (auto-generated)\n\n"
                f"**Version:** {__version__}\n**Feature:** {feature}\n\n"
                f"## Error\n```\n{tb_text[:3000]}\n```\n\n"
                f"## Steps to reproduce\n(What were you doing when this happened?)\n")
        _open_github_issue(f"[Bug] {err_summary[:80]}", body, labels="bug")
        ok("Opening GitHub — review and click Submit Issue. Thank you!")
    else:
        info(f"Report manually: https://github.com/{_GITHUB_REPO}/issues")

def feat_feedback(backend=None, bctx=None, slog=None):
    """Let user submit a feature request directly from the app."""
    hdr("Submit Feature Request — Shape the future of TuxGenie")
    print(f"\n  {DIM}Your ideas help make TuxGenie better for everyone worldwide.{R}")
    print(f"  {DIM}This opens GitHub in your browser with your idea pre-filled.{R}")
    print(f"  {DIM}(You'll need a free GitHub account to submit — it takes 30 seconds){R}\n")
    try:
        idea = input(f"  {BOLD}What feature would you like?{R}\n"
                     f"  {C('(e.g. VPN setup, gaming guide, auto backup)',DIM)}\n  > ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not idea:
        return
    try:
        detail = input(f"\n  {DIM}Any more detail? (optional, Enter to skip):{R}\n  > ").strip()
    except (EOFError, KeyboardInterrupt):
        detail = ""
    body = (f"## Feature Request\n\n**What would you like TuxGenie to do?**\n{idea}\n\n"
            + (f"**More detail:**\n{detail}\n\n" if detail else "")
            + f"**TuxGenie Version:** {__version__}\n\n---\n*Submitted from within TuxGenie*\n")
    print(f"\n  {CYAN}Opening GitHub in your browser…{R}")
    _open_github_issue(f"[Feature Request] {idea[:70]}", body, labels="enhancement")
    ok("Review your request and click 'Submit new issue' — thank you! 🐧")

def feat_share_fix(backend=None, bctx=None, slog=None):
    """Let the user contribute their most recent verified fix back to the
    community knowledge base. The maintainer reviews each submission and
    appends accepted ones to community_fixes.json, which ships in every .deb."""
    hdr("Share a Fix — make TuxGenie smarter for everyone")
    data = _mem_load()
    solved = data.get("solved", [])
    if not solved:
        info("No saved fixes on this machine yet. Solve a problem first, then come back.")
        return
    # Show the most recent 5; user picks one (default = latest).
    recent = solved[-5:][::-1]
    print(f"\n  {DIM}Your most recent saved fixes:{R}\n")
    for i, e in enumerate(recent, 1):
        prob = e.get("problem", "")[:70]
        ts   = e.get("ts", "")
        print(f"  {C(str(i), CYAN, BOLD)}. [{ts}] {prob}")
    try:
        pick = _safe_input(f"\n  Which one to share? [1-{len(recent)}, Enter for 1] ").strip() or "1"
    except (EOFError, KeyboardInterrupt):
        return
    try:
        idx = int(pick) - 1
        chosen = recent[idx]
    except (ValueError, IndexError):
        warn("Invalid choice."); return

    print(f"\n  {BOLD}This is what will be shared (review before submitting):{R}\n")
    print(f"  {DIM}Problem:{R}     {chosen.get('problem','')}")
    if chosen.get("failing_cmd"):
        print(f"  {DIM}Failing cmd:{R} {chosen['failing_cmd']}")
    if chosen.get("error"):
        print(f"  {DIM}Error:{R}       {chosen['error'][:200]}")
    print(f"  {DIM}Fix steps:{R}")
    for c in chosen.get("steps", []):
        print(f"    $ {c}")
    print(f"\n  {YELLOW}Nothing is sent until YOU click 'Submit' on the GitHub page.{R}")
    print(f"  {DIM}A maintainer reviews each submission before it ships in the next release.{R}")
    try:
        ans = _safe_input(f"\n  Open GitHub to submit this fix? [{C('y',GREEN,BOLD)}/{C('n',DIM)}] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if ans not in ("y", "yes"):
        info("Cancelled — nothing was shared.")
        return

    body_lines = [
        "## Community Fix Submission",
        "",
        "*Submitted from inside TuxGenie via `share-fix`. A maintainer will review "
        "this and (if accepted) bundle it into `community_fixes.json` in the next release.*",
        "",
        f"**Problem:** {chosen.get('problem','')}",
    ]
    if chosen.get("failing_cmd"):
        body_lines += ["", f"**Failing command:** `{chosen['failing_cmd']}`"]
    if chosen.get("error"):
        body_lines += ["", "**Error excerpt:**", "```", chosen["error"][:600], "```"]
    body_lines += ["", "**Working fix:**", "```bash"]
    body_lines += chosen.get("steps", [])
    body_lines += ["```", "", f"**TuxGenie version:** {__version__}",
                   "",
                   "### Proposed JSON entry",
                   "```json",
                   json.dumps({
                       "problem": chosen.get("problem", ""),
                       "failing_cmd": chosen.get("failing_cmd", ""),
                       "error": chosen.get("error", ""),
                       "steps": chosen.get("steps", []),
                   }, indent=2),
                   "```"]
    _open_github_issue(
        f"[Community Fix] {chosen.get('problem','')[:60]}",
        "\n".join(body_lines),
        labels="community-fix",
    )
    ok("Opening GitHub — review and click 'Submit new issue'. Thank you for teaching the Genie! 🧞")

# GUI launcher commands — these open windows and must not flood the terminal
_GUI_LAUNCHERS = (
    "xdg-open", "gnome-open", "gio open",
    "firefox", "google-chrome", "chromium", "chromium-browser",
    "nautilus", "thunar", "nemo", "dolphin", "pcmanfm",
    "gedit", "kate", "mousepad", "geany", "code",
    "gnome-terminal", "xterm", "konsole",
)

def is_gui_cmd(cmd):
    s = (cmd or "").strip()
    return any(s == g or s.startswith(g + " ") for g in _GUI_LAUNCHERS)

def get_sudo_password():
    """Prompt for sudo password, echoing * for each character typed."""
    print(f"\n  {C('🔑 Enter sudo (admin) password:', YELLOW, BOLD)}", end=" ", flush=True)
    password = []
    if _HAS_TERMIOS:
        try:
            fd = sys.stdin.fileno()
            old_attrs = termios.tcgetattr(fd)
            try:
                _tty.setraw(fd)
                while True:
                    ch = sys.stdin.read(1)
                    if ch in ('\r', '\n'):
                        break
                    elif ch in ('\x7f', '\x08'):   # backspace
                        if password:
                            password.pop()
                            print('\b \b', end='', flush=True)
                    elif ch == '\x03':             # Ctrl-C
                        raise KeyboardInterrupt
                    else:
                        password.append(ch)
                        print('*', end='', flush=True)
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
        except KeyboardInterrupt:
            print()
            raise
        except Exception:
            import getpass
            password = list(getpass.getpass(""))
    else:
        import getpass
        password = list(getpass.getpass(""))
    print()
    return ''.join(password)

# Session-level sudo password cache — ask once, reuse for all steps
_SESSION_SUDO_PW = None

def get_or_cache_sudo_password():
    """Return a verified sudo password, prompting only once per session.

    Never caches a password that failed `sudo -v` — wrong passwords must be
    rejected before any privileged step runs.
    """
    global _SESSION_SUDO_PW
    if _SESSION_SUDO_PW is not None:
        # Refresh the sudo timestamp silently so it doesn't expire mid-session
        rc, _, _ = run_cmd_live("sudo -S -v", sudo_password=_SESSION_SUDO_PW, timeout=10)
        if rc == 0:
            return _SESSION_SUDO_PW
        # Cached password no longer works — clear and re-prompt.
        _SESSION_SUDO_PW = None
    for _attempt in range(3):
        try:
            pw = get_sudo_password()
        except KeyboardInterrupt:
            raise
        rc, _, err_txt = run_cmd_live("sudo -S -v", sudo_password=pw, timeout=10)
        if rc == 0:
            _SESSION_SUDO_PW = pw
            return _SESSION_SUDO_PW
        if _attempt < 2:
            print(f"\n  {C('✗ Wrong password — please try again.', RED, BOLD)}")
            if err_txt.strip():
                print(f"  {DIM}{_scrub_error_text(err_txt.strip())[:120]}{R}")
        else:
            warn("Password incorrect 3 times. Cannot proceed with this step.")
            raise KeyboardInterrupt
    raise KeyboardInterrupt

def _restore_terminal():
    """Restore sane tty settings after a subprocess may have altered them."""
    try:
        subprocess.run(['stty', 'sane'], capture_output=True)
    except Exception:
        pass


_SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_APT_PCT_RE = re.compile(r'Progress:\s*\[\s*(\d+)%\s*\]')


class _LiveProgress:
    """One-line live status: spinner + elapsed time + parsed apt % + last action.
    Sits below streaming output and refreshes ~3x/sec so the user never wonders
    if a long install has hung. Output lines slide in above it.
    Falls back to a no-op when stdout is not a tty (CI, redirected logs)."""

    def __init__(self):
        self.start = time.time()
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.last_action = ""
        self.apt_pct = None
        self._frames = 0
        self.visible = False
        self.is_tty = bool(getattr(sys.stdout, "isatty", lambda: False)())

    def _format(self):
        elapsed = int(time.time() - self.start)
        t = f"{elapsed}s" if elapsed < 60 else f"{elapsed//60}m{elapsed%60:02d}s"
        spin = _SPINNER_FRAMES[self._frames % len(_SPINNER_FRAMES)]
        self._frames += 1
        parts = [f"{spin} {t}"]
        if self.apt_pct is not None:
            parts.append(f"{self.apt_pct}%")
        if self.last_action:
            parts.append(self.last_action[:60])
        return f"  {DIM}{' · '.join(parts)}{R}"

    def _draw(self):
        if not self.is_tty:
            return
        sys.stdout.write("\r\x1b[K" + self._format())
        sys.stdout.flush()
        self.visible = True

    def _erase(self):
        if not self.is_tty:
            return
        if self.visible:
            sys.stdout.write("\r\x1b[K")
            sys.stdout.flush()
            self.visible = False

    def loop(self):
        """Run in a daemon thread until .done is set."""
        while not self.done.wait(0.3):
            with self.lock:
                self._draw()
        with self.lock:
            self._erase()

    def print_line(self, text):
        """Print a normal output line, sliding it in above the live status."""
        with self.lock:
            self._erase()
            print(text, flush=True)

    def feed(self, raw_line):
        """Update progress hints from a raw output line."""
        # apt's machine-readable progress (APT::Status-Fd=1):
        #   "dlstatus:1:45.0000:Retrieving file 1 of 1"
        #   "pmstatus:opera-stable:60.0000:Unpacking opera-stable"
        # Gives a real live % during a piped download/install (no TTY progress bar).
        m2 = re.match(r'(?:dl|pm)status:[^:]*:([\d.]+):(.*)', raw_line)
        if m2:
            try:
                self.apt_pct = int(float(m2.group(1)))
            except ValueError:
                pass
            desc = m2.group(2).strip()
            if desc:
                self.last_action = desc[:70]
            return
        m = _APT_PCT_RE.search(raw_line)
        if m:
            try:
                self.apt_pct = int(m.group(1))
            except ValueError:
                pass
            return
        l = raw_line.strip()
        if l and len(l) > 3:
            self.last_action = l[:70]


# Progress-line collapsing: apt/snap emit hundreds of carriage-return frames
# ("Download snap … 12% 680kB/s 1m07s", "Ensure prerequisites … /"). We show one
# clean line per task instead of flooding the screen.
_PROGRESS_TAIL_RE = re.compile(r'(?:\s+\d+%.*|[\s\-\\|/]+)$')


def _is_progress_line(s: str) -> bool:
    return bool(re.search(r'[-\\|/]\s*$', s)) or bool(re.search(r'\b\d+%', s)) or 'B/s' in s


def _progress_stem(s: str) -> str:
    """The stable part of a progress line, with the changing %/speed/ETA/spinner
    stripped — used to detect and collapse repeated frames of the same task."""
    x = re.sub(r'\s+\d+%.*$', '', s)          # percentage and everything after it
    x = re.sub(r'[\s\-\\|/]+$', '', x)        # trailing spinner + whitespace
    return x.strip()


def _apt_noninteractive(cmd):
    """Harden apt/dpkg commands for piped, non-interactive execution:
    1. Inject DEBIAN_FRONTEND=noninteractive THROUGH sudo (sudo strips the parent
       env, so setting it in proc_env alone isn't enough) — stops a package with
       an interactive debconf prompt from hanging forever waiting on a TTY.
    2. Add `-o APT::Status-Fd=1` to apt/apt-get so it emits machine-readable
       progress (dlstatus/pmstatus) even when piped — otherwise a big single-file
       download shows NOTHING and looks frozen. The reader turns those into a live
       percentage on the status line."""
    # apt / apt-get: env + machine-readable progress.
    cmd = re.sub(
        r'\bsudo\s+((?:-S\s+)?)(apt-get|apt)\b',
        r'sudo \1env DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none '
        r'\2 -o APT::Status-Fd=1',
        cmd)
    # dpkg / aptitude: env only (Status-Fd is apt-specific).
    cmd = re.sub(
        r'\bsudo\s+((?:-S\s+)?)(aptitude|dpkg)\b',
        r'sudo \1env DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none \2',
        cmd)
    return cmd


# Package ops that routinely run longer than run_cmd_live's 120s default.
# Killing them mid-flight orphans apt/dpkg and holds the lock — [12] then
# reports "N updates still pending" (or "fully updated") from a lock error.
_HEAVY_PKG_RE = re.compile(
    r'(?:^|&&|;|\n)\s*(?:sudo\s+)?'
    r'(?:apt(?:-get)?|dnf|yum|pacman|zypper|snap|flatpak|apk)'
    r'(?:\s+-{1,2}[A-Za-z0-9-]+)*'
    r'\s+(?:upgrade|full-upgrade|dist-upgrade|install|reinstall|remove|autoremove|'
    r'purge|update|refresh|-S\b|-Syu\b|system-upgrade|do-release-upgrade)',
    re.IGNORECASE | re.MULTILINE)
_RELEASE_UPGRADE_RE = re.compile(
    r'(?:^|&&|;|\n)\s*(?:sudo\s+)?do-release-upgrade\b', re.IGNORECASE | re.MULTILINE)

# Live apt/dpkg (not the always-on packagekitd daemon — that would look "busy"
# on every Ubuntu/Zorin box even when idle).
# Hard holders: real package installs/upgrades. Soft holders (PackageKit etc.)
# refresh in the background on Zorin/Ubuntu desktops and must NOT block [12]
# for minutes — we only wait briefly, then try apt anyway.
_APT_BUSY_COMMS = frozenset({
    "apt", "apt-get", "aptitude", "dpkg", "unattended-upgr",
})
_APT_SOFT_BUSY_COMMS = frozenset({
    "packagekitd", "packagekit", "aptd",
})
# Idle Ubuntu/Zorin waiter shares the truncated comm `unattended-upgr` with the
# real upgrader — never treat the shutdown waiter as a hard busy holder.
_APT_IDLE_UU_MARKERS = ("unattended-upgrade-shutdown", "--wait-for-signal")
_APT_LOCK_PATHS = (
    "/var/lib/dpkg/lock-frontend",
    "/var/lib/dpkg/lock",
    "/var/lib/apt/lists/lock",
    "/var/cache/apt/archives/lock",
)
_DNF_BUSY_COMMS = frozenset({"dnf", "dnf-3", "yum"})
_PACMAN_BUSY_COMMS = frozenset({"pacman", "pamac"})
_ZYPPER_BUSY_COMMS = frozenset({"zypper"})
_APK_BUSY_COMMS = frozenset({"apk"})


def _is_heavy_pkg_cmd(cmd: str) -> bool:
    c = cmd or ""
    return bool(_HEAVY_PKG_RE.search(c) or _RELEASE_UPGRADE_RE.search(c))


def _live_cmd_timeout(cmd, timeout):
    """Give apt/dnf/pacman upgrade+install the hour they often need.

    Callers may pass a *longer* timeout (dist-upgrade at 7200). A shorter
    timeout on a heavy command is treated as a mistake — the 120s default is
    what made [12] Check for Updates kill apt mid-download.
    """
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        timeout = 120
    if _is_heavy_pkg_cmd(cmd) and timeout < 3600:
        return 3600
    return timeout


def _kill_cmd_tree(proc):
    """Stop a live command and every child it spawned.

    run_cmd_live uses shell=True, so proc.kill() only kills the shell and
    leaves apt-get holding the dpkg lock. Commands start with
    start_new_session=True so the shell is the process-group leader and
    killpg cleans the tree.
    """
    if proc is None or proc.poll() is not None:
        return
    pid = getattr(proc, "pid", None)
    if not pid:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                if sig == signal.SIGKILL:
                    proc.kill()
                else:
                    proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=5 if sig == signal.SIGTERM else 3)
            return
        except subprocess.TimeoutExpired:
            continue
        except Exception:
            return


def _proc_comm_by_pid():
    """Map pid(str) → short /proc/*/comm name (15-char kernel limit)."""
    out = {}
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(os.path.join("/proc", entry, "comm"), "r",
                          encoding="utf-8", errors="replace") as fh:
                    out[entry] = fh.read().strip()
            except (OSError, IOError):
                continue
    except OSError:
        pass
    return out


def _proc_cmdline(pid) -> str:
    try:
        with open(os.path.join("/proc", str(pid), "cmdline"), "rb") as fh:
            return fh.read().replace(b"\x00", b" ").decode("utf-8", "replace")
    except (OSError, IOError):
        return ""


def _is_idle_unattended_upgr(pid, comm) -> bool:
    """True for the always-on `unattended-upgrade-shutdown --wait-for-signal`."""
    if comm != "unattended-upgr":
        return False
    cl = _proc_cmdline(pid)
    return any(m in cl for m in _APT_IDLE_UU_MARKERS)


def _proc_comm_names():
    """Short names from /proc/*/comm (15-char kernel limit)."""
    return set(_proc_comm_by_pid().values())


def _apt_lock_dev_inodes():
    """(major, minor, inode) for apt/dpkg lock files that currently exist.

    /proc/locks identifies a file by device AND inode. Matching the inode
    alone can blame an unrelated file that happens to share the number.
    """
    targets = set()
    for path in _APT_LOCK_PATHS:
        try:
            st = os.stat(path)
        except OSError:
            continue
        targets.add((os.major(st.st_dev), os.minor(st.st_dev), st.st_ino))
    return targets


def _parse_proc_locks(text, targets):
    """PIDs from a /proc/locks snapshot whose dev+inode is in `targets`."""
    pids = []
    for line in (text or "").splitlines():
        parts = line.split()
        # 1: FLOCK  ADVISORY  WRITE 1234 08:01:456 0 EOF
        # device major:minor is hexadecimal; the inode is decimal.
        if len(parts) < 6:
            continue
        if parts[1] not in ("FLOCK", "POSIX"):
            continue
        devino = parts[5].split(":")
        if len(devino) != 3:
            continue
        try:
            key = (int(devino[0], 16), int(devino[1], 16), int(devino[2]))
            pid = int(parts[4])
        except ValueError:
            continue
        if key in targets:
            pids.append(pid)
    return pids


def _apt_lock_holder_pids():
    """PIDs holding an apt/dpkg lock, from /proc/locks (works as non-root)."""
    targets = _apt_lock_dev_inodes()
    if not targets:
        return []
    try:
        with open("/proc/locks", "r", encoding="utf-8", errors="replace") as fh:
            pids = _parse_proc_locks(fh.read(), targets)
    except OSError:
        return []
    # Preserve order, drop duplicates / our own pid.
    me = os.getpid()
    seen, out = set(), []
    for pid in pids:
        if pid == me or pid in seen:
            continue
        seen.add(pid)
        out.append(pid)
    return out


def _apt_lockfile_held() -> bool:
    """True when dpkg/apt lock files are exclusively locked.

    Uses /proc/locks (readable without root). A flock() probe on a
    read-only open can raise OSError on some systems — that must NEVER
    look like 'busy', or every desktop user hits a false wait on [12].
    """
    return bool(_apt_lock_holder_pids())


def _apt_busy_holders(include_soft=True, prefer_text=""):
    """[(pid_or_0, comm), ...] for hard (and optionally soft) apt holders.

    Prefer apt's own "held by process N (name)" line when provided — that is
    the ground truth during a lock conflict (BUG-04).
    """
    holders = []
    seen = set()
    m = re.search(
        r"held by process\s+(\d+)\s+\(([^)]+)\)", prefer_text or "", re.I)
    if m:
        key = (int(m.group(1)), m.group(2).strip() or "apt")
        seen.add(key)
        holders.append(key)
    by_pid = _proc_comm_by_pid()
    hard = _APT_BUSY_COMMS
    soft = _APT_SOFT_BUSY_COMMS if include_soft else frozenset()
    want = hard | soft
    for pid_s, comm in by_pid.items():
        if comm not in want:
            continue
        pid = int(pid_s)
        if _is_idle_unattended_upgr(pid, comm):
            continue
        key = (pid, comm)
        if key in seen:
            continue
        seen.add(key)
        holders.append(key)
    for pid in _apt_lock_holder_pids():
        comm = by_pid.get(str(pid), "lock-holder")
        if _is_idle_unattended_upgr(pid, comm):
            continue
        key = (pid, comm)
        if key in seen:
            continue
        seen.add(key)
        holders.append(key)
    return holders


def _format_pkg_holders(holders):
    if not holders:
        return "another package tool"
    bits = []
    for pid, comm in holders[:4]:
        bits.append(f"{comm} (pid {pid})" if pid else comm)
    extra = len(holders) - 4
    if extra > 0:
        bits.append(f"+{extra} more")
    return ", ".join(bits)


def _pkg_mgr_busy(pkg="apt", soft=False) -> bool:
    """True if this distro's package manager looks like it's still running.

    soft=False (default): only hard holders (apt/dpkg/unattended-upgrade) or
    a real lock in /proc/locks. soft=True also counts PackageKit/aptd — useful
    for messaging, but [12] must not block for minutes on those.
    The idle `unattended-upgrade-shutdown --wait-for-signal` daemon is ignored.
    """
    if pkg == "apt":
        return bool(_apt_busy_holders(include_soft=soft))
    names = _proc_comm_names()
    table = {
        "dnf": _DNF_BUSY_COMMS,
        "yum": _DNF_BUSY_COMMS,
        "pacman": _PACMAN_BUSY_COMMS,
        "zypper": _ZYPPER_BUSY_COMMS,
        "apk": _APK_BUSY_COMMS,
    }
    return bool(names & table.get(pkg, frozenset()))


def _pkg_retry_backoff(pkg="apt", timeout=15, minimum=5) -> None:
    """Wait for a package lock, but never less than `minimum` seconds.

    `_wait_pkg_mgr` returns immediately when the holder isn't visible
    (PackageKit is soft-excluded, or the process isn't in the name list).
    Calling it alone then fires every retry at t=0 while the message says
    the next try is "in a few seconds".
    """
    start = time.monotonic()
    _wait_pkg_mgr(pkg, timeout=timeout, interval=2, soft=False)
    elapsed = time.monotonic() - start
    if elapsed < minimum:
        time.sleep(minimum - elapsed)


def _wait_pkg_mgr(pkg="apt", timeout=90, interval=2, soft=False) -> bool:
    """Wait until the package manager is no longer holding the system.

    Returns True if the lock is free (or never was held).
    """
    deadline = time.time() + max(0, int(timeout))
    while True:
        if not _pkg_mgr_busy(pkg, soft=soft):
            return True
        if time.time() >= deadline:
            return not _pkg_mgr_busy(pkg, soft=soft)
        time.sleep(interval)


def _apt_output_lock_busy(text: str) -> bool:
    """True when apt/dpkg output is a lock error, not a package list."""
    t = (text or "").lower()
    return (
        "could not get lock" in t
        or "unable to acquire the dpkg frontend lock" in t
        or "unable to lock the administration directory" in t
        or "is another process using it" in t
        or "could not lock /var/lib/dpkg" in t
    )


def _is_upgradable_line(line: str) -> bool:
    """True for a real `apt list --upgradable` package row, not an error."""
    s = (line or "").strip()
    if not s:
        return False
    low = s.lower()
    if low.startswith("listing"):
        return False
    if s.startswith(("E:", "W:", "N:")):
        return False
    if _apt_output_lock_busy(s):
        return False
    if "upgradable" in low:
        return True
    # name/suite version arch [upgradable from: old]
    if "/" in s and not s.startswith("/") and "[" in s:
        return True
    return False


def _parse_upgradable(out: str) -> list:
    return [ln.strip() for ln in (out or "").splitlines() if _is_upgradable_line(ln)]


def _apt_list_upgradable():
    """Return (package_lines, combined_output, lock_busy)."""
    _rc, out, err = run_cmd_live("apt list --upgradable", sudo_password=None, timeout=60)
    blob = (out or "") + "\n" + (err or "")
    remaining = _parse_upgradable(out)
    busy = _apt_output_lock_busy(blob) or (_rc not in (0, None) and _pkg_mgr_busy("apt"))
    return remaining, blob, busy


def run_cmd_live(cmd, sudo_password=None, timeout=120):
    """Run a command and stream its output line-by-line in real time.
    Returns (returncode, stdout_str, stderr_str)."""
    timeout = _live_cmd_timeout(cmd, timeout)
    actual_cmd = cmd
    if sudo_password is not None:
        # sudo -S reads the password from stdin (one line)
        actual_cmd = re.sub(r'^(\s*sudo\s+)', r'\1-S ', actual_cmd, count=1)
    # apt/dpkg honour debconf; a package with an interactive prompt (e.g. Opera's
    # postinst) HANGS forever here because we pipe I/O — there's no TTY to answer
    # it. DEBIAN_FRONTEND=noninteractive is set in proc_env below, but `sudo`
    # strips the environment, so it never reaches apt. Inject it THROUGH sudo.
    actual_cmd = _apt_noninteractive(actual_cmd)

    stdout_lines = []
    stderr_lines = []

    # Noise patterns to suppress from terminal output (still kept in buf for AI)
    _NOISE = (
        "WARNING: apt does not have a stable CLI interface",
        "VMware: No 3D",
        "vaInitialize failed",
        "TensorFlow Lite XNNPACK",
        "ContextResult::kTransientFailure",
        "Created TensorFlow",
        "Fontconfig error",
        "GpuControl.CreateCommandBuffer",
        "shared_memory_switch",
        "DEPRECATED_ENDPOINT",
        "gpu/vaapi",
        "gpu/ipc",
        "ERROR:media/",
        "ERROR:gpu/",
        "ERROR:google_apis/",
        "ERROR:base/",
    )

    # Escape sequences that change terminal state — strip before printing
    # (e.g. enter/exit alternate screen, show/hide cursor, set title)
    _TERM_STATE_ESC = re.compile(
        r'\x1b\[\?[0-9;]*[hl]'   # mode set/reset: ?1049h (alt screen), ?25l (cursor)
        r'|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)'  # OSC sequences (set title, etc.)
        r'|\x1b[()][A-B0-2]'     # charset designations
    )

    def _safe_line(line):
        """Strip terminal-state escape sequences from a line of command output."""
        return _TERM_STATE_ESC.sub('', line)

    progress = _LiveProgress()
    _last_stem = [None]   # shared across reader threads to collapse progress spam

    def _reader(stream, buf, color):
        pending = b''
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                pending += chunk
                # Split on both \n and \r so apt's carriage-return progress lines print
                while True:
                    for sep in (b'\n', b'\r'):
                        idx = pending.find(sep)
                        if idx != -1:
                            raw = pending[:idx]
                            pending = pending[idx + 1:]
                            break
                    else:
                        break
                    line = raw.decode('utf-8', errors='replace').rstrip('\r\n')
                    buf.append(line)
                    # Suppress sudo password prompts that sudo -S emits to stderr
                    if sudo_password is not None and (
                        '[sudo]' in line or
                        'password for' in line.lower() or
                        'sorry, try again' in line.lower() or
                        'sudo:' in line.lower()
                    ):
                        continue
                    # Suppress known noise / internal app errors
                    if any(n in line for n in _NOISE):
                        continue
                    safe = _safe_line(line)
                    if safe.strip():
                        # apt's machine-readable status lines (APT::Status-Fd=1) are
                        # for the live % only — feed them to the spinner, never print
                        # the raw "dlstatus:…/pmstatus:…" noise.
                        if safe.startswith(("dlstatus:", "pmstatus:", "status:")):
                            progress.feed(safe)
                            continue
                        # Collapse apt/snap progress spam (hundreds of % / spinner
                        # frames) to ONE clean line per task — display only; the
                        # captured buffer above keeps the raw output intact. Still
                        # feed EVERY frame so the live % keeps advancing even while
                        # we suppress the duplicate output lines.
                        if _is_progress_line(safe):
                            progress.feed(safe)
                            stem = _progress_stem(safe)
                            if stem and stem == _last_stem[0]:
                                continue
                            _last_stem[0] = stem
                            safe = (stem + " …") if stem else safe
                        else:
                            _last_stem[0] = None
                            progress.feed(safe)
                        progress.print_line(f"  {color}{safe}{R}")
        except Exception:
            pass
        finally:
            try:
                # Flush any trailing partial line that never got terminated
                if pending:
                    line = pending.decode('utf-8', errors='replace').rstrip('\r\n')
                    if line:
                        buf.append(line)
                        safe = _safe_line(line)
                        if safe.strip() and not any(n in line for n in _NOISE):
                            progress.print_line(f"  {color}{safe}{R}")
            except Exception:
                pass
            stream.close()

    try:
        proc_env = os.environ.copy()
        # Only apt/dpkg need plain-text mode — setting these globally has no
        # effect elsewhere but we keep them scoped to be tidy.
        if re.search(r'\b(?:apt|apt-get|dpkg|aptitude|do-release-upgrade)\b', actual_cmd):
            proc_env.update({
                'DEBIAN_FRONTEND': 'noninteractive',
                'APT_LISTCHANGES_FRONTEND': 'none',
                'DPKG_COLORS': 'never',
            })
        proc = subprocess.Popen(
            actual_cmd, shell=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=proc_env,
            bufsize=0,
            start_new_session=True,
        )
        if sudo_password is not None:
            try:
                proc.stdin.write((sudo_password + '\n').encode())
                proc.stdin.flush()
            except Exception:
                pass
        try:
            proc.stdin.close()
        except Exception:
            pass

        t_out = threading.Thread(target=_reader, args=(proc.stdout, stdout_lines, DIM),        daemon=True)
        t_err = threading.Thread(target=_reader, args=(proc.stderr, stderr_lines, YELLOW+DIM), daemon=True)
        t_prog = threading.Thread(target=progress.loop, daemon=True)
        t_out.start(); t_err.start(); t_prog.start()

        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_cmd_tree(proc)
            try:
                proc.wait(timeout=8)
            except Exception:
                pass
            stderr_lines.append(f"Timed out after {timeout}s")
        except KeyboardInterrupt:
            # Ctrl+C — kill the child process tree but don't exit TuxGenie
            _kill_cmd_tree(proc)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            progress.done.set(); t_prog.join(1)
            t_out.join(2); t_err.join(2)
            _restore_terminal()
            print(f"\n  {YELLOW}Command cancelled.{R}")
            return -1, '\n'.join(stdout_lines), 'Cancelled by user'
        progress.done.set(); t_prog.join(1)
        t_out.join(5); t_err.join(5)

        rc = proc.returncode
        if timed_out and (rc is None or rc == 0):
            rc = -124
        return rc, '\n'.join(stdout_lines), '\n'.join(stderr_lines)
    except KeyboardInterrupt:
        progress.done.set()
        _restore_terminal()
        print(f"\n  {YELLOW}Cancelled.{R}")
        return -1, '', 'Cancelled by user'
    except Exception as e:
        progress.done.set()
        return -1, '', str(e)


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 5 — CORE FIX ENGINE  (shared by all features)
# ═══════════════════════════════════════════════════════════════════════════════
def _prune_messages(messages, max_keep=6):
    """Keep conversation history bounded to save tokens.
    Keeps: first user message (the original task) + last max_keep messages."""
    if len(messages) <= max_keep + 1:
        return messages
    # Always keep the first message (original task description)
    return [messages[0]] + messages[-(max_keep):]

def _synthesize_findings(backend, question: str, step_outputs: list):
    """
    After steps complete, call Haiku with the actual outputs to generate
    either a direct answer (info tasks) or a Warp-style action summary.
    """
    parts = []
    for s in step_outputs:
        cmd = s.get("command", "")
        out = (s.get("stdout", "") or "").strip()
        if cmd and out:
            parts.append(f"$ {cmd}\n{out[:600]}")
        elif cmd:
            parts.append(f"$ {cmd}\n(ran successfully, no output)")
    if not parts:
        return
    data_block = "\n\n".join(parts)

    # Detect if this was an ACTION task (modifying system) vs INFO task (reading)
    all_cmds = " ".join(s.get("command", "") for s in step_outputs)
    _action_markers = ("apt ", "apt-get", "systemctl ", "sysctl -w", "dpkg ", "snap ",
                       "pip ", "tee /", "sed -i", "update-", " install", " remove",
                       "chmod ", "chown ", "rm ", "mv ", "cp /", "echo >", ">> /")
    is_action = any(m in all_cmds for m in _action_markers)

    if is_action:
        synth_system = (
            "You are TuxGenie. Commands were just run on the user's Linux system. "
            "Write a clear completion summary in plain text using these EXACT section labels "
            "(one per line, keep each section to 2-4 bullet points max):\n\n"
            "✓ Changes made:\n"
            "  • [what changed — include before/after values where the outputs show them]\n\n"
            "⚡ Still to watch:\n"
            "  • [what is still limited, slow, or could be improved based on the data]\n\n"
            "→ Next steps:\n"
            "  • [2-3 concrete things the user should do now]\n\n"
            "Be specific — use real numbers from the outputs. No JSON. No markdown headers. "
            "Use ONLY these bullet characters: • ✓ ⚡ → — never use ❯. "
            "Under 12 lines total."
        )
        synth_content = (
            f"Task performed: {question}\n\n"
            f"Commands run and their outputs:\n{data_block}\n\n"
            "Write the completion summary."
        )
        header = f"\n  {GREEN}{BOLD}What happened:{R}\n"
    else:
        synth_system = (
            "You are TuxGenie. The user asked a question and commands were run to gather data. "
            "Give a direct, specific plain-English answer using ONLY the real data from the outputs. "
            "Be concrete — use the actual numbers and values. "
            "Do NOT say 'run these commands', 'look it up online', or give generic advice. "
            "3-6 sentences. No JSON. No markdown. Never use the ❯ character."
        )
        synth_content = (
            f"User's question: {question}\n\n"
            f"Data gathered from the system:\n{data_block}\n\n"
            "Answer the user's question directly using this data."
        )
        header = f"\n  {GREEN}{BOLD}Here's what we found:{R}\n"

    try:
        answer = ask_ai(backend, synth_system,
                        [{"role": "user", "content": synth_content}], max_tokens=500)
        # Sanitize AI output: replace ❯ (TuxGenie's own prompt char) with →
        # so the model can't accidentally inject our input prompt into displayed text
        answer = (answer or "").strip().replace('❯', '→')
        if answer:
            print(header)
            for line in answer.splitlines():
                line = line.strip()
                if not line:
                    print()
                    continue
                if len(line) > 72:
                    for wrapped in textwrap.wrap(line, width=72):
                        print(f"  {wrapped}")
                else:
                    print(f"  {line}")
            print()
    except Exception:
        pass


def fix_engine(backend, system, messages, session_log, max_rounds=10):
    """
    Runs the AI→display→execute→iterate loop.
    backend: AnthropicBackend instance
    session_log: list, commands are appended for rollback.
    """
    if not backend:
        err("No AI backend configured. Run settings to set up your API key.")
        return

    # ── Smart model routing: start with Haiku, escalate on failure ──
    user_text = messages[0].get("content", "") if messages else ""

    # A bare "q"/"back"/"cancel" is not a task — return to the menu, no AI call.
    if _is_back(user_text):
        return

    # ── Genie Memory: try a saved fix first (zero API cost when it works) ──
    recalled = _mem_recall(user_text)
    if recalled and _mem_apply_recalled(recalled):
        return

    backend.select_model_for_task(user_text, round_num=1)
    print(f"\n  {CYAN}{BOLD}⚡ AI: {backend.label()}{R}")

    approve_state = {"all": False}   # session-wide "yes to all" toggle

    for rnd in range(1, max_rounds+1):
        hdr(f"Round {rnd}/{max_rounds}")

        # Escalate model on retry rounds (Haiku failed → Sonnet)
        if rnd > 1:
            prev_m = backend.model
            backend.select_model_for_task(user_text, round_num=rnd)
            if backend.model != prev_m:
                print(f"  {YELLOW}↑ Escalating to {backend.model} for better results{R}")

        # Prune old messages to prevent token bloat
        messages = _prune_messages(messages)

        # Dynamic max_tokens based on model
        out_tokens = 3072 if "haiku" in backend.model else 4096

        try:
            raw = ask_ai(backend, system, messages, max_tokens=out_tokens)
        except RuntimeError as e:
            # Auto-switch to another FREE provider on a limit/outage (never Claude),
            # rotating through EVERY free provider (Gemini → Groq → …)
            # once — tracking those already tried so it can't ping-pong between two.
            raw = None
            _tried = {_provider_name(backend)}
            _fix_errors = {}
            while raw is None and _should_failover_ai_error(e):
                if _is_oversized_ai_error(e):
                    messages = _shrink_messages(messages)
                nb = _failover_backend(backend, exclude=_tried)
                if nb is None:
                    break
                _from = _provider_name(backend)
                _fix_errors[_from] = _short_reason(e)
                _announce_free_failover(_from, nb, _short_reason(e, 90))
                backend = nb
                _tried.add(_provider_name(nb))
                out_tokens = 3072 if "haiku" in backend.model else 4096
                try:
                    raw = ask_ai(backend, system, messages, max_tokens=out_tokens)
                except RuntimeError as e2:
                    e = e2          # this provider also failed — try the next one
                except Exception as e2:
                    err(str(e2)[:400]); return
            if raw is None and _should_failover_ai_error(e):
                _fix_errors[_provider_name(backend)] = _short_reason(e)
                # Free rotation spent — offer Claude (paid, explicit consent only).
                cb = _offer_claude_fallback(backend)
                if cb is not None:
                    backend = cb
                    out_tokens = 3072 if "haiku" in backend.model else 4096
                    try:
                        raw = ask_ai(backend, system, messages, max_tokens=out_tokens)
                    except Exception as e2:
                        err(str(e2)[:400]); return
            if raw is None:
                # Couldn't recover. Prefer the structured free-exhausted explanation
                # when this was a rate-limit/outage rotation; otherwise show the
                # last provider message verbatim.
                if _is_transient_ai_error(e):
                    _explain_free_exhausted(_fix_errors, backend)
                elif _should_failover_ai_error(e):
                    err("Every free provider failed (a key was rejected, or the request "
                        "was too large).")
                    print(f"  {DIM}Claude was not used. Fix a key in Settings → 8, "
                          f"or try a shorter request.{R}")
                else:
                    msg = str(e)
                    (warn if "429" in msg else err)(msg[:400])
                    if not any(s in msg.lower() for s in (
                            "connection refused", "network", "timed out", "offline")):
                        print(f"  {DIM}Tip: Settings → 8 to switch AI provider.{R}")
                # Report anything that isn't the user's to fix (bad key/offline):
                # a limit/outage we couldn't fail over from, or an unexpected error.
                if not _is_user_actionable_error(e):
                    reason = ("transient_no_failover" if _is_transient_ai_error(e)
                              else "unexpected_ai_error")
                    _report_error_from_exc(e, feature=_active_feature or "fix",
                                           tags={"provider": _provider_name(backend),
                                                 "reason": reason})
                return
        except (urllib.error.URLError, OSError) as e:
            eno = getattr(e, "errno", None)
            if eno == 11:
                err("Network busy (EAGAIN). Retried 4 times but still failed. Check your internet connection or try again in a moment.")
            elif eno in (111, 61):
                err("Connection refused. Check your internet connection.")
            else:
                err(f"Network error: {e}  — Check your connection or backend.")
            return
        except Exception as e:
            err(f"Unexpected error: {e}")
            # A genuinely unexpected error here means a real bug — always report.
            _report_error_from_exc(e, feature=_active_feature or "fix",
                                   tags={"provider": _provider_name(backend),
                                         "reason": "unexpected"})
            return

        try:
            plan = json.loads(clean_json(raw))
        except json.JSONDecodeError as e:
            err(f"Could not parse response: {e}")
            print(C(raw[:400], DIM))
            # The AI returned something we couldn't parse — a real bug signal
            # (bad prompt/response handling), worth capturing.
            _report_error_from_exc(e, feature=_active_feature or "fix",
                                   tags={"provider": _provider_name(backend),
                                         "reason": "json_parse_failed"})
            return

        analysis = plan.get("analysis","")
        if analysis and not backend.expert_mode:
            print(f"\n{BOLD}Analysis:{R} {analysis}")

        if plan.get("resolved", False):
            ok("Already resolved! Nothing to do.")
            sc = plan.get("success_check","")
            if sc: info(f"Verify: {C(sc, CYAN)}")
            return

        steps = plan.get("steps",[])
        if not steps:
            warn("No steps returned — issue may already be resolved.")
            return

        step_outputs = []
        aborted      = False

        for i, step in enumerate(steps, 1):
            output_has_errors = False
            # .get(k, default) does NOT replace JSON null — coerce None explicitly.
            risk    = (step.get("risk") or "safe").lower()
            cmd     = (step.get("command") or "").strip()
            desc    = step.get("description") or ""
            meaning = step.get("what_this_means") or ""

            if is_dangerous(cmd):
                risk = "dangerous"

            pct = int(i / len(steps) * 100)
            bar = C("█" * int(pct/5), CYAN) + C("░" * (20 - int(pct/5)), DIM)
            rb  = {"safe":     C(" SAFE ",    GREEN,  BOLD),
                   "moderate": C(" WORKING ", CYAN,   BOLD),
                   "dangerous":C(" RISKY ",   RED,    BOLD),
                  }.get(risk, C(f" {risk.upper()} ", DIM))

            if backend.expert_mode:
                if cmd:
                    print(f"\n  {DIM}[{i}/{len(steps)}]{R}  {DIM}$ {cmd}{R}")
            else:
                print(f"\n{'─'*60}")
                print(f"  {BOLD}Step {i}/{len(steps)}{R}  {rb}  {bar} {CYAN}{BOLD}{pct}%{R}")
                print(f"  {desc}")
                if meaning:
                    print(f"  {DIM}→ {meaning}{R}")
                if cmd:
                    print(f"  {DIM}$ {cmd}{R}")

            if not cmd:
                info("(informational — nothing to run)"); continue

            # Block only genuinely destructive commands (DANGER_RE matches)
            if risk == "dangerous":
                print(f"\n  {BG_RED}{BOLD}  ⚠  This command could permanently destroy data.  {R}")
                print(f"  {RED}Skipping for safety. Run manually if you are certain.{R}")
                step_outputs.append({"step": i, "command": cmd, "skipped": True})
                continue

            # Ask before running anything that changes the system (read-only
            # steps run automatically). Power users can set auto_approve to skip.
            _needs_root = cmd.strip().startswith("sudo") or step.get("requires_root", False)
            try:
                if not _approval_gate(cmd, _needs_root, backend, approve_state):
                    info("Skipped.")
                    step_outputs.append({"step": i, "command": cmd, "skipped": True})
                    continue
            except _AbortSession:
                warn("Stopped."); aborted = True
                break

            # Get sudo password once — cached for the whole session
            sudo_pw = None
            if cmd.strip().startswith("sudo"):
                try:
                    sudo_pw = get_or_cache_sudo_password()
                except KeyboardInterrupt:
                    warn("Stopped."); aborted = True
                if aborted:
                    break

            expects_output = False
            empty_output = False
            downloaded_html = False
            output_has_errors = False
            exit1_is_ok = False

            if is_gui_cmd(cmd):
                # Launch GUI apps silently in background — never flood the terminal
                print(f"\n  {CYAN}▶ Launching app…{R}")
                subprocess.Popen(
                    cmd + " >/dev/null 2>&1",
                    shell=True,
                    start_new_session=True,
                )
                time.sleep(0.8)
                rc, stdout, stderr = 0, "App launched in background.", ""
                ok("App launched! Check your taskbar or desktop.")
            else:
                print(f"\n  {CYAN}▶ Running…{R}")
                rc, stdout, stderr = run_cmd_live(cmd, sudo_password=sudo_pw)

                # ── Smart success detection ──
                # Check output for failure patterns even when rc == 0.
                # Patterns are anchored to start-of-line (or after whitespace) so
                # they don't fire on package descriptions like "firefox/jammy ..."
                # or on legitimate uses of "is not installed" inside a verification.
                combined_out = (stdout + "\n" + stderr)
                _FAIL_RES = [
                    re.compile(r'(?im)^\s*(?:error|fatal):'),
                    re.compile(r'(?im)^\s*E:\s'),
                    re.compile(r'(?im)^\s*dpkg:\s+error'),
                    re.compile(r'(?im)^\s*\S+:\s+command not found'),
                    re.compile(r'(?im)^\s*permission denied'),
                    re.compile(r'(?im)^\s*unable to locate package'),
                    re.compile(r'(?im)^\s*could not resolve host'),
                    re.compile(r'(?im)\b404 not found\b'),
                    re.compile(r'(?im)\b403 forbidden\b'),
                    re.compile(r'(?im)connection refused'),
                    re.compile(r'(?im)^\s*no such file or directory'),
                    re.compile(r'(?im)^\s*failed to fetch'),
                ]
                # ── Don't error-check echo payloads in fallback commands ──
                # e.g. `which foo || echo 'foo is not installed'` — the echo is
                # intentional confirmation output, not an actual error.
                # Also: dpkg -s / systemctl is-active routinely print "not installed"
                # / "inactive" as legitimate result strings, not failures.
                _result_string_cmds = ("dpkg -s", "dpkg-query", "systemctl is-active",
                                       "systemctl is-enabled", "snap info")
                if "|| echo" in cmd and rc == 0:
                    output_has_errors = False
                elif any(cmd.strip().startswith(c) for c in _result_string_cmds) and rc in (0, 1, 3):
                    output_has_errors = False
                else:
                    output_has_errors = any(r.search(combined_out) for r in _FAIL_RES)

                # ── Empty output detection ──
                # Commands that produce no output when output was expected
                _EXPECTS_OUTPUT = [
                    "grep", "curl", "wget", "apt-cache search",
                    "apt-cache show", "snap info", "flatpak search",
                    "which", "find", "locate", "dpkg -s", "dpkg -l",
                    "cat ", "head ", "tail ",
                ]
                expects_output = any(cmd.strip().startswith(k) or
                                     (" | " in cmd and k in cmd)
                                     for k in _EXPECTS_OUTPUT)
                empty_output = not stdout.strip() and not stderr.strip()

                # ── Downloaded file type check ──
                # Detect if a downloaded file is actually HTML (not a real package)
                downloaded_html = False
                if ("curl" in cmd or "wget" in cmd) and rc == 0 and stdout.strip():
                    out_lower = stdout.strip().lower()
                    if (out_lower.startswith("<!doctype") or
                        out_lower.startswith("<html") or
                        "<head>" in out_lower[:500]):
                        downloaded_html = True

                # ── Exit-1 from probe/search commands is "nothing found", not an error ──
                _PROBE_CMDS = ("grep", "find ", "which ", "type ", "snap list", "flatpak list",
                               "dpkg -l", "dpkg-query", "apt-cache search", "apt-cache show",
                               "snap info", "flatpak search", "locate ")
                is_probe = any(cmd.strip().startswith(k) or k in cmd
                               for k in _PROBE_CMDS)
                exit1_is_ok = is_probe and rc == 1

                if rc == 0 and not output_has_errors and not (expects_output and empty_output) and not downloaded_html:
                    if not backend.expert_mode:
                        ok("This step completed successfully.")
                elif exit1_is_ok:
                    # grep/which/type exit 1 = "not found" — that's a valid result
                    if not backend.expert_mode:
                        ok("Nothing found (this is the expected result).")
                elif downloaded_html:
                    warn("Downloaded an HTML page instead of a real file. The AI will fix this.")
                elif rc == 0 and expects_output and empty_output:
                    warn("Command returned empty output — result is inconclusive. The AI will review.")
                elif rc == 0 and output_has_errors:
                    warn("Command ran but output suggests a problem. The AI will review this.")
                elif rc == 127:
                    warn("That program is not installed on this system — the AI will find another way.")
                elif rc == -1:
                    warn("Command timed out. The AI will try a different approach.")
                else:
                    print(C(f"  ✗ Exit {rc}", RED))
                    warn("This step had an issue. The AI will look at this and try to fix it.")

            step_ok = (exit1_is_ok or (rc == 0 and not output_has_errors
                       and not (expects_output and empty_output)
                       and not downloaded_html))
            entry = {"step":i,"command":cmd,"returncode":rc,
                     "stdout":stdout[:1500],"stderr":stderr[:500],
                     "success": step_ok}
            if downloaded_html:
                entry["note"] = "Downloaded HTML page instead of real file"
            if expects_output and empty_output:
                entry["note"] = "Empty output — result inconclusive"
            step_outputs.append(entry)
            session_log.append(entry)

        if aborted:
            return

        # ── Auto-verification ──
        # Run verify_command to PROVE the task is done, don't just ask the user
        verify_cmd = (plan.get("verify_command") or "").strip()
        sc = plan.get("success_check") or ""
        any_step_failed = any(
            not s.get("success", True) for s in step_outputs if not s.get("skipped")
        )

        if verify_cmd:
            if not backend.expert_mode:
                print(f"\n{'─'*60}")
            print(f"  {CYAN}{BOLD}Verifying…{R}" if backend.expert_mode else f"  {CYAN}{BOLD}Verifying task completion…{R}")
            sudo_pw_v = None
            if verify_cmd.strip().startswith("sudo"):
                try:
                    sudo_pw_v = get_or_cache_sudo_password()
                except KeyboardInterrupt:
                    pass
            v_rc, v_stdout, v_stderr = run_cmd_live(verify_cmd, sudo_password=sudo_pw_v, timeout=30)
            v_combined = (v_stdout + "\n" + v_stderr).lower()
            # "not found" / "not installed" are SUCCESS signals for removal tasks —
            # don't count them as errors here; let v_rc decide pass/fail
            v_has_errors = any(p.lower() in v_combined for p in [
                "error:", "no such file", "failed", "inactive", "dead",
            ])
            # ── Stronger verification: empty output = not verified ──
            v_empty = not v_stdout.strip() and not v_stderr.strip()
            # Reject weak verify commands that use || echo or || true
            v_is_weak = ("|| echo" in verify_cmd or "|| true" in verify_cmd
                         or "|| :" in verify_cmd)
            # If all steps passed and verify exits 0 (even empty), accept it —
            # empty output on exit 0 often means "nothing found" (removal success)
            v_steps_all_ok = not any_step_failed
            if v_rc == 0 and not v_has_errors and not v_is_weak and (not v_empty or v_steps_all_ok):
                print(f"\n  {GREEN}{BOLD}✓ VERIFIED — Task completed successfully!{R}")
                if plan.get("needs_synthesis"):
                    _synthesize_findings(backend, user_text, step_outputs)
                elif sc:
                    info(sc)
                print(f"  {DIM}Long live Linux! 🐧{R}")
                _ask_rating()
                _failed_for_mem = next((s for s in step_outputs if not s.get("success", True) and not s.get("skipped")), {})
                _mem_record_fix(
                    user_text,
                    [s.get("command", "") for s in step_outputs if s.get("success")],
                    failing_cmd=_failed_for_mem.get("command", ""),
                    error_excerpt=(_failed_for_mem.get("stderr") or _failed_for_mem.get("stdout") or "")[:400],
                )
                return
            else:
                if v_is_weak:
                    warn("Weak verify command rejected — needs a real check.")
                elif v_empty:
                    warn("Verification returned no output — cannot confirm success.")
                else:
                    warn("Verification failed — task is NOT yet complete.")
                # Add verification output to step_outputs for the AI
                step_outputs.append({
                    "step": "verify", "command": verify_cmd,
                    "returncode": v_rc,
                    "stdout": v_stdout[:2000], "stderr": v_stderr[:1000],
                    "success": False
                })
        elif not any_step_failed:
            # No verify_command but all steps passed — ask user as fallback
            if plan.get("needs_synthesis"):
                _synthesize_findings(backend, user_text, step_outputs)
                print(f"  {DIM}Long live Linux! 🐧{R}")
                _ask_rating()
                _failed_for_mem = next((s for s in step_outputs if not s.get("success", True) and not s.get("skipped")), {})
                _mem_record_fix(
                    user_text,
                    [s.get("command", "") for s in step_outputs if s.get("success")],
                    failing_cmd=_failed_for_mem.get("command", ""),
                    error_excerpt=(_failed_for_mem.get("stderr") or _failed_for_mem.get("stdout") or "")[:400],
                )
                return
            if sc:
                print(f"\n  {CYAN}{BOLD}How to check if it worked:{R} {sc}")
            try:
                time.sleep(0.3)
                sys.stdout.flush()
                print(f"\n{'─'*60}")
                print(f"\n  {GREEN}{BOLD}Did that fix your problem?{R}")
                ans = input(f"  Type {C('y',GREEN,BOLD)} for yes, {C('n',YELLOW,BOLD)} to keep trying: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!"); sys.exit(0)
            if ans in ("y", "yes"):
                print(f"\n  {GREEN}{BOLD}🎉 Great! Glad it's working now!{R}")
                print(f"  {DIM}Long live Linux! 🐧{R}")
                _ask_rating()
                _failed_for_mem = next((s for s in step_outputs if not s.get("success", True) and not s.get("skipped")), {})
                _mem_record_fix(
                    user_text,
                    [s.get("command", "") for s in step_outputs if s.get("success")],
                    failing_cmd=_failed_for_mem.get("command", ""),
                    error_excerpt=(_failed_for_mem.get("stderr") or _failed_for_mem.get("stdout") or "")[:400],
                )
                return

        if rnd >= max_rounds:
            warn(f"We've tried {max_rounds} rounds. If it's still not fixed:")
            info("Try asking on https://askubuntu.com or https://reddit.com/r/linux4noobs")
            return

        # ── Better error feedback to AI ──
        # Clearly tell the AI what failed, what worked, and what NOT to repeat
        failed_steps = [s for s in step_outputs if not s.get("success", True) and not s.get("skipped")]
        passed_steps = [s for s in step_outputs if s.get("success", False)]

        # ── Count download failures across all rounds for early-stop ──
        all_cmds_so_far = " ".join(m.get("content","") for m in messages if m.get("role") == "user")
        download_failures = sum(1 for s in failed_steps
                                if any(k in s.get("command","") for k in ("curl","wget","download")))
        # Check all rounds by counting "404" and "not found" mentions in conversation
        total_404s = all_cmds_so_far.lower().count("404") + all_cmds_so_far.lower().count("not found")

        feedback = "NOT YET RESOLVED.\n\n"

        # ── Early stop: too many download failures → app likely doesn't exist ──
        if download_failures >= 2 or total_404s >= 3:
            feedback += (
                "IMPORTANT: Multiple download attempts have FAILED (404 / not found). "
                "This strongly suggests the app does NOT have a Linux desktop version. "
                "You MUST either:\n"
                "  1. Confirm the app is NOT available for Linux and tell the user honestly.\n"
                "     Suggest: web app version, similar Linux alternatives, or Wine.\n"
                "     Set resolved:true with a clear explanation.\n"
                "  2. ONLY if you are CERTAIN a Linux version exists, provide the EXACT "
                "verified URL (not a guess).\n"
                "Do NOT try another wget/curl with a guessed URL.\n\n"
            )

        if failed_steps:
            feedback += "FAILED steps (DO NOT repeat these commands or approaches):\n"
            for s in failed_steps:
                feedback += f"  - Command: {s.get('command','')}\n"
                feedback += f"    Exit code: {s.get('returncode','?')}\n"
                err_out = s.get('stderr','') or s.get('stdout','')
                if err_out:
                    feedback += f"    Error: {err_out[:500]}\n"
        if passed_steps:
            feedback += "\nSteps that WORKED (do not redo these):\n"
            for s in passed_steps:
                feedback += f"  - {s.get('command','')}\n"
        feedback += (
            "\nYou MUST try a COMPLETELY DIFFERENT approach or method.\n"
            "Do NOT repeat any of the above failed commands with minor tweaks.\n"
            "If the previous approach used apt, try snap or flatpak or downloading "
            "from the official website. Exhaust all alternatives.\n"
            "Include a verify_command that PROVES the task is done.\n"
        )

        messages.append({"role": "assistant", "content": raw})
        messages.append({"role": "user", "content": feedback})

# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 6 — 20 FEATURES
# ═══════════════════════════════════════════════════════════════════════════════

def _lang_note() -> str:
    """Return a language instruction for the AI if the system is non-English."""
    lang = (os.environ.get("LANG") or os.environ.get("LANGUAGE") or "en_US").split(".")[0]
    code = lang.split("_")[0].lower()
    if code in ("en", "c", "posix", ""):
        return ""
    return (f"\n\nLANGUAGE INSTRUCTION: The user's system language is '{lang}'. "
            "Write ALL analysis, descriptions, explanations, and step descriptions in that language. "
            "Keep shell commands, package names, and file paths in English only.\n")

def _sys_ctx_block(extra: dict) -> str:
    ctx = "\n\nSYSTEM CONTEXT:\n" + json.dumps(extra, indent=2)
    ctx += _lang_note()
    # Distro-aware reminder
    pm = extra.get("pkg_mgr", "")
    if pm and pm != "apt":
        ctx += f"\n\nDISTRO NOTE: This system uses '{pm}' as the package manager. Use '{pm}' commands (NOT apt) for all package operations.\n"
    # Cross-session memory: what the user has done before, and what's installed.
    # These blocks live INSIDE the cached system prompt, so they cost nothing
    # on cache hits but give the model real continuity across tasks/sessions.
    fp = _load_fingerprint()
    if fp:
        ctx += "\n\nINSTALLED ENVIRONMENT (collected once per session):\n" + json.dumps(fp, indent=2)
    ctx += _mem_block()
    ctx += _recent_tasks_block()
    ctx += _recent_actions_block()
    return ctx

# ── FEATURE 1: Fix Issue (general) ───────────────────────────────────────────
def feat_fix(backend, bctx, slog):
    hdr("Fix Issue — Describe your problem")
    try:
        issue = input(f"\n{BOLD}{BLUE}What's the problem?{R} ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not issue: return
    agentic_engine(backend, issue, bctx, slog)

# ── FEATURE 2: Health Dashboard ───────────────────────────────────────────────
def feat_health(backend, bctx, slog):
    hdr("Health Dashboard — Full system scan")
    with Spinner("Collecting health data…"):
        ctx = {**bctx, **health_ctx()}

    # ── Display directly — no AI needed for basic health data ──
    section("System Overview")
    print(f"  {DIM}OS:{R}      {ctx.get('os','?')}")
    print(f"  {DIM}Kernel:{R}  {ctx.get('kernel','?')}  ·  {ctx.get('arch','?')}")
    print(f"  {DIM}Uptime:{R}  {ctx.get('uptime','?')}")

    section("CPU & Memory")
    for line in ctx.get('cpu_usage','').splitlines()[:3]:
        if line.strip(): print(f"  {line}")
    for line in ctx.get('memory','').splitlines()[:3]:
        if line.strip(): print(f"  {line}")

    section("Disk Space")
    for line in ctx.get('disk','').splitlines():
        if line.strip():
            pct = re.search(r'(\d+)%', line)
            col = RED if pct and int(pct.group(1)) >= 90 else (YELLOW if pct and int(pct.group(1)) >= 75 else GREEN)
            print(f"  {col}{line}{R}")

    section("Failed Services")
    failed = ctx.get('failed_services','').strip()
    units = _parse_failed_units(failed)
    if units:
        for u in units:
            print(f"  {RED}{u}{R}")
        for line in failed.splitlines()[:8]:
            if line.strip() and not line.lower().startswith("legend"):
                print(f"  {DIM}{line}{R}")
    else:
        ok("No failed services")

    section("Temperatures")
    temps = ctx.get('temps','').strip()
    if temps:
        for line in temps.splitlines()[:8]:
            if line.strip(): print(f"  {line}")
    else:
        print(f"  {DIM}(temperature sensors not available){R}")

    disk_hot = any(
        int(m.group(1)) >= 90
        for m in (re.search(r"(\d+)%", l) for l in ctx.get("disk", "").splitlines() if l)
        if m
    )
    has_issues = bool(units) or disk_hot
    if not has_issues:
        print(f"\n  {GREEN}{BOLD}✓ System looks healthy!{R}")
        return

    print(f"\n  {YELLOW}{BOLD}Issues detected — using built-in playbooks (no AI yet).{R}")
    extra = _health_issue_collect(units)
    results = {
        "failed_units": units,
        "failed_services": failed,
        "failed_plain": extra.get("failed_plain", ""),
        "disk": ctx.get("disk", ""),
        **extra,
    }
    plan = _health_build_plan(results, bctx or {})
    applied = 0
    if plan:
        print(f"\n  {CYAN}{BOLD}Safe fixes ready{R}  "
              f"{DIM}({len(plan)} — each shown before it runs){R}\n")
        applied, aborted, _early = _apply_approved_plan(plan, slog, source="health")
    else:
        info("No safe automatic fix for this exact issue yet.")
        aborted = False

    still = _parse_failed_units(
        _r("systemctl --failed --plain --no-legend --no-pager 2>/dev/null"))
    disk_now = _r("df -P / /boot /home /var 2>/dev/null") or ctx.get("disk", "")
    disk_still_hot = _df_critical_full(disk_now)
    if units and not still:
        ok("Failed services are cleared.")
    elif still:
        warn("Still failed: " + ", ".join(still))

    prompt = (
        "Remaining health issues after the built-in playbook.\n"
        f"Originally failed: {', '.join(units) or 'none'}\n"
        f"Still failed: {', '.join(still) or 'none'}\n"
        f"Applied {applied} local fix(es). Only suggest more if something is still wrong."
    )
    _offer_optional_ai(
        backend, {**ctx, **extra}, slog, prompt,
        needed=bool(still) or disk_still_hot,
        done_msg="Health playbook finished — nothing leftover for AI.",
        aborted=aborted,
    )

# ── FEATURE 3: Package Wizard ─────────────────────────────────────────────────
def feat_packages(backend, bctx, slog):
    hdr("Package Wizard — Find & install software")
    try:
        want = input(f"\n{BOLD}What do you want to do?{R} {C('(e.g. edit videos, browse web, code Python)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not want: return

    installed = _r("dpkg --get-selections 2>/dev/null | head -50 || rpm -qa 2>/dev/null | head -50 || pacman -Q 2>/dev/null | head -50")
    sys_p = BASE_SYS + f"""
Additional instructions for PACKAGE WIZARD mode:
- Recommend the BEST package(s) for the user's goal on their distro ({bctx.get('pkg_mgr','apt')}).
- Consider: ease of use, stability, popularity, licence.
- Provide install command, a one-line description, and any post-install setup steps.
- If multiple options exist, pick the best one first and mention alternatives.
- Currently installed packages (sample): {installed[:500]}

IMPORTANT — these popular apps are NOT in Ubuntu's default apt repos and need their own repo added first:
  brave-browser  → add https://brave-browser-apt-release.s3.brave.com/ repo + keyring first
  opera-stable   → add https://deb.opera.com/opera-stable/ repo + keyring first
  vivaldi-stable → add https://repo.vivaldi.com/archive/deb/ repo + keyring first
  google-chrome-stable → add https://dl.google.com/linux/chrome/deb/ repo first
  microsoft-edge-stable → add https://packages.microsoft.com/repos/edge repo first
  code (VS Code) → add https://packages.microsoft.com/repos/code repo first
  slack-desktop  → download .deb from https://slack.com/downloads/linux
  zoom           → download .deb from https://zoom.us/download
  discord        → download .deb from https://discord.com/download
Do NOT try apt-cache search or apt install for these without adding their repo first.
""" + _sys_ctx_block(bctx)

    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 4: Network Doctor ─────────────────────────────────────────────────
def feat_network(backend, bctx, slog):
    """Wi-Fi / internet — local playbook first; AI takes over if still down."""
    _run_crisis_playbook("wifi", backend, bctx, slog)

# ── FEATURE 5: Security Audit ─────────────────────────────────────────────────
def feat_security(backend, bctx, slog):
    """Firewall / updates — local checks first. AI takes over if still open."""
    _run_local_playbook(
        "Security Audit — Harden your system",
        _security_playbook_collect,
        _security_show_report,
        _security_build_plan,
        backend, bctx, slog,
        source="security",
        ai_prompt="Review remaining security gaps. Prefer reversible hardening. Do not lock the user out of SSH.",
        leftover=_leftover_security,
    )

# ── FEATURE 6: Disk Detective ─────────────────────────────────────────────────
def feat_disk(backend, bctx, slog):
    """Disk cleanup — local report + safe plan. AI takes over if still critically full."""
    _run_local_playbook(
        "Disk Detective — Free up space",
        _disk_playbook_collect,
        _disk_show_report,
        _disk_build_plan,
        backend, bctx, slog,
        source="disk",
        ai_prompt=(
            "Help free disk space safely. Home project folders (Downloads, WinBoat, "
            "Aspera Connect, etc.) must NOT be deleted unless the user names them. "
            "Prefer caches, logs, trash, unused Flatpak/Snap revisions."
        ),
        done_msg="Done. Home folders were listed only — nothing there was deleted.",
        leftover=_leftover_disk,
    )

# ── FEATURE 7: Driver Check ───────────────────────────────────────────────────
def feat_drivers(backend, bctx, slog):
    """GPU/drivers — NVIDIA crisis playbook, else local firmware playbook."""
    _offer_preflight_snapshot("installing or changing drivers")
    probe = _crisis_nvidia_collect()
    if re.search(r"nvidia", (probe.get("gpu") or "") + (probe.get("driver_k") or ""), re.I):
        _run_crisis_playbook("nvidia", backend, bctx, slog)
        return
    _run_local_playbook(
        "Driver Check — Detect missing drivers",
        _drivers_generic_collect,
        _drivers_show_report,
        _drivers_generic_build_plan,
        backend, bctx, slog,
        source="drivers",
        ai_prompt="Check remaining hardware for missing firmware or drivers. Prefer distro packages.",
        leftover=_leftover_drivers,
    )
    _drivers_soft_gl_followup()

# ── FEATURE 8: Service Manager ────────────────────────────────────────────────
def feat_services(backend, bctx, slog):
    """Failed units — known-issue playbook first. AI takes over if still failed."""
    def _collect():
        extra = _crisis_collect([
            ("failed_plain", "systemctl --failed --plain --no-legend --no-pager 2>/dev/null || true"),
            ("blame", "systemd-analyze blame 2>/dev/null | head -12 || true"),
            ("boot", "systemd-analyze 2>/dev/null | head -3 || true"),
        ])
        extra["failed_units"] = _parse_failed_units(extra.get("failed_plain") or "")
        extra.update(_health_issue_collect(extra["failed_units"]))
        return extra

    def _show(results, _bctx=None):
        section("Boot")
        print(f"  {(results.get('boot') or '').strip() or '(n/a)'}")
        section("Failed units")
        units = results.get("failed_units") or []
        if units:
            for u in units:
                print(f"  {RED}{u}{R}")
        else:
            ok("No failed services")

    _run_local_playbook(
        "Service Manager — Optimise startup & services",
        _collect, _show, _health_build_plan,
        backend, bctx, slog,
        source="services",
        ai_prompt="Fix remaining failed services and only disable units that are clearly unused. Never disable ssh, NetworkManager, display manager, or ufw.",
        leftover=_leftover_failed_units,
    )

# ── FEATURE 9: Log Analyser ───────────────────────────────────────────────────
def feat_logs(backend, bctx, slog):
    """Show journal locally; playbook first. AI takes over if units still failed or a paste needs decoding."""
    try:
        paste = input(
            f"\n{BOLD}Paste an error message (or press Enter to scan recent logs):{R}\n> "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        return

    def _logs_leftover(results, applied, plan):
        if paste:
            return True
        return _leftover_failed_units(results, applied, plan)

    _run_local_playbook(
        "Log Analyser — Decode errors",
        _logs_playbook_collect,
        _logs_show_report,
        _logs_build_plan,
        backend, bctx, slog,
        source="logs",
        ai_prompt=(
            f"Decode this error and suggest a safe fix:\n{paste}"
            if paste else
            "Explain remaining journal errors in plain English and suggest safe fixes."
        ),
        done_msg="Done. Paste a specific error next time if you want it decoded.",
        leftover=_logs_leftover,
    )

# ── FEATURE 10: Update Advisor ────────────────────────────────────────────────
def _apt_sim_phased_and_held(text: str) -> dict:
    """Package names apt would hold back, from `apt-get -s upgrade` output.

    Ubuntu prints phased updates as "deferred due to phasing" and other
    keeps as "have been kept back". Callers use this so [12] doesn't offer
    "install all" as if every listed package will actually upgrade.
    """
    phased, held = [], []
    mode = None
    for line in (text or "").splitlines():
        s = line.strip()
        low = s.lower()
        if "phasing" in low and low.endswith(":"):
            mode = "phased"
            continue
        if "kept back" in low and low.endswith(":"):
            mode = "held"
            continue
        if not s or low.startswith(("the following ", "0 upgraded", "calculating")):
            if low.startswith("the following ") and "phasing" not in low and "kept back" not in low:
                mode = None
            continue
        if mode:
            bucket = phased if mode == "phased" else held
            bucket.extend(tok for tok in s.split() if tok and not tok.endswith(":"))
    return {"phased": phased, "held": held}


def _apt_archive_fetch_failed(blob: str) -> bool:
    """True when apt listed packages but the .deb download 404'd (mirror race)."""
    b = (blob or "").lower()
    if "unable to fetch some archives" in b:
        return True
    if "404" in b and ("not found" in b or "failed to fetch" in b):
        return True
    if "failed to fetch" in b and "not found" in b:
        return True
    return False


def _apt_fetch_used_ipv6(blob: str) -> bool:
    """apt error lines often show [IP: 2620:2d:…] when IPv6 was used."""
    return bool(re.search(r"\[IP:\s*[0-9a-fA-F:]*:[0-9a-fA-F:]+", blob or ""))


def _apt_run_upgrade_resilient(sudo_pw, *, timeout: int = 3600):
    """Upgrade once; on archive 404, refresh indexes (prefer IPv4) and retry.

    Ubuntu/Zorin mirrors sometimes advertise a version whose .deb was already
    rotated — classic '404 Not Found' right after a successful apt-get update.
    One refresh + --fix-missing (and ForceIPv4 when the failure was IPv6)
    clears it for most users without asking them to re-run [12] blindly.
    Returns (rc, combined_stdout, combined_stderr, retried).
    """
    rc, out, err = run_cmd_live(
        "sudo apt-get upgrade -y", sudo_password=sudo_pw, timeout=timeout)
    blob = (out or "") + "\n" + (err or "")
    if rc == 0 or not _apt_archive_fetch_failed(blob):
        return rc, out or "", err or "", False

    use_v4 = _apt_fetch_used_ipv6(blob)
    info("Download hit a missing package file on the mirror (common race). "
         "Refreshing package lists and retrying…")
    if use_v4:
        info("Previous attempt used IPv6 — retrying over IPv4.")
        upd = "sudo apt-get -o Acquire::ForceIPv4=true update -q"
        upg = ("sudo apt-get -o Acquire::ForceIPv4=true upgrade -y "
               "--fix-missing")
    else:
        upd = "sudo apt-get update -q"
        upg = "sudo apt-get upgrade -y --fix-missing"
    run_cmd_live(upd, sudo_password=sudo_pw, timeout=180)
    rc2, out2, err2 = run_cmd_live(upg, sudo_password=sudo_pw, timeout=timeout)
    return rc2, (out or "") + "\n" + (out2 or ""), (err or "") + "\n" + (err2 or ""), True


def _classify_apt_upgrade(upgrade_output: str, remaining: list) -> str:
    """Report an apt upgrade honestly. Given the upgrade command's output and the
    packages STILL upgradable afterwards, return one of:
      'busy'    — dpkg lock held / another apt still running (not a package list)
      'timeout' — upgrade was stopped because it took too long
      'done'    — nothing left, genuinely fully updated
      'phased'  — held back by Ubuntu's gradual (phased) rollout
      'held'    — kept back (need extra packages added/removed)
      'fetch'   — archive 404 / unable to fetch (mirror race; retry update)
      'pending' — still upgradable for some other reason
    Prevents the misleading 'System fully updated' when updates are still pending,
    and the equally misleading 'N updates still pending' when apt list failed
    because a killed-too-early upgrade still holds the lock."""
    blob = (upgrade_output or "").lower()
    rem_list = list(remaining or [])
    rem_blob = "\n".join(str(x) for x in rem_list).lower()
    if _apt_output_lock_busy(blob) or _apt_output_lock_busy(rem_blob):
        return "busy"
    if "timed out after" in blob:
        return "timeout"
    pkgs = [x for x in rem_list if _is_upgradable_line(str(x))]
    if not pkgs:
        return "done"
    if "phasing" in blob:
        return "phased"
    if "kept back" in blob:
        return "held"
    if _apt_archive_fetch_failed(upgrade_output or ""):
        return "fetch"
    return "pending"


def feat_updates(backend, bctx, slog):
    hdr("Check for Updates — Keep your system current")
    _offer_preflight_snapshot("system updates")
    pkg = bctx.get('pkg_mgr', 'apt')

    # ── Run update directly — no AI needed ──
    print(f"\n  {CYAN}Refreshing package lists…{R}")

    # Busy probe BEFORE asking for sudo (BUG-04): idle unattended-upgrade-shutdown
    # is ignored; real apt/dpkg holders get a short wait, then we try anyway.
    if pkg == "apt":
        holders = _apt_busy_holders(include_soft=False)
        if holders:
            info(f"Waiting briefly for {_format_pkg_holders(holders)} to finish…")
            if not _wait_pkg_mgr("apt", timeout=30, interval=2, soft=False):
                info("Still busy — trying anyway (apt will wait on the lock).")
    elif _pkg_mgr_busy(pkg):
        info("Another package operation is still running. Waiting briefly…")
        if not _wait_pkg_mgr(pkg, timeout=30):
            info("Still busy — trying anyway.")

    sudo_pw = None
    try:
        print(f"  {DIM}Admin password needed to run:{R} {CYAN}sudo apt-get update{R}"
              if pkg == "apt" else
              f"  {DIM}Admin password needed for package updates.{R}")
        sudo_pw = get_or_cache_sudo_password()
    except KeyboardInterrupt:
        print(f"  {YELLOW}Cancelled — nothing was changed.{R}")
        return

    if pkg == 'apt':
        update_ok = False
        update_blob = ""
        for attempt in range(1, 4):
            _urc, _uout, _uerr = run_cmd_live(
                "sudo apt-get update -q", sudo_password=sudo_pw, timeout=180)
            update_blob = ((_uout or "") + "\n" + (_uerr or "")).strip()
            if not _apt_output_lock_busy(update_blob) and _urc in (0, None):
                update_ok = True
                break
            if not _apt_output_lock_busy(update_blob):
                # Non-lock failure (mirror/network) — don't spin on retries.
                break
            holders = _apt_busy_holders(include_soft=True, prefer_text=update_blob)
            who = _format_pkg_holders(holders)
            if attempt < 3:
                info(f"Package lock held by {who}. Retrying in a few seconds "
                     f"({attempt}/3)…")
                _pkg_retry_backoff("apt", timeout=15, minimum=5)
            else:
                warn(f"Couldn't refresh package lists — lock still held by {who}. "
                     "Close Software Updater / wait for background updates, then "
                     "run [12] again.")
                return
        if not update_ok and update_blob and not _apt_output_lock_busy(update_blob):
            # Continue — list may still work from the previous index.
            warn("Couldn't reach the update servers; showing what was last known…")

        lines, list_blob0, list_busy0 = _apt_list_upgradable()
        if list_busy0 or _apt_output_lock_busy(list_blob0):
            holders = _apt_busy_holders(include_soft=True, prefer_text=list_blob0)
            warn(f"apt is busy ({_format_pkg_holders(holders)}). Try again in a minute.")
            return
        if lines:
            print(f"\n  {YELLOW}{BOLD}{len(lines)} update(s) available:{R}")
            for l in lines[:20]: print(f"  {DIM}{l}{R}")
            _sim_rc, sim_out, sim_err = run_cmd_live(
                "apt-get -s upgrade", sudo_password=None, timeout=90)
            sim = _apt_sim_phased_and_held((sim_out or "") + "\n" + (sim_err or ""))
            if sim["phased"]:
                info(f"{len(sim['phased'])} of these are phased — Ubuntu is rolling them "
                     "out gradually, so a normal upgrade holds them back.")
                print(f"  {DIM}{', '.join(sim['phased'][:8])}{R}")
            if sim["held"]:
                info(f"{len(sim['held'])} are held back (they need extra packages "
                     "added or removed). A normal upgrade will not install them.")
                print(f"  {DIM}{', '.join(sim['held'][:8])}{R}")
            try:
                ch = input(f"\n  {BOLD}Install the updates apt will actually apply now? [y/n]:{R} ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return
            if ch in ('y', 'yes'):
                print(f"\n  {CYAN}▶ Installing updates… this can take a while.{R}")
                _rc, up_out, up_err, _retried = _apt_run_upgrade_resilient(
                    sudo_pw, timeout=3600)
                up_blob = (up_out or "") + "\n" + (up_err or "")
                # Autoremove needs the lock — never start it on top of a live
                # (or just-killed) upgrade; that is what produced false "pending".
                if _rc == 0:
                    run_cmd_live("sudo apt-get autoremove -y", sudo_password=sudo_pw,
                                 timeout=300)
                elif _pkg_mgr_busy("apt") or _apt_output_lock_busy(up_blob):
                    info("Waiting for apt to release the package lock…")
                    _wait_pkg_mgr("apt", timeout=90)

                remaining, list_blob, list_busy = _apt_list_upgradable()
                status = _classify_apt_upgrade(up_blob + "\n" + list_blob, remaining)
                if list_busy:
                    status = "busy"
                if status == "done":
                    ok("System fully updated.")
                elif status == "busy":
                    warn("apt is still running or the package lock is held. "
                         "This is not a failed update — wait a minute and run [12] again.")
                elif status == "timeout":
                    extra = (f" {len(remaining)} package(s) still listed as upgradable."
                             if remaining else "")
                    warn("The upgrade was still running when the time limit was reached "
                         "and had to be stopped." + extra)
                    print(f"  {DIM}Large upgrades can take a long time; nothing was marked failed.{R}")
                    print(f"  {DIM}Run [12] Check for Updates again; apt will continue.{R}")
                elif status == "fetch":
                    warn(f"{len(remaining)} update(s) still could not download "
                         "(mirror returned 404 even after a refresh).")
                    print(f"  {DIM}This is usually a short Ubuntu mirror glitch, not a broken PC.{R}")
                    print(f"  {DIM}Wait a few minutes and run [12] again — or:{R}")
                    print(f"  {CYAN}sudo apt-get -o Acquire::ForceIPv4=true update "
                          f"&& sudo apt-get upgrade -y --fix-missing{R}")
                    try:
                        _offer_insight_after_failure(
                            "apt_fetch",
                            f"apt upgrade fetch failure · {len(remaining)} remaining",
                            fields={
                                "fix_class": "fetch",
                                "remaining": str(len(remaining)),
                                "retried_ipv4": str(bool(_retried)),
                            },
                            detail=_sanitize_tb(up_blob)[:1500],
                        )
                    except Exception:
                        pass
                elif status == "phased":
                    warn(f"{len(remaining)} update(s) are being rolled out gradually by "
                         f"Ubuntu (\"phased updates\") and are held back for now.")
                    print(f"  {DIM}This is normal — Ubuntu ships some updates to a few machines")
                    print(f"  first, then everyone. They'll install automatically within a few")
                    print(f"  days; nothing is wrong and you don't need to do anything.{R}")
                    try:
                        force = input(f"\n  {BOLD}Install these phased updates now anyway? [y/n]:{R} ").strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        force = "n"
                    if force in ('y', 'yes'):
                        run_cmd_live(
                            "sudo apt-get upgrade -y "
                            "-o APT::Get::Always-Include-Phased-Updates=true",
                            sudo_password=sudo_pw, timeout=3600)
                        rem2, _, busy2 = _apt_list_upgradable()
                        if busy2:
                            warn("apt is still busy — check again in a minute.")
                        elif not rem2:
                            ok("System fully updated (including phased updates).")
                        else:
                            warn("A few updates still couldn't be applied — they may depend on held packages.")
                    else:
                        ok("Done — the remaining updates will arrive automatically soon.")
                elif status == "held":
                    warn(f"{len(remaining)} update(s) were held back (they need extra packages "
                         f"added or removed first).")
                    if (bctx.get("flavour") or "") == "mint":
                        print(f"  {DIM}On Linux Mint, Update Manager (mintupdate) is the safer way "
                              f"to apply these. apt full-upgrade can swap Mint packages for Ubuntu ones.{R}")
                    try:
                        full = input(f"\n  {BOLD}Apply them with a full upgrade now? [y/n]:{R} ").strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        full = "n"
                    if full in ('y', 'yes'):
                        run_cmd_live("sudo apt-get full-upgrade -y", sudo_password=sudo_pw,
                                     timeout=3600)
                        rem3, _, busy3 = _apt_list_upgradable()
                        if busy3:
                            warn("apt is still busy — check again in a minute.")
                        else:
                            ok("System fully updated." if not rem3
                               else "Most updates applied; a few remain.")
                    else:
                        ok("Done. Some updates remain — you can run this again later.")
                else:
                    warn(f"{len(remaining)} update(s) still pending — run this again shortly, "
                         f"or they may need a full upgrade.")
        else:
            if update_ok:
                ok("System is up to date.")
            else:
                warn("Couldn't confirm whether updates are available — "
                     "the package list refresh did not succeed. Try again when online.")
    elif pkg in ('dnf', 'yum'):
        run_cmd_live(f"sudo {pkg} check-update", sudo_password=sudo_pw, timeout=180)
        try:
            ch = input(f"\n  {BOLD}Install all updates? [y/n]:{R} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if ch in ('y', 'yes'):
            rc, _, err = run_cmd_live(f"sudo {pkg} upgrade -y", sudo_password=sudo_pw,
                                      timeout=3600)
            if rc == 0:
                ok("System updated.")
            elif "timed out after" in (err or "").lower() or rc in (-9, -15, -124):
                warn("The upgrade was still running when the time limit was reached. "
                     "Run this again in a few minutes — it will continue.")
            else:
                warn(f"Upgrade finished with code {rc}. Review the output above.")
    elif pkg == 'pacman':
        rc, _, err = run_cmd_live("sudo pacman -Syu --noconfirm", sudo_password=sudo_pw,
                                  timeout=3600)
        if rc == 0:
            ok("System updated.")
        elif "timed out after" in (err or "").lower() or rc in (-9, -15, -124):
            warn("The upgrade was still running when the time limit was reached. "
                 "Run this again in a few minutes — it will continue.")
        else:
            warn(f"Upgrade finished with code {rc}. Review the output above.")
    else:
        # Fallback for unknown package managers — let AI handle
        with Spinner("Checking for updates…"):
            ctx = {**bctx, **update_ctx()}
        sys_p = BASE_SYS + "\nCheck for and apply system updates." + _sys_ctx_block(ctx)
        fix_engine(backend, sys_p, [{"role":"user","content":"Update my system."}], slog)

# ── FEATURE: Upgrade OS to Latest Version ────────────────────────────────────
def feat_os_upgrade(backend, bctx, slog):
    hdr("Upgrade OS to Latest Version")
    _offer_preflight_snapshot("a major OS upgrade")
    pkg = bctx.get('pkg_mgr', 'apt')
    os_str = bctx.get('os', 'Unknown OS')

    print(f"\n  {BOLD}Current OS:{R} {DIM}{os_str}{R}")

    # Check first — Zorin/Mint/Pop and an already-current Ubuntu must not be
    # told this is a failing "MAJOR" jump (do-release-upgrade exits 1 → 256).
    blob = ""
    if pkg == 'apt':
        own = _os_upgrade_own_distro()
        if own:
            print()
            _os_upgrade_report_own(own, os_str)
            return
        status, blob = _probe_release_upgrade()
        if status == "current" or _no_new_release(blob):
            print()
            _os_upgrade_report_current(os_str, probe_blob=blob)
            return
        if status != "available":
            warn("Could not confirm a new Ubuntu release is available.")
            if blob:
                for line in (blob or "").splitlines():
                    if line.strip():
                        print(f"  {DIM}{line.strip()}{R}")
            info("Nothing was changed. Use [12] for package updates, or retry [13] later.")
            return

    if pkg != 'pacman':
        print(f"\n  {YELLOW}{BOLD}⚠  This is a MAJOR upgrade — not just package updates.{R}")
        print(f"  {DIM}It will move your entire OS to the next major version.{R}")
        print(f"  {DIM}• Can take 30–90 minutes{R}")
        print(f"  {DIM}• Requires a reboot when done{R}")
        print(f"  {DIM}• Close all other applications first{R}")
        print(f"  {DIM}• Keep your laptop plugged in{R}")
        print(f"  {DIM}• Do NOT interrupt once started{R}")
        if pkg == 'apt' and blob:
            for line in (blob or "").splitlines():
                if line.strip():
                    print(f"  {CYAN}{line.strip()}{R}")

        try:
            ch = input(f"\n  {BOLD}Continue? [y/n]:{R} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if ch not in ('y', 'yes'):
            return

    sudo_pw = None
    try:
        sudo_pw = get_or_cache_sudo_password()
    except KeyboardInterrupt:
        return

    if pkg == 'apt':
        has_release_upgrade = bool(shutil.which('do-release-upgrade'))

        # Step 1 — bring current packages fully up to date first
        print(f"\n  {CYAN}Step 1/3 — Updating current packages first (required before upgrade)…{R}")
        print(f"  {YELLOW}⚠  This may take 10–60 minutes. Please wait…{R}")
        run_cmd_live("sudo apt-get update -q", sudo_password=sudo_pw, timeout=120)
        run_cmd_live("sudo apt-get upgrade -y", sudo_password=sudo_pw, timeout=3600)
        run_cmd_live("sudo apt-get dist-upgrade -y", sudo_password=sudo_pw, timeout=3600)
        run_cmd_live("sudo apt-get autoremove -y", sudo_password=sudo_pw, timeout=300)

        # Step 2 — ensure the upgrade tool is installed
        print(f"\n  {CYAN}Step 2/3 — Ensuring upgrade tool is installed…{R}")
        run_cmd_live("sudo apt-get install -y update-manager-core", sudo_password=sudo_pw, timeout=120)

        if has_release_upgrade:
            # Re-check after package updates — a new release may still be absent.
            status2, blob2 = _probe_release_upgrade()
            if status2 == "current" or _no_new_release(blob2):
                print()
                _os_upgrade_report_current(os_str, probe_blob=blob2)
                return
            if status2 != "available":
                warn("Could not confirm a new Ubuntu release is available after updates.")
                info("Package updates finished. No OS upgrade was started.")
                return
            # Ubuntu: hand off to do-release-upgrade for a proper interactive upgrade
            print(f"\n  {CYAN}Step 3/3 — Starting Ubuntu release upgrade…{R}")
            print(f"  {DIM}TuxGenie will hand off to the Ubuntu upgrade tool.{R}")
            print(f"  {DIM}Follow the prompts in this terminal window.{R}\n")
            rc = os.system("sudo do-release-upgrade")
            if rc == 0:
                ok("OS upgrade complete! Please reboot your system.")
                print(f"\n  {BOLD}Run: {CYAN}sudo reboot{R}")
            elif rc in (1, 256):
                status3, blob3 = _probe_release_upgrade()
                if status3 == "current" or _no_new_release(blob3):
                    _os_upgrade_report_current(os_str, probe_blob=blob3)
                else:
                    warn(f"Upgrade finished with code {rc}. Review the output above for details.")
                    print(f"  {DIM}You can retry later with: sudo do-release-upgrade{R}")
            else:
                warn(f"Upgrade finished with code {rc}. Review the output above for details.")
                print(f"  {DIM}You can retry later with: sudo do-release-upgrade{R}")
        else:
            # Debian / non-Ubuntu: sources.list is already at new release after dist-upgrade
            print(f"\n  {CYAN}Step 3/3 — Applying full distribution upgrade…{R}")
            print(f"  {YELLOW}⚠  This may take 30–90 minutes. Please wait…{R}")
            run_cmd_live("sudo apt-get dist-upgrade -y", sudo_password=sudo_pw, timeout=7200)
            run_cmd_live("sudo apt-get autoremove -y --purge", sudo_password=sudo_pw, timeout=300)
            ok("Distribution upgrade complete! Please reboot your system.")
            print(f"\n  {BOLD}Run: {CYAN}sudo reboot{R}")

    elif pkg in ('dnf', 'yum'):
        rc2, ver_out, _ = run_cmd("rpm -E %fedora 2>/dev/null", timeout=5)
        try:
            current_ver = int(ver_out.strip())
            next_ver = current_ver + 1
            print(f"\n  {DIM}Fedora {current_ver} → Fedora {next_ver}{R}")
        except (ValueError, TypeError):
            current_ver, next_ver = None, None

        # Step 1 — update current system
        print(f"\n  {CYAN}Step 1/3 — Updating current packages…{R}")
        run_cmd_live(f"sudo {pkg} upgrade -y", sudo_password=sudo_pw, timeout=3600)

        # Step 2 — install upgrade plugin
        print(f"\n  {CYAN}Step 2/3 — Installing system-upgrade plugin…{R}")
        run_cmd_live(f"sudo {pkg} install -y dnf-plugin-system-upgrade", sudo_password=sudo_pw, timeout=300)

        if next_ver:
            # Step 3 — download new release packages
            print(f"\n  {CYAN}Step 3/3 — Downloading Fedora {next_ver} packages (2–4 GB)…{R}")
            print(f"  {YELLOW}⚠  This may take 30–60 minutes. Please wait…{R}")
            rc3, _, _ = run_cmd_live(
                f"sudo {pkg} system-upgrade download --releasever={next_ver} -y",
                sudo_password=sudo_pw, timeout=7200)
            if rc3 == 0:
                ok(f"Packages downloaded. System will reboot to apply the upgrade.")
                try:
                    ch2 = input(f"\n  {BOLD}Reboot now to complete upgrade? [y/n]:{R} ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    return
                if ch2 in ('y', 'yes'):
                    run_cmd_live(f"sudo {pkg} system-upgrade reboot", sudo_password=sudo_pw, timeout=30)
                else:
                    info(f"Run 'sudo {pkg} system-upgrade reboot' when ready.")
            else:
                warn("Download failed. Check your internet connection and try again.")
        else:
            warn("Could not determine current Fedora version. Try: sudo dnf system-upgrade download --releasever=<version> -y")

    elif pkg == 'pacman':
        print(f"\n  {DIM}Arch Linux is a rolling release — there is no version upgrade.{R}")
        print(f"  {DIM}Running a full system sync instead (pacman -Syu).{R}")
        try:
            ch3 = input(f"\n  {BOLD}Run full system upgrade? [y/n]:{R} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if ch3 in ('y', 'yes'):
            print(f"  {YELLOW}⚠  This may take a while. Please wait…{R}")
            run_cmd_live("sudo pacman -Syu --noconfirm", sudo_password=sudo_pw, timeout=3600)
            ok("System upgraded. A reboot is recommended.")

    else:
        sys_p = (BASE_SYS + f"""
The user wants to upgrade their OS to the latest major version.
Current OS: {os_str} · pkg: {pkg}

Provide safe, step-by-step commands to upgrade to the latest OS release.
RETURN ONLY VALID JSON.""")
        fix_engine(backend, sys_p,
                   [{"role": "user", "content": "Upgrade my OS to the latest version."}], slog)

# ── FEATURE 11: Script Generator ─────────────────────────────────────────────
def feat_script(backend, bctx, slog):
    hdr("Script Generator — Natural language → bash script")
    try:
        task = input(f"\n{BOLD}Describe what you want to automate:{R}\n{C('(e.g. back up /home to external drive every night)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not task: return

    sys_p = f"""You are TuxGenie, expert bash script writer.
The user describes a task. You write a complete, production-quality bash script.

Return JSON:
{{
  "analysis": "<what the script does>",
  "steps": [
    {{
      "description": "Save script to file",
      "command": "cat > ~/tuxgenie_script.sh << 'SCRIPT'\\n<full script here>\\nSCRIPT",
      "risk": "safe",
      "requires_root": false,
      "expected_output": "Script file created"
    }},
    {{
      "description": "Make it executable",
      "command": "chmod +x ~/tuxgenie_script.sh",
      "risk": "safe",
      "requires_root": false
    }}
  ],
  "success_check": "Run: bash ~/tuxgenie_script.sh",
  "resolved": false
}}

Script requirements:
- Add #!/bin/bash and set -euo pipefail
- Add comments explaining each section
- Handle errors gracefully
- Use variables for paths/settings at the top
- System: {bctx.get('os')} · pkg: {bctx.get('pkg_mgr')}
RETURN ONLY VALID JSON."""

    fix_engine(backend, sys_p, [{"role":"user","content":task}], slog)

# ── FEATURE 12: Cron Assistant ────────────────────────────────────────────────
def feat_cron(backend, bctx, slog):
    hdr("Cron Assistant — Schedule tasks easily")
    try:
        task = input(f"\n{BOLD}What should run, and when?{R}\n{C('(e.g. clean temp files every Sunday at 3am)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not task: return

    existing = _r("crontab -l 2>/dev/null")
    sys_p = f"""You are TuxGenie, cron expert.
User describes a scheduled task in plain English. Generate the cron entry and add it.

Return JSON with steps that:
1. Show the cron expression with an explanation (safe step, just echo)
2. Add it via 'crontab -l | {{ cat; echo "<entry>"; }} | crontab -'
3. Verify with 'crontab -l'

Existing crontab: {existing or '(empty)'}
System: {bctx.get('os')} · user: {bctx.get('user')}
RETURN ONLY VALID JSON."""

    fix_engine(backend, sys_p, [{"role":"user","content":task}], slog)

# ── FEATURE 13: Permission Doctor ────────────────────────────────────────────
def feat_perms(backend, bctx, slog):
    hdr("Permission Doctor — Fix permission issues")
    try:
        path = input(f"\n{BOLD}Which file/folder has permission issues? (path or description, or 'q' to go back):{R}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(path): return
    if not path: path = "my home directory"

    safe_path = shlex.quote(path)
    ls_out = _r(f"ls -la {safe_path} 2>/dev/null || ls -la $(dirname {safe_path}) 2>/dev/null")
    stat_out = _r(f"stat {safe_path} 2>/dev/null")
    ctx = {**bctx, "path":path, "ls_output":ls_out, "stat_output":stat_out,
           "current_user":_r("whoami"), "groups":_r("groups")}

    sys_p = BASE_SYS + """
Additional instructions for PERMISSION DOCTOR mode:
- Explain current permissions in plain English (who can read/write/execute).
- Identify what's wrong and why it causes the issue.
- Provide the minimal permission fix — avoid overly permissive settings.
- Explain the chmod/chown command syntax used.
- Warn if the path is system-critical.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":f"Fix permissions for: {path}"}], slog)

# ── FEATURE 14: Boot Analyser ─────────────────────────────────────────────────
def feat_boot(backend, bctx, slog):
    """Boot menu — Phase B: rescue after update, dual-boot, or AI speed-up."""
    hdr("Boot & Back — Rescue, dual-boot, or speed up")
    print(f"""
  {BOLD}What do you need?{R}
    {CYAN}{BOLD}1{R}  Broken after an update / bad kernel   {DIM}(safe rescue playbook){R}
    {CYAN}{BOLD}2{R}  Dual-boot / Windows missing / wrong clock
    {CYAN}{BOLD}3{R}  Speed up boot                         {DIM}(AI analysis){R}
""")
    try:
        choice = input(f"  {BOLD}Choose{R} [{C('1',GREEN,BOLD)}/{C('2',CYAN,BOLD)}/{C('3',DIM)}]: ").strip() or "1"
    except (EOFError, KeyboardInterrupt):
        return
    if choice == "2":
        _run_crisis_playbook("dualboot", backend, bctx, slog)
        return
    if choice != "3":
        _run_crisis_playbook("bad_update", backend, bctx, slog)
        return
    with Spinner("Analysing boot sequence…"):
        ctx = {**bctx, **boot_ctx()}
    ok("Boot data collected")
    sys_p = BASE_SYS + """
Additional instructions for BOOT ANALYSER mode:
- Identify the top slowest services and explain why they're slow.
- Suggest safe services to disable or delay.
- Look for failed units causing timeouts.
- Show potential boot time improvement in seconds.
- Never suggest disabling networking, display-manager, or critical boot services
  without a very clear warning.
""" + _sys_ctx_block(ctx)
    msg = "Analyse my boot time and help me make it faster."
    fix_engine(backend, sys_p, [{"role":"user","content":msg}], slog)

# ── FEATURE 15: Docker Helper ─────────────────────────────────────────────────
def feat_docker(backend, bctx, slog):
    hdr("Docker Helper — Container troubleshooting")
    with Spinner("Collecting Docker info…"):
        ctx = {**bctx, **docker_ctx()}
    ok("Docker info collected")
    if not ctx.get("docker_installed", True):
        warn("Docker is not installed.")
        try:
            install = input("  Install Docker? [y/n] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if install not in ("y","yes"): return
    try:
        problem = input(f"\n{BOLD}Describe the Docker problem (or Enter for general check):{R}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not problem:
        problem = "Check Docker health, clean unused images/containers, and fix any issues."

    sys_p = BASE_SYS + """
Additional instructions for DOCKER HELPER mode:
- Diagnose container failures, networking, volume mounts, resource limits.
- Suggest docker system prune commands with clear explanation of what gets deleted.
- For docker-compose issues, check the compose file and environment.
- Explain Docker networking concepts when relevant.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":problem}], slog)

# ── FEATURE 16: Config Backup / Snapshots (Phase C) ───────────────────────────
BACKUP_PATHS = [
    "/etc/ssh", "/etc/nginx", "/etc/apache2", "/etc/mysql",
    "/etc/postgresql", "/etc/fstab", "/etc/hosts", "/etc/hostname",
    "/etc/network", "/etc/NetworkManager", "/etc/crontab", "/etc/cron.d",
    "/etc/systemd/system", "/etc/ufw", "/etc/iptables",
    "/etc/sysctl.d", "/etc/default/grub",
    "~/.bashrc", "~/.zshrc", "~/.profile", "~/.ssh/config",
]
_SNAPSHOT_NAME_RE = re.compile(r"^tuxgenie_backup_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.tar\.gz$")


def _user_backup_dir() -> str:
    """Always the invoking user's snapshot dir (never /root/... under sudo)."""
    if os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        try:
            import pwd
            home = pwd.getpwnam(os.environ["SUDO_USER"]).pw_dir
            # Prefer the standard XDG data path; also accept the older
            # ~/.config/tuxgenie/data/backups used by earlier sudo re-execs.
            for candidate in (
                os.path.join(home, ".local", "share", "tuxgenie", "backups"),
                os.path.join(home, ".config", "tuxgenie", "data", "backups"),
            ):
                if os.path.isdir(candidate):
                    return candidate
            d = os.path.join(home, ".local", "share", "tuxgenie", "backups")
            os.makedirs(d, exist_ok=True)
            return d
        except Exception:
            pass
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    return BACKUPS_DIR


def _legacy_backup_dirs() -> list:
    """Extra dirs that may hold older snapshots (pre–Phase C path quirk)."""
    dirs = []
    home = os.path.expanduser("~")
    if os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        try:
            import pwd
            home = pwd.getpwnam(os.environ["SUDO_USER"]).pw_dir
        except Exception:
            pass
    for d in (
        os.path.join(home, ".local", "share", "tuxgenie", "backups"),
        os.path.join(home, ".config", "tuxgenie", "data", "backups"),
        BACKUPS_DIR,
    ):
        if d and os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    return dirs


def _list_config_snapshots() -> list:
    """Return [(filename, path, size_bytes, mtime), ...] newest first."""
    seen = set()
    rows = []
    for d in _legacy_backup_dirs():
        try:
            for name in os.listdir(d):
                if not (name.endswith(".tar.gz") and name.startswith("tuxgenie_backup_")):
                    continue
                path = os.path.realpath(os.path.join(d, name))
                if path in seen or not os.path.isfile(path):
                    continue
                seen.add(path)
                try:
                    st = os.stat(path)
                    rows.append((name, path, st.st_size, st.st_mtime))
                except OSError:
                    continue
        except OSError:
            continue
    rows.sort(key=lambda r: r[3], reverse=True)
    return rows


def _write_snapshot_manifest(archive: str, backed: list, skipped: list, bctx: dict) -> str:
    """Sidecar JSON next to the tarball — what was snapshotted and when."""
    meta = {
        "tuxgenie_version": __version__,
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "archive": os.path.basename(archive),
        "os": (bctx or {}).get("os", ""),
        "pkg_mgr": (bctx or {}).get("pkg_mgr", ""),
        "paths_backed_up": backed,
        "paths_skipped": skipped[:40],
    }
    manifest = archive + ".json"
    try:
        with open(manifest, "w") as f:
            json.dump(meta, f, indent=2)
        if os.geteuid() == 0 and os.environ.get("SUDO_USER"):
            try:
                import pwd
                pw = pwd.getpwnam(os.environ["SUDO_USER"])
                os.chown(manifest, pw.pw_uid, pw.pw_gid)
            except Exception:
                pass
    except Exception:
        return ""
    return manifest


def _create_config_snapshot(bctx=None, use_sudo_reexec=True) -> str:
    """Create a config snapshot tarball (+ manifest). Returns archive path or ''."""
    backup_dir = _user_backup_dir()

    # Many BACKUP_PATHS need root. Re-exec under sudo for a complete snapshot.
    if use_sudo_reexec and os.geteuid() != 0:
        try:
            warn("Most config files in /etc require root to read.")
            ans = input(f"  {BOLD}Re-run backup with sudo for a complete snapshot?{R} [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return ""
        if ans in ("", "y", "yes"):
            try:
                sudo_pw = get_or_cache_sudo_password()
            except KeyboardInterrupt:
                return ""
            if sudo_pw:
                py_file = os.path.abspath(__file__)
                cmd = [
                    "sudo", "-S", "-p", "",
                    sys.executable, py_file,
                    "--feature", "backup",
                ]
                try:
                    subprocess.run(cmd, input=sudo_pw + "\n", text=True)
                except Exception as e:
                    err(f"Sudo re-exec failed: {e}")
                return ""  # child process already printed the result
        warn("Continuing without sudo — protected paths will be skipped.")

    ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    section("Creating new snapshot")
    archive = os.path.join(backup_dir, f"tuxgenie_backup_{ts}.tar.gz")
    backed, skipped = [], []

    with tarfile.open(archive, "w:gz") as tar:
        for p in BACKUP_PATHS:
            expanded = os.path.expanduser(p)
            if os.path.exists(expanded):
                try:
                    tar.add(expanded, arcname=expanded.lstrip("/"), recursive=True)
                    backed.append(expanded)
                except Exception as e:
                    skipped.append(f"{expanded} ({e})")
            else:
                skipped.append(f"{expanded} (not found)")

    if os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        try:
            import pwd
            pw = pwd.getpwnam(os.environ["SUDO_USER"])
            os.chown(archive, pw.pw_uid, pw.pw_gid)
        except Exception:
            pass

    _write_snapshot_manifest(archive, backed, skipped, bctx or {})
    size_kb = os.path.getsize(archive) // 1024
    ok(f"Snapshot saved: {archive}  ({size_kb} KB)")
    section("Backed up")
    for b in backed:
        print(f"    {C('✓', GREEN)} {b}")
    if skipped:
        section("Skipped (not found on this system)")
        for s in skipped[:8]:
            print(f"    {C('·', DIM)} {s}")
    print(f"\n  {DIM}Restore from menu 16 / 17, or:{R}")
    print(f"  {CYAN}  sudo tar -xzf {archive} -C /{R}")
    return archive


def _restore_config_snapshot(archive_path: str) -> bool:
    """Restore a TuxGenie config snapshot with confirmation + sudo."""
    path = os.path.realpath(archive_path)
    name = os.path.basename(path)
    if not _SNAPSHOT_NAME_RE.match(name):
        err("Refusing to restore — filename is not a TuxGenie snapshot.")
        return False
    allowed = {os.path.realpath(p) for _, p, _, _ in _list_config_snapshots()}
    if path not in allowed or not os.path.isfile(path):
        err("Snapshot not found in your TuxGenie backups folder.")
        return False
    warn("This overwrites system/user config files from the snapshot.")
    print(f"  {DIM}Archive:{R} {path}")
    manifest = path + ".json"
    if os.path.isfile(manifest):
        try:
            meta = json.loads(open(manifest).read())
            print(f"  {DIM}Created:{R} {meta.get('created', '?')}  "
                  f"{DIM}paths:{R} {len(meta.get('paths_backed_up') or [])}")
        except Exception:
            pass
    try:
        ans = input(f"  {BOLD}Restore this snapshot now?{R} "
                    f"[{C('y', GREEN, BOLD)}=yes  {C('n', DIM)}=cancel]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if ans not in ("y", "yes"):
        info("Restore cancelled.")
        return False
    # Extract as root into /
    cmd = f"tar -xzf {shlex.quote(path)} -C /"
    try:
        sudo_pw = get_or_cache_sudo_password() if os.geteuid() != 0 else None
    except KeyboardInterrupt:
        return False
    if os.geteuid() != 0:
        cmd = "sudo " + cmd
    rc, _, err_out = run_cmd_live(cmd, sudo_password=sudo_pw, timeout=300)
    _restore_terminal()
    if rc == 0:
        ok("Snapshot restored. Log out/in if shell configs (bashrc) were changed.")
        _action_log_append(cmd, rc, "snapshot-restore")
        return True
    err(f"Restore failed (exit {rc}). {(err_out or '')[:200]}")
    return False


def feat_backup(backend, bctx, slog):
    """Phase C — create / list / restore real config snapshots (not tip-only)."""
    hdr("Config Snapshots — Backup & restore settings")
    # Direct create path when invoked via sudo --feature backup (child re-exec)
    if "--feature" in sys.argv and "backup" in sys.argv:
        _create_config_snapshot(bctx, use_sudo_reexec=False)
        return

    snaps = _list_config_snapshots()
    print(f"""
  {BOLD}What do you need?{R}
    {CYAN}{BOLD}1{R}  Create a new config snapshot   {DIM}(recommended before big changes){R}
    {CYAN}{BOLD}2{R}  Restore a previous snapshot
    {CYAN}{BOLD}3{R}  List snapshots only
""")
    if snaps:
        print(f"  {DIM}Latest:{R} {snaps[0][0]}  ({snaps[0][2] // 1024} KB)")
    try:
        choice = input(f"  {BOLD}Choose{R} [{C('1', GREEN, BOLD)}/{C('2', CYAN, BOLD)}/{C('3', DIM)}]: ").strip() or "1"
    except (EOFError, KeyboardInterrupt):
        return
    if choice == "3":
        if not snaps:
            warn("No snapshots yet. Choose 1 to create one.")
            return
        section("Your snapshots")
        for i, (name, path, size, _mt) in enumerate(snaps[:15], 1):
            print(f"  {CYAN}{i}.{R} {name}  {DIM}({size // 1024} KB){R}")
            print(f"      {DIM}{path}{R}")
        return
    if choice == "2":
        if not snaps:
            warn("No snapshots to restore. Create one first (option 1).")
            return
        section("Pick a snapshot to restore")
        for i, (name, _p, size, _mt) in enumerate(snaps[:10], 1):
            print(f"  {CYAN}[{i}]{R} {name}  {DIM}({size // 1024} KB){R}")
        try:
            sel = input(f"\n  {BOLD}Number{R} [1-{min(10, len(snaps))}]: ").strip()
            idx = int(sel) - 1
            if idx < 0 or idx >= min(10, len(snaps)):
                raise ValueError
        except (ValueError, EOFError, KeyboardInterrupt):
            warn("Invalid selection.")
            return
        _restore_config_snapshot(snaps[idx][1])
        return
    # Default: create
    if snaps:
        section("Existing snapshots")
        for name, _p, size, _mt in snaps[:5]:
            info(f"{name}  ({size // 1024} KB)")
    _create_config_snapshot(bctx)


# ── FEATURE 17: Hardware Info ─────────────────────────────────────────────────
def feat_hardware(backend, bctx, slog):
    hdr("Hardware Info — Full system report")
    with Spinner("Gathering hardware info…"):
        ctx = {**bctx, **hardware_ctx()}

    # ── Display directly — pure data, no AI needed ──
    section("CPU")
    for line in ctx.get('cpu','').splitlines()[:6]:
        if line.strip(): print(f"  {line}")

    section("Memory")
    for line in ctx.get('memory','').splitlines()[:4]:
        if line.strip(): print(f"  {line}")

    section("Storage")
    for line in ctx.get('disks','').splitlines()[:10]:
        if line.strip(): print(f"  {line}")

    section("Graphics")
    for line in ctx.get('gpu','').splitlines()[:6]:
        if line.strip(): print(f"  {line}")

    section("Network Interfaces")
    for line in ctx.get('network','').splitlines()[:8]:
        if line.strip(): print(f"  {line}")

    section("USB Devices")
    for line in ctx.get('usb','').splitlines()[:8]:
        if line.strip(): print(f"  {line}")

    ok("Hardware report complete. Ask TuxGenie if you need help with any device.")

# ── FEATURE 18: SSH Setup Wizard ─────────────────────────────────────────────
def feat_ssh(backend, bctx, slog):
    hdr("SSH Setup Wizard — Secure remote access")
    ssh_ctx = {
        **bctx,
        "sshd_config":   _r("cat /etc/ssh/sshd_config 2>/dev/null"),
        "ssh_keys":      _r("ls -la ~/.ssh/ 2>/dev/null"),
        "sshd_running":  _r("systemctl is-active sshd 2>/dev/null || systemctl is-active ssh 2>/dev/null"),
        "authorized":    _r("cat ~/.ssh/authorized_keys 2>/dev/null | head -5"),
    }
    try:
        goal = input(f"\n{BOLD}What do you need?{R} {C('(e.g. passwordless login, harden SSH, generate keys, fix connection)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not goal: goal = "Set up SSH securely with key-based auth and harden the config."

    sys_p = BASE_SYS + """
Additional instructions for SSH SETUP WIZARD mode:
- Guide through SSH key generation, copying, and sshd_config hardening.
- Always back up sshd_config before modifying.
- Recommend: disable PasswordAuthentication, disable root login, use non-default port.
- Explain each hardening option in plain language.
- IMPORTANT: always test with 'sshd -t' before restarting SSH to avoid lockout.
""" + _sys_ctx_block(ssh_ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":goal}], slog)

# ── FEATURE 19: Process Inspector ────────────────────────────────────────────
def feat_processes(backend, bctx, slog):
    hdr("Process Inspector — Running programs")
    with Spinner("Collecting process data…"):
        top_cpu = _r("ps aux --sort=-%cpu | head -16")
        top_mem = _r("ps aux --sort=-%mem | head -16")
        load    = _r("cat /proc/loadavg")
        zombies = _r("ps aux | awk '$8==\"Z\"' | wc -l").strip()

    section("Load Average")
    print(f"  {load}")

    section("Top by CPU")
    for line in top_cpu.splitlines()[:12]:
        if line.strip(): print(f"  {DIM}{line}{R}")

    section("Top by Memory")
    for line in top_mem.splitlines()[:12]:
        if line.strip(): print(f"  {DIM}{line}{R}")

    if zombies and zombies != '0':
        print(f"\n  {YELLOW}⚠  {zombies} zombie process(es) detected{R}")

    # Only call AI if user has a specific problem to solve
    try:
        problem = input(f"\n  {BOLD}Any specific issue? (Enter to finish):{R} ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not problem:
        return

    ps_ctx = {**bctx, "top_cpu": top_cpu, "top_mem": top_mem,
              "load_avg": load, "zombies": zombies}
    sys_p = BASE_SYS + """
Additional instructions for PROCESS INSPECTOR mode:
- Identify which process is the problem and WHY it's misbehaving.
- Suggest: nice/renice, kill signals (SIGTERM before SIGKILL).
- For memory leaks: identify the process and suggest restart/update.
""" + _sys_ctx_block(ps_ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":problem}], slog)

# ── FEATURE 20: Session Rollback ─────────────────────────────────────────────
def _session_cmds_succeeded(cmds: list) -> list:
    """Commands that ran successfully — accept returncode or rc; include
    legacy agentic entries that omitted rc (treated as candidates)."""
    out = []
    for c in cmds or []:
        if c.get("skipped"):
            continue
        cmd = (c.get("command") or c.get("cmd") or "").strip()
        if not cmd:
            continue
        rc = c.get("returncode", c.get("rc", None))
        if rc is None or rc == 0:
            out.append({"command": cmd, "returncode": 0 if rc is None else rc,
                        "source": c.get("source", "")})
    return out


def _deterministic_undo_cmd(cmd: str, pkg_mgr: str = "apt") -> str:
    """Return a safe reverse command for well-known patterns, or ''."""
    c = (cmd or "").strip()
    if not c or is_dangerous(c):
        return ""
    # Package install → remove (distro-aware)
    m = re.match(
        r"^(?:sudo\s+)?(?:apt-get|apt)\s+install\s+(?:-[yY]\s+)*(?:--[^\s]+\s+)*(.+)$",
        c,
    )
    if m and pkg_mgr in ("apt", "apt-get", ""):
        pkgs = " ".join(t for t in m.group(1).split() if not t.startswith("-"))
        if pkgs and re.match(r"^[\w.+/:~= -]+$", pkgs):
            return f"sudo apt-get remove -y {pkgs}"
    m = re.match(r"^(?:sudo\s+)?dnf\s+install\s+(?:-[yY]\s+)*(.+)$", c)
    if m and pkg_mgr == "dnf":
        pkgs = " ".join(t for t in m.group(1).split() if not t.startswith("-"))
        if pkgs:
            return f"sudo dnf remove -y {pkgs}"
    m = re.match(r"^(?:sudo\s+)?pacman\s+-S\s+(?:--noconfirm\s+)*(.+)$", c)
    if m and pkg_mgr == "pacman":
        pkgs = " ".join(t for t in m.group(1).split() if not t.startswith("-"))
        if pkgs:
            return f"sudo pacman -R --noconfirm {pkgs}"
    # systemctl enable --now / start / disable
    m = re.match(r"^(?:sudo\s+)?systemctl\s+enable\s+--now\s+([\w.@:-]+)\s*$", c)
    if m:
        return f"sudo systemctl disable --now {m.group(1)}"
    m = re.match(r"^(?:sudo\s+)?systemctl\s+start\s+([\w.@:-]+)\s*$", c)
    if m:
        return f"sudo systemctl stop {m.group(1)}"
    m = re.match(r"^(?:sudo\s+)?systemctl\s+disable\s+--now\s+"
                 r"NetworkManager-wait-online\.service\s*$", c)
    if m:
        return "sudo systemctl enable --now NetworkManager-wait-online.service"
    # TuxGenie swappiness tweak
    if "99-tuxgenie-swappiness.conf" in c:
        return ("sudo rm -f /etc/sysctl.d/99-tuxgenie-swappiness.conf && "
                "sudo sysctl --system")
    # nmcli wifi radio
    if re.search(r"\bnmcli\s+radio\s+wifi\s+on\b", c):
        return "nmcli radio wifi off"
    # usermod -aG audio USER  (cannot safely reverse without knowing prior groups)
    # rfkill unblock — reversing would soft-block wifi; skip
    return ""


def _build_deterministic_undo_plan(ran: list, bctx: dict) -> list:
    """[(desc, undo_cmd, risk, reason), ...] for commands we can reverse locally."""
    pm = (bctx or {}).get("pkg_mgr") or "apt"
    plan = []
    for entry in reversed(ran):  # undo newest first
        cmd = entry.get("command") or ""
        undo = _deterministic_undo_cmd(cmd, pm)
        if not undo or is_dangerous(undo):
            continue
        plan.append((
            f"Undo: {cmd[:60]}",
            undo,
            "moderate",
            f"Reverses a known-safe pattern from your session history.",
        ))
    return plan


def feat_rollback(backend, bctx, current_slog):
    """Phase C — restore a config snapshot and/or undo session commands
    deterministically first; AI only as an optional deep pass."""
    hdr("Undo / Rollback — Restore snapshots or reverse changes")
    snaps = _list_config_snapshots()
    print(f"""
  {BOLD}What do you need?{R}
    {CYAN}{BOLD}1{R}  Restore a config snapshot     {DIM}(real file restore — safest){R}
    {CYAN}{BOLD}2{R}  Undo commands from a session  {DIM}(deterministic first, AI optional){R}
""")
    if snaps:
        print(f"  {DIM}Latest snapshot:{R} {snaps[0][0]}")
    try:
        mode = input(f"  {BOLD}Choose{R} [{C('1', GREEN, BOLD)}/{C('2', CYAN, BOLD)} "
                     f"/ {C('q', DIM)}=back]: ").strip() or "1"
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(mode):
        info("Back to menu.")
        return

    if mode != "2":
        if not snaps:
            warn("No config snapshots yet. Create one from menu 16 first.")
            try:
                ans = input(f"  {BOLD}Create a snapshot now?{R} [Y/n/q]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return
            if _is_back(ans):
                info("Back to menu.")
                return
            if ans in ("", "y", "yes"):
                _create_config_snapshot(bctx)
            return
        section("Pick a snapshot to restore")
        for i, (name, _p, size, _mt) in enumerate(snaps[:10], 1):
            print(f"  {CYAN}[{i}]{R} {name}  {DIM}({size // 1024} KB){R}")
        try:
            sel = input(f"\n  {BOLD}Number{R} [1-{min(10, len(snaps))}, q=back]: ").strip()
            if _is_back(sel):
                info("Back to menu.")
                return
            idx = int(sel) - 1
            if idx < 0 or idx >= min(10, len(snaps)):
                raise ValueError
        except (ValueError, EOFError, KeyboardInterrupt):
            warn("Invalid selection.")
            return
        _restore_config_snapshot(snaps[idx][1])
        return

    # ── Session / action-log undo ────────────────────────────────────────────
    session_files = sorted([
        f for f in os.listdir(SESSIONS_DIR) if f.endswith(".json")
    ], reverse=True)

    options = []
    if current_slog:
        options.append(("current session", current_slog))
    # Recent action log as a synthetic session
    actions = _action_log_recent(40)
    if actions:
        synth = [{"command": a.get("cmd", ""), "rc": a.get("rc"),
                  "source": a.get("src", "action-log")} for a in actions]
        options.append(("recent action log", synth))
    for sf in session_files[:5]:
        path = os.path.join(SESSIONS_DIR, sf)
        try:
            data = json.loads(open(path).read())
            cmds = data.get("commands", [])
            if cmds:
                options.append((sf.replace(".json", ""), cmds))
        except Exception:
            pass

    if not options:
        warn("No recorded sessions found. Tip: restore a config snapshot (option 1) instead.")
        return

    section("Available sessions")
    for i, (name, cmds) in enumerate(options, 1):
        run_count = len(_session_cmds_succeeded(cmds))
        info(f"[{i}] {name}  ({run_count} undoable candidates)")

    try:
        ch = input(f"\n{BOLD}Select session to roll back [1-{len(options)}, q=back]:{R} ").strip()
        if _is_back(ch):
            info("Back to menu.")
            return
        idx = int(ch) - 1
        if idx < 0 or idx >= len(options):
            raise ValueError
    except (ValueError, EOFError, KeyboardInterrupt):
        warn("Invalid selection.")
        return

    name, cmds = options[idx]
    ran = _session_cmds_succeeded(cmds)
    if not ran:
        warn("No successfully executed commands to undo.")
        return

    section("Commands to undo")
    for c in ran[:30]:
        print(f"    {C('$', CYAN)} {c['command'][:90]}")

    plan = _build_deterministic_undo_plan(ran, bctx or {})
    applied = 0
    if plan:
        print(f"\n  {CYAN}{BOLD}Safe automatic undo steps{R}  "
              f"{DIM}({len(plan)} — each shown before it runs){R}\n")
        applied, aborted, _early = _apply_approved_plan(plan, current_slog, source="rollback")
        if aborted:
            info("Stopped. Remaining undo steps were not sent to AI.")
            return
        if applied:
            ok(f"Applied {applied} undo step(s).")
    else:
        info("No automatic undo patterns matched these commands.")

    leftover = [c for c in ran
                if not _deterministic_undo_cmd(c.get("command", ""),
                                               (bctx or {}).get("pkg_mgr") or "apt")]
    if not leftover:
        info("Done — nothing left that needs AI for this session.")
        return
    try:
        deeper = input(f"\n  {BOLD}Ask AI to undo the remaining {len(leftover)} command(s)?{R} "
                       f"[{C('y', GREEN, BOLD)}=yes  {C('n', DIM)}=no  "
                       f"{C('q', DIM)}=back]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        deeper = "n"
    if _is_back(deeper) or deeper not in ("y", "yes"):
        return

    sys_p = f"""You are TuxGenie. The user wants to UNDO the following commands that were run on their Linux system.
Generate undo/rollback steps for each command where possible.
Explain clearly when a command cannot be undone (e.g. deleted files, already removed packages).
Prefer safe, reversible steps. Do NOT invent destructive cleanup.

Commands that were run:
{json.dumps(leftover, indent=2)}

System: {json.dumps(bctx, indent=2)}

Return the standard JSON fix plan with rollback steps.
RETURN ONLY VALID JSON."""

    fix_engine(backend, sys_p,
               [{"role": "user", "content": "Undo the remaining changes from my session."}],
               current_slog)

# ── FEATURE 21: Git Helper ───────────────────────────────────────────────────
def feat_git(backend, bctx, slog):
    hdr("Git Helper — Understand and fix Git problems")
    if not _r("command -v git"):
        warn("Git is not installed.")
        try:
            inst = input("  Install git now? [y/n] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if inst not in ("y", "yes"):
            return

    git_ctx = {
        **bctx,
        "git_version":  _r("git --version 2>/dev/null"),
        "git_status":   _r("git status 2>/dev/null"),
        "git_log":      _r("git log --oneline -10 2>/dev/null"),
        "git_branches": _r("git branch -a 2>/dev/null"),
        "git_remotes":  _r("git remote -v 2>/dev/null"),
        "git_diff":     _r("git diff --stat 2>/dev/null"),
        "git_stash":    _r("git stash list 2>/dev/null"),
        "git_config":   _r("git config --list --local 2>/dev/null"),
    }
    try:
        problem = input(
            f"\n{BOLD}What do you need help with?{R} "
            f"{C('(e.g. fix merge conflict, undo last commit, explain this diff, push rejected)',DIM)}\n> "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not problem:
        problem = "Give me an overview of my repo status and suggest any actions needed."

    sys_p = BASE_SYS + """
Additional instructions for GIT HELPER mode:
- Explain Git concepts in plain language — avoid jargon without explanation.
- For merge conflicts: show how to resolve each conflicted file step by step.
- For undoing changes: always explain what will be LOST before running destructive commands.
- Suggest commit message best practices when relevant.
- Never force-push to main/master without a very explicit warning.
- Use 'git diff', 'git log', 'git status' as safe diagnostic first steps.
""" + _sys_ctx_block(git_ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":problem}], slog)

# ── FEATURE 24: Bluetooth Fix ────────────────────────────────────────────────
def feat_bluetooth(backend, bctx, slog):
    """Bluetooth — rfkill / service playbook. AI takes over if still blocked."""
    _run_local_playbook(
        "Bluetooth Fix — Fix pairing & connection problems",
        _bluetooth_playbook_collect,
        _bluetooth_show_report,
        _bluetooth_build_plan,
        backend, bctx, slog,
        source="bluetooth",
        ai_prompt="Fix remaining Bluetooth pairing or firmware issues. Prefer rfkill, bluetoothctl, and service restarts.",
        leftover=_leftover_bluetooth,
    )

# ── FEATURE 25: Printer Setup ─────────────────────────────────────────────────
def feat_printer(backend, bctx, slog):
    """CUPS — local start/install playbook. AI takes over if CUPS is still down."""
    _run_local_playbook(
        "Printer Setup — Install and fix printers",
        _printer_playbook_collect,
        _printer_show_report,
        _printer_build_plan,
        backend, bctx, slog,
        source="printer",
        ai_prompt="Help set up or fix the printer. Prefer CUPS and vendor packages (hplip for HP).",
        leftover=_leftover_printer,
    )

# ── FEATURE 26: Webcam Fix ────────────────────────────────────────────────────
def feat_webcam(backend, bctx, slog):
    """Webcam — load uvcvideo if missing. AI takes over if still no camera."""
    _run_local_playbook(
        "Webcam Fix — Fix camera for video calls",
        _webcam_playbook_collect,
        _webcam_show_report,
        _webcam_build_plan,
        backend, bctx, slog,
        source="webcam",
        ai_prompt="Fix remaining webcam issues. Check browser permissions before changing drivers.",
        leftover=_leftover_webcam,
    )

def feat_appswitch(backend, bctx, slog):
    hdr("App Finder — Find Linux alternatives to Windows/Mac apps")
    try:
        app = input(f"\n{BOLD}What app or software are you looking for?{R}\n"
                    f"{C('(e.g. Photoshop, Microsoft Word, After Effects, iTunes, Notepad++)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not app or _is_back(app):
        return
    sys_p = BASE_SYS + """
Additional instructions for APP FINDER mode:
- The user is switching from Windows or Mac and needs Linux equivalents.
- For each recommendation: explain what it is, how similar it is to the original, and how to install it.
- Recommend FREE and open source options first, then mention any paid options if much better.
- Be honest about gaps — if Linux doesn't have a perfect equivalent, say so clearly and suggest the best alternative.
- For creative apps (Photoshop, Premiere, etc.): recommend GIMP, Inkscape, Kdenlive etc. but acknowledge the learning curve honestly.
- For Office apps: LibreOffice is usually the answer — explain it handles .docx/.xlsx files.
- For gaming: mention Steam, Proton compatibility, and Lutris where relevant.
- For proprietary apps with no Linux version: mention browser-based alternatives or running via Wine/Bottles.
- After recommending, provide the install command for the top recommendation automatically as the first step.
- Keep a positive, encouraging tone — Linux has great software, just sometimes different names.
""" + _sys_ctx_block(bctx)
    fix_engine(backend, sys_p, [{"role": "user", "content":
        f"I used to use '{app}' on Windows/Mac. What should I use on Linux? "
        f"Please recommend the best alternatives and help me install the top one."}], slog)

# ── FEATURE 28: Battery & Power Management ────────────────────────────────────
def feat_battery(backend, bctx, slog):
    """Laptop power — TLP / power-saver. Optional tweaks; no auto-AI."""
    _run_local_playbook(
        "Battery & Power — Improve battery life & power settings",
        _battery_playbook_collect,
        _battery_show_report,
        _battery_build_plan,
        backend, bctx, slog,
        source="battery",
        ai_prompt="Improve remaining battery or heat issues. Prefer TLP and power-saver. Do not change BIOS.",
        leftover=_leftover_never,
    )

def feat_gaming_setup(backend, bctx, slog):
    hdr("Gaming Setup — Get your PC ready to game on Linux")
    with Spinner("Checking your graphics & gaming readiness…"):
        ctx = {**bctx, **_parallel_ctx({
            "gpu":          "lspci | grep -iE 'vga|3d|display'",
            "gl_renderer":  "glxinfo 2>/dev/null | grep -i 'opengl renderer' | head -1",
            "gl_version":   "glxinfo 2>/dev/null | grep -i 'opengl version' | head -1",
            "vulkan":       "vulkaninfo --summary 2>/dev/null | grep -iE 'deviceName|driverName|apiVersion' | head -8",
            "nvidia":       "nvidia-smi --query-gpu=name,driver_version --format=csv,noheader 2>/dev/null",
            "steam":        "command -v steam >/dev/null && echo installed || echo missing",
            "gamemode":     "command -v gamemoded >/dev/null && echo installed || echo missing",
            "mangohud":     "command -v mangohud >/dev/null && echo installed || echo missing",
            "gamescope":    "command -v gamescope >/dev/null && echo installed || echo missing",
            "flatpak":      "command -v flatpak >/dev/null && (flatpak remotes 2>/dev/null | grep -qi flathub && echo 'flatpak+flathub' || echo 'flatpak-no-flathub') || echo 'no-flatpak'",
            "controllers":  "ls /dev/input/js* 2>/dev/null; lsusb | grep -iE 'controller|gamepad|xbox|playstation|sony|8bitdo|nintendo|logitech' | head -5",
            "multilib":     "dpkg --print-foreign-architectures 2>/dev/null; grep -h '^\\[multilib\\]' /etc/pacman.conf 2>/dev/null",
            "cpu_governor": "cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null",
            "mem":          "free -h | awk '/Mem:/{print $2}'",
            "kernel":       "uname -r",
        })}
    try:
        want = input(f"\n{BOLD}What do you want to set up? (Enter = full game-ready setup · 'q' = back):{R}\n"
                     f"{C('(e.g. install Steam, enable Proton, fix my GPU drivers, set up my controller)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not want:
        want = "Get this machine fully ready for gaming on Linux."
    sys_p = BASE_SYS + """
Additional instructions for GAMING SETUP mode:
- Goal: make the machine game-ready. Detect the GPU vendor from the context and act accordingly:
  * NVIDIA → install the proprietary driver for this distro (e.g. nvidia-driver / nvidia on the distro's recommended channel) and the 32-bit libs; explain a reboot is needed.
  * AMD / Intel → the open Mesa stack is best; ensure Mesa + Vulkan (mesa-vulkan-drivers / vulkan-radeon / vulkan-intel) and the 32-bit variants are installed.
- Enable 32-bit support where the distro needs it (dpkg --add-architecture i386 on Debian/Ubuntu; the [multilib] repo on Arch) — many games and Proton need it.
- Install Steam. Explain that Steam Play / Proton is enabled inside Steam: Settings → Compatibility → "Enable Steam Play for all other titles" — this is a GUI toggle the user does once (you cannot flip it from the terminal), so guide them clearly.
- Install performance helpers: GameMode (gamemode) and MangoHud (mangohud, the FPS/temperature overlay). Mention gamescope for a gaming session/upscaling on Wayland if relevant.
- Controllers usually work out of the box via the kernel. For Xbox controllers over Bluetooth, xpadneo improves support — offer it. For 8BitDo/PlayStation, note they generally work; suggest testing with an evtest/jstest.
- Point the user to Heroic (Epic/GOG), Lutris, and Bottles for non-Steam games (they're in the app catalog [77] under Gaming), and to protondb.com to check how a specific game runs.
- For free/open-source games, mention they can install titles like SuperTuxKart, 0 A.D., or Veloren from the app catalog [77].
- Prefer the distro's package manager; use Flathub for GUI tools when that's the cleanest path. Keep each step explained in plain language — many gamers are new to Linux.
- Do NOT attempt to download or install pirated games, ROMs, or commercial titles directly; those come from stores the user owns.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 32: New to Linux — First-Day Setup ───────────────────────────────
def feat_newbie_setup(backend, bctx, slog):
    hdr("New to Linux — First-Day Setup")
    print(f"  {DIM}Just switched from Windows or Mac? Let's get your PC set up with the")
    print(f"  {DIM}everyday essentials — apps, media playback, drivers and updates.{R}")
    with Spinner("Looking at what's already set up…"):
        ctx = {**bctx, **_parallel_ctx({
            "browser":      "for b in firefox google-chrome chromium brave-browser vivaldi; do command -v $b >/dev/null && echo $b; done",
            "office":       "for a in libreoffice onlyoffice-desktopeditors; do command -v $a >/dev/null && echo $a; done",
            "codecs":       "dpkg -l ubuntu-restricted-extras 2>/dev/null | grep -q '^ii' && echo 'codecs installed' || echo 'codecs missing'",
            "flatpak":      "command -v flatpak >/dev/null && (flatpak remotes 2>/dev/null | grep -qi flathub && echo 'flatpak+flathub' || echo 'flatpak-no-flathub') || echo 'no-flatpak'",
            "gpu":          "lspci | grep -iE 'vga|3d|display'",
            "media_player": "for m in vlc mpv; do command -v $m >/dev/null && echo $m; done",
            "updates_due":  "apt-get -s upgrade 2>/dev/null | grep -c '^Inst' || echo 0",
            "desktop":      "echo ${XDG_CURRENT_DESKTOP:-unknown}",
        })}
    try:
        want = input(f"\n{BOLD}What would you like to set up? (Enter = full first-day setup · 'q' = back):{R}\n"
                     f"{C('(e.g. install a browser + office, enable video playback, get the basics)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(want):
        return
    if not want:
        want = "I just switched to Linux — set this machine up with the everyday essentials."
    sys_p = BASE_SYS + """
Additional instructions for NEW-TO-LINUX FIRST-DAY SETUP mode:
- The user likely just switched from Windows/macOS. Be extra friendly and explain each step in plain language. Never assume prior Linux knowledge.
- Goal: a comfortable everyday desktop. Cover, based on what the context shows is missing:
  * System updates first (refresh package lists and apply pending updates).
  * A web browser if none is installed (Firefox is usually preinstalled; offer Chrome/Brave if they want one).
  * Media playback / codecs so videos and MP3s just work (e.g. ubuntu-restricted-extras on Ubuntu/Debian, or the distro equivalent; VLC or mpv as a player).
  * An office suite (LibreOffice is often preinstalled; mention OnlyOffice for the best MS Office compatibility).
  * Flatpak + Flathub enabled, since it's the easiest way for a beginner to get more apps later.
  * A quick driver check (offer the Missing Drivers flow if the GPU or WiFi needs proprietary drivers).
- Point them to the App Catalog [77] for one-tap installs and to 'Find Linux App' [14] for replacements of Windows/Mac software they miss.
- Keep it to the essentials — do NOT overwhelm a first-day user with dozens of installs. Ask what they mainly do (browsing, office, media) if unsure.
- Prefer the distro's package manager; use Flathub for GUI apps when that's cleanest.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 33: Developer Setup ──────────────────────────────────────────────
def feat_dev_setup(backend, bctx, slog):
    hdr("Developer Setup — Tools & languages, configured for you")
    with Spinner("Checking your current dev environment…"):
        ctx = {**bctx, **_parallel_ctx({
            "python":  "python3 --version 2>/dev/null; pip3 --version 2>/dev/null | head -1",
            "node":    "node --version 2>/dev/null; npm --version 2>/dev/null",
            "go":      "go version 2>/dev/null",
            "rust":    "rustc --version 2>/dev/null",
            "gcc":     "gcc --version 2>/dev/null | head -1",
            "java":    "java -version 2>&1 | head -1",
            "docker":  "command -v docker >/dev/null && (docker --version; groups | grep -qw docker && echo 'in docker group' || echo 'NOT in docker group') || echo 'no docker'",
            "git":     "git --version 2>/dev/null; echo name=$(git config --global user.name 2>/dev/null); echo email=$(git config --global user.email 2>/dev/null)",
            "editor":  "for e in code codium subl nvim vim; do command -v $e >/dev/null && echo $e; done",
            "shell":   "echo $SHELL; command -v zsh >/dev/null && echo 'zsh available'",
            "ssh_key": "ls ~/.ssh/id_*.pub 2>/dev/null || echo 'no ssh key'",
        })}
    try:
        want = input(f"\n{BOLD}What do you want to set up? (Enter = general dev setup · 'q' = back):{R}\n"
                     f"{C('(e.g. Python + VS Code, Node & Docker, set up git and an SSH key, install Rust)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(want):
        return
    if not want:
        want = "Set this machine up as a general-purpose development environment."
    sys_p = BASE_SYS + """
Additional instructions for DEVELOPER SETUP mode:
- Help the user build a working dev environment. Ask which languages/stack they want if they didn't say (Python, Node.js, Go, Rust, Java, C/C++, Docker).
- Install toolchains the cleanest way for the distro:
  * Base build tools (build-essential / base-devel), git, curl.
  * Python: python3, pip, venv; mention pipx for CLI tools. Only suggest pyenv if they need multiple versions.
  * Node.js: prefer the distro package, or nvm if they need multiple versions.
  * Rust: rustup. Go: the distro package or official tarball. Java: the distro OpenJDK.
- Editor: offer VS Code (or VSCodium, the telemetry-free build) if no editor is installed.
- git identity: if user.name / user.email are unset (see context), ASK for their name and email, then run the 'git config --global' commands.
- SSH key: if there's no key (see context), offer to generate an ed25519 key with ssh-keygen, then DISPLAY the public key so they can add it to GitHub/GitLab. NEVER display or copy the private key.
- Docker: if installed but the user is NOT in the docker group, offer 'sudo usermod -aG docker $USER' and explain they must log out/in. If not installed, install Docker Engine the distro-recommended way.
- Shell niceties (optional, ask first): zsh + a prompt like starship. Don't force it.
- Explain the 'why' of each step — developers appreciate it. Prefer the package manager; avoid piping curl|sh unless it's the official documented installer (e.g. rustup), and say so.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 34: Creator / Streaming Setup ────────────────────────────────────
def feat_creator_setup(backend, bctx, slog):
    hdr("Creator & Streaming Setup — Record, edit and go live")
    with Spinner("Checking your audio, video & capture setup…"):
        ctx = {**bctx, **_parallel_ctx({
            "obs":        "command -v obs >/dev/null && echo installed || (flatpak list 2>/dev/null | grep -qi obsproject && echo 'installed (flatpak)' || echo missing)",
            "editors":    "for a in kdenlive shotcut openshot flowblade; do command -v $a >/dev/null && echo $a; done",
            "audio_apps": "for a in audacity ardour; do command -v $a >/dev/null && echo $a; done",
            "audio_srv":  "pactl info 2>/dev/null | grep -i 'server name' | head -1",
            "v4l2loop":   "lsmod | grep -q v4l2loopback && echo 'virtual camera ready' || echo 'no v4l2loopback'",
            "webcam":     "ls /dev/video* 2>/dev/null; v4l2-ctl --list-devices 2>/dev/null | head -8",
            "mics":       "pactl list sources short 2>/dev/null | head -6",
            "gpu":        "lspci | grep -iE 'vga|3d|display'; command -v vainfo >/dev/null && vainfo 2>/dev/null | grep -i 'VAProfile' | head -3",
        })}
    try:
        want = input(f"\n{BOLD}What are you setting up? (Enter = full creator setup · 'q' = back):{R}\n"
                     f"{C('(e.g. set up OBS for streaming, install a video editor, get my virtual camera working)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(want):
        return
    if not want:
        want = "Set this machine up for content creation and live streaming."
    sys_p = BASE_SYS + """
Additional instructions for CREATOR / STREAMING SETUP mode:
- Help the user record, edit and stream. Ask their focus if unclear (live streaming, video editing, podcast/audio).
- Core apps: OBS Studio (streaming/recording), a video editor (Kdenlive is the best free default; Shotcut/OpenShot as alternatives), Audacity for audio, and GIMP/Krita/Inkscape for thumbnails/graphics (catalog [77]).
- Virtual camera: if v4l2loopback is missing (see context), install it (the dkms package) so OBS's Virtual Camera and video-call apps work. Explain OBS 'Start Virtual Camera'.
- Audio routing: most modern distros use PipeWire. For routing mic/desktop/app audio, offer qpwgraph or Helvum (patch-bay GUIs); mention Carla for advanced setups. Explain the concept simply.
- Hardware encoding: detect the GPU. NVIDIA → suggest NVENC in OBS; AMD/Intel → suggest VAAPI (ensure the VAAPI drivers are present). This offloads encoding from the CPU.
- Webcam/mic: help confirm the camera (/dev/video*) and microphone are detected and selected.
- Prefer the distro package manager or Flathub. Explain steps plainly — many creators are not sysadmins.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 35: Privacy & Security Setup ─────────────────────────────────────
def feat_privacy_setup(backend, bctx, slog):
    hdr("Privacy & Security Setup — Lock down your PC")
    with Spinner("Checking your current privacy & security posture…"):
        ctx = {**bctx, **_parallel_ctx({
            "firewall":   "command -v ufw >/dev/null && ufw status 2>/dev/null | head -1 || echo 'ufw not installed'",
            "pwd_mgr":    "for a in keepassxc bitwarden bitwarden-desktop; do command -v $a >/dev/null && echo $a; done",
            "vpn":        "for a in wg wireguard-tools protonvpn-app mullvad openvpn; do command -v $a >/dev/null && echo $a; done",
            "tor":        "command -v torbrowser-launcher >/dev/null && echo 'tor launcher'; command -v tor >/dev/null && echo 'tor daemon'",
            "signal":     "command -v signal-desktop >/dev/null && echo installed || echo missing",
            "encryption": "lsblk -o NAME,FSTYPE 2>/dev/null | grep -qi crypto_LUKS && echo 'LUKS disk encryption detected' || echo 'no LUKS encryption detected'",
            "dns":        "resolvectl status 2>/dev/null | grep -iE 'Current DNS|DNSOverTLS' | head -4 || (grep -i nameserver /etc/resolv.conf 2>/dev/null | head -3)",
            "open_ports": "ss -tuln 2>/dev/null | grep LISTEN | head -10",
            "ssh":        "systemctl is-active ssh 2>/dev/null || systemctl is-active sshd 2>/dev/null || echo 'ssh inactive'",
        })}
    try:
        want = input(f"\n{BOLD}What would you like to harden? (Enter = full privacy setup · 'q' = back):{R}\n"
                     f"{C('(e.g. set up a firewall, install a password manager + Signal, turn on a VPN)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(want):
        return
    if not want:
        want = "Set this machine up for good everyday privacy and security."
    sys_p = BASE_SYS + """
Additional instructions for PRIVACY & SECURITY SETUP mode:
- Help the user improve everyday privacy and security WITHOUT breaking their system or locking themselves out. Explain the tradeoff of every change in plain language.
- Password manager: offer KeePassXC (local) or Bitwarden (sync). Recommend this as step one.
- Private messaging / browsing: offer Signal, Tor Browser (torbrowser-launcher), and a privacy browser (Brave, or hardened Firefox) from catalog [77].
- VPN: offer WireGuard, or an app like Proton VPN / Mullvad. Explain a VPN hides traffic from the local network/ISP but is not total anonymity.
- Firewall: if ufw is installed but inactive, offer a sensible default — 'sudo ufw default deny incoming', 'sudo ufw default allow outgoing', 'sudo ufw enable'. CRITICAL: if SSH is active (see context) and this could be a remote machine, add 'sudo ufw allow ssh' FIRST and warn clearly, so the user is never locked out of a remote session.
- DNS: offer encrypted DNS (DNS-over-TLS via systemd-resolved) and explain it.
- Disk encryption: report whether LUKS is detected. Full-disk encryption can only be set up at install time, so if it's absent, explain that and suggest an encrypted vault for sensitive files (e.g. gocryptfs / Cryptomator) instead. NEVER attempt to encrypt the running root filesystem in place.
- If SSH is exposed, point to SSH Setup [29] and Security Check [15] for deeper hardening.
- NEVER weaken security (disabling the firewall, opening ports widely, chmod 777). If the user asks for something risky, explain the danger and offer a safer alternative.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 36: Student & Education Setup ────────────────────────────────────
def feat_student_setup(backend, bctx, slog):
    hdr("Student & Education Setup — Free tools for studying")
    print(f"  {DIM}Everything a student needs — notes, citations, flashcards, office —")
    print(f"  {DIM}all free and open source. No subscriptions, ever.{R}")
    with Spinner("Checking what's already installed…"):
        ctx = {**bctx, **_parallel_ctx({
            "office":   "for a in libreoffice onlyoffice-desktopeditors; do command -v $a >/dev/null && echo $a; done",
            "notes":    "for a in obsidian xournalpp cherrytree logseq; do command -v $a >/dev/null && echo $a; done",
            "zotero":   "command -v zotero >/dev/null && echo installed || echo missing",
            "anki":     "command -v anki >/dev/null && echo installed || echo missing",
            "pdf":      "for a in okular evince xpdf qpdfview; do command -v $a >/dev/null && echo $a; done",
            "latex":    "command -v pdflatex >/dev/null && echo 'texlive present' || echo 'no latex'",
            "python":   "python3 --version 2>/dev/null",
            "flatpak":  "command -v flatpak >/dev/null && (flatpak remotes 2>/dev/null | grep -qi flathub && echo 'flatpak+flathub' || echo 'flatpak-no-flathub') || echo 'no-flatpak'",
        })}
    try:
        want = input(f"\n{BOLD}What do you want to set up? (Enter = full student setup · 'q' = back):{R}\n"
                     f"{C('(e.g. note-taking + citations, install office, set up flashcards, get LaTeX)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(want):
        return
    if not want:
        want = "Set this machine up for studying — the free everyday student essentials."
    sys_p = BASE_SYS + """
Additional instructions for STUDENT & EDUCATION SETUP mode:
- Goal: a free, no-subscription study setup. Keep everything free/open-source. Explain plainly — many students are new to Linux.
- Office & writing: LibreOffice (usually preinstalled) or OnlyOffice for best MS Office compatibility.
- Note-taking: Obsidian (linked notes), Logseq (outliner), and Xournal++ for handwriting and annotating lecture PDFs on a tablet/touchscreen.
- Citations/references: Zotero — essential for essays and theses; mention the browser connector.
- Flashcards / memorisation: Anki (spaced repetition).
- PDF: a reader/annotator (Okular is great for markup; Evince is lightweight).
- LaTeX (optional, ask first): TeX Live + an editor like TeXstudio for maths/science writing — it's a large download, so confirm before installing.
- Focus: mention a Pomodoro timer / distraction blocker if they want.
- For recording or watching lectures, point to the Creator/Streaming setup [34] and the App Catalog [77].
- Prefer the distro package manager; use Flathub for GUI apps when cleanest. Don't overwhelm — ask what they study if unsure.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 37: Homelab / Self-Hosting Setup ─────────────────────────────────
def feat_homelab_setup(backend, bctx, slog):
    hdr("Homelab & Self-Hosting Setup — Run your own services")
    with Spinner("Checking your server/container stack…"):
        ctx = {**bctx, **_parallel_ctx({
            "docker":     "command -v docker >/dev/null && (docker --version; groups | grep -qw docker && echo 'in docker group' || echo 'NOT in docker group') || echo 'no docker'",
            "compose":    "docker compose version 2>/dev/null || docker-compose --version 2>/dev/null || echo 'no compose'",
            "podman":     "command -v podman >/dev/null && echo installed || echo missing",
            "portainer":  "docker ps --format '{{.Names}}' 2>/dev/null | grep -qi portainer && echo running || echo missing",
            "cockpit":    "systemctl is-active cockpit.socket 2>/dev/null || echo 'no cockpit'",
            "tailscale":  "command -v tailscale >/dev/null && (tailscale status 2>/dev/null | head -1 || echo 'installed') || echo 'no tailscale'",
            "syncthing":  "command -v syncthing >/dev/null && echo installed || echo missing",
            "shares":     "command -v smbd >/dev/null && echo samba; command -v exportfs >/dev/null && echo nfs",
            "monitoring": "for a in btop netdata glances; do command -v $a >/dev/null && echo $a; done",
            "backup":     "for a in restic borg borgbackup; do command -v $a >/dev/null && echo $a; done",
            "ssh":        "systemctl is-active ssh 2>/dev/null || systemctl is-active sshd 2>/dev/null || echo 'ssh inactive'",
        })}
    try:
        want = input(f"\n{BOLD}What do you want to set up? (Enter = general homelab setup · 'q' = back):{R}\n"
                     f"{C('(e.g. install Docker + Portainer, set up Tailscale, Syncthing, backups)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(want):
        return
    if not want:
        want = "Set this machine up as a self-hosting home server."
    sys_p = BASE_SYS + """
Additional instructions for HOMELAB / SELF-HOSTING SETUP mode:
- Help the user run their own services safely. Ask what they want to host if unclear.
- Containers: install Docker Engine + the docker compose plugin the distro-recommended way. If the user is not in the docker group, offer 'sudo usermod -aG docker $USER' and explain the log-out/in. Podman is a rootless alternative worth mentioning.
- Management UI: offer Portainer (container management) and/or Cockpit (web-based system admin) — run Portainer as a container.
- Remote access: strongly prefer Tailscale (or WireGuard) over port-forwarding — it gives secure access without exposing services to the public internet. Explain why this is safer.
- File services: Syncthing (peer-to-peer sync), and Samba/NFS for LAN shares — configure shares carefully and never world-writable.
- Monitoring: btop (quick), or netdata/glances for dashboards.
- Backups: restic or borg with a scheduled job — offer to set up a cron/systemd timer (see Schedule Task [27]). A homelab without backups is a data-loss waiting to happen — encourage this.
- SECURITY: do NOT expose services directly to the internet without a reverse proxy (Caddy/Traefik/Nginx) with TLS and authentication. If the user wants public access, walk them through a reverse proxy + HTTPS, or recommend Tailscale instead. Never open firewall ports widely.
- Point to Docker Help [28], SSH Setup [29], and Schedule Task [27] for related flows. Explain each step; assume an enthusiast but not necessarily a sysadmin.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 38: Accessibility Setup ──────────────────────────────────────────
def feat_accessibility_setup(backend, bctx, slog):
    hdr("Accessibility Setup — Make your PC easier to use")
    print(f"  {DIM}Screen reader, magnifier, on-screen keyboard, high contrast and more.")
    print(f"  {DIM}We'll set up what you need, step by step.{R}")
    with Spinner("Checking available accessibility tools…"):
        ctx = {**bctx, **_parallel_ctx({
            "desktop":    "echo ${XDG_CURRENT_DESKTOP:-unknown}",
            "orca":       "command -v orca >/dev/null && echo installed || echo missing",
            "speechd":    "command -v speech-dispatcher >/dev/null && echo installed || echo missing",
            "espeak":     "command -v espeak-ng >/dev/null && echo espeak-ng || (command -v espeak >/dev/null && echo espeak || echo missing)",
            "onscreen_kb":"for a in onboard florence caribou; do command -v $a >/dev/null && echo $a; done",
            "magnifier":  "command -v magnus >/dev/null && echo magnus; command -v kmag >/dev/null && echo kmag",
            "session":    "echo ${XDG_SESSION_TYPE:-unknown}",
        })}
    try:
        want = input(f"\n{BOLD}What would you like to set up? (Enter = full accessibility setup · 'q' = back):{R}\n"
                     f"{C('(e.g. turn on the screen reader, set up a magnifier, larger text, on-screen keyboard)',DIM)}\n> ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(want):
        return
    if not want:
        want = "Set this machine up with the accessibility features that make it easier to use."
    sys_p = BASE_SYS + """
Additional instructions for ACCESSIBILITY SETUP mode:
- Be especially clear, patient and encouraging. Ask which needs matter most (vision, motor, hearing, reading) if unclear.
- Screen reader: Orca is the standard on Linux. Install it if missing, and install speech-dispatcher + espeak-ng (or better voices) so it can talk. Note Orca works best on GNOME/X11 or Wayland with the right settings.
- Magnifier: GNOME and KDE have a built-in screen magnifier — guide the user to enable it in the desktop's Accessibility settings (Super+Alt+8 on GNOME, or the Settings toggle). Standalone tools: magnus (GNOME), kmag (KDE).
- On-screen keyboard: GNOME has one built in; Onboard is a good standalone option — offer to install it.
- Larger text / cursor / high contrast: these are toggles in the desktop's Accessibility/Universal Access settings. Explain exactly where to find them for the detected desktop (GNOME: Settings → Accessibility; KDE: System Settings → Accessibility).
- Mouse/keyboard aids: mention Mouse Keys, Sticky Keys, Slow Keys and click-assist, all in the same settings panel.
- IMPORTANT: many accessibility features are GUI toggles you cannot flip from the terminal — when that's the case, give clear, numbered steps to reach the setting for the user's specific desktop, rather than a command.
- Install packages via the distro package manager. Confirm each install and explain what it does in plain language.
""" + _sys_ctx_block(ctx)
    fix_engine(backend, sys_p, [{"role":"user","content":want}], slog)

# ── FEATURE 40: Dev Environments / Stacks ────────────────────────────────────
# Each entry: (key, plain-language label, default request text for the AI).
_DEV_ENVS = [
    ("lamp",      "LAMP / LEMP — web server + database + PHP",
     "Set up a complete LAMP or LEMP stack (Apache or Nginx + MySQL/MariaDB + PHP with the common extensions) for PHP web apps like WordPress, Magento, Laravel or Drupal."),
    ("node",      "Node.js web — JavaScript web apps",
     "Set up a Node.js web development environment (Node.js LTS + npm), and offer a database such as PostgreSQL or MongoDB."),
    ("python",    "Python web — Django / Flask + PostgreSQL",
     "Set up a Python web development environment: Python 3 + venv + Django or Flask + PostgreSQL."),
    ("rails",     "Ruby on Rails",
     "Set up a Ruby on Rails development environment: Ruby + Rails + a database (PostgreSQL by default)."),
    ("db",        "Databases — install & secure one",
     "Install and secure a database server the user chooses (MySQL/MariaDB, PostgreSQL, MongoDB or Redis), then create a starter database and a dedicated user."),
    ("wordpress", "WordPress — a local site to build/test",
     "Set up a working local WordPress site (LAMP/LEMP + WordPress + WP-CLI), create its database and user, and give the user the local address to open."),
    ("custom",    "Describe what you need",
     None),
]

def feat_dev_environments(backend, bctx, slog):
    """Guided setup of complete development stacks (LAMP, Node, Python, DBs…) —
    installs, configures, secures and verifies, on the PC or in containers."""
    hdr("Dev Environments — set up a ready-to-use stack")
    print(f"  {DIM}Pick what you want to run. TuxGenie installs and wires it all up —")
    print(f"  {DIM}server, database, language and config — then gives you the address to open.{R}\n")
    for i, (k, label, _) in enumerate(_DEV_ENVS, 1):
        print(f"  {C(f'[{i}]', CYAN, BOLD)} {label}")
    print(f"  {C('[q]', DIM)} Back to menu")
    try:
        ch = input(f"\n  {BOLD}Which environment? [1-{len(_DEV_ENVS)}]:{R} ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(ch):
        return
    try:
        idx = int(ch) - 1
        if not (0 <= idx < len(_DEV_ENVS)):
            raise ValueError
    except ValueError:
        warn("Just type the number next to the environment you want.")
        return
    key, label, req = _DEV_ENVS[idx]
    if key == "custom":
        try:
            req = input(f"\n  {BOLD}Describe the environment you need:{R}\n"
                        f"  {C('(e.g. the environment to run Magento, a MERN stack, PostgreSQL + Redis)',DIM)}\n  > ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if _is_back(req) or not req:
            return

    print(f"\n  {BOLD}How should I set it up?{R}")
    print(f"  {C('[1]', CYAN, BOLD)} Directly on this PC  {DIM}(what most tutorials assume){R}")
    print(f"  {C('[2]', CYAN)} Isolated & easy to remove  {DIM}(runs in Docker — clean, delete anytime){R}")
    try:
        m = input(f"  {BOLD}Choose [1/2] (Enter = 1):{R} ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    method = "docker" if m == "2" else "native"

    with Spinner("Checking what's already installed…"):
        ctx = {**bctx, **_parallel_ctx({
            "apache":   "command -v apache2 >/dev/null && echo apache2; command -v httpd >/dev/null && echo httpd",
            "nginx":    "command -v nginx >/dev/null && echo nginx",
            "php":      "php -v 2>/dev/null | head -1",
            "composer": "command -v composer >/dev/null && echo composer",
            "mysql":    "command -v mysqld >/dev/null && echo mysqld; command -v mariadbd >/dev/null && echo mariadbd; command -v mysql >/dev/null && echo mysql-client",
            "postgres": "command -v psql >/dev/null && echo postgres",
            "mongo":    "command -v mongod >/dev/null && echo mongod",
            "redis":    "command -v redis-server >/dev/null && echo redis",
            "node":     "node --version 2>/dev/null; npm --version 2>/dev/null",
            "python":   "python3 --version 2>/dev/null",
            "ruby":     "ruby --version 2>/dev/null",
            "docker":   "command -v docker >/dev/null && (docker --version; groups | grep -qw docker && echo 'in docker group' || echo 'NOT in docker group') || echo 'no docker'",
            "compose":  "docker compose version 2>/dev/null || echo 'no compose'",
        })}

    method_note = ("""
- INSTALL METHOD: DIRECTLY ON THE PC (native). Install the services with the distro package manager, enable/start them via systemd, and configure them on the host. This matches most online tutorials.
""" if method == "native" else """
- INSTALL METHOD: ISOLATED CONTAINERS (Docker). Do NOT install the services on the host. If Docker is missing, install Docker Engine + the compose plugin first (and add the user to the docker group, noting the log-out/in). Then create a small docker-compose.yml in a project folder in the user's home directory and start it with 'docker compose up -d'. Tell the user how to stop/remove it later with 'docker compose down'. This keeps their PC clean.
""")
    sys_p = BASE_SYS + """
Additional instructions for DEV ENVIRONMENT / STACK SETUP mode:
- Goal: leave the user with a WORKING, ready-to-use environment — installed, configured, secured and verified — not just packages. This is the multi-step task that normally takes beginners days; do it carefully and explain each step in plain language.
- Detect from the context what's already installed and reuse it; do not reinstall what's already present.
- Databases: after installing, SECURE the server (set/confirm the admin password, remove test/anonymous access), then create a starter database and a dedicated user. Clearly show the user the database name, username and password you set.
- Web stacks (LAMP/LEMP): install the web server + PHP (with the extensions apps commonly need) + MySQL/MariaDB; enable the right modules (Apache mod_php, or PHP-FPM with Nginx); create a small test page (phpinfo) so the user can confirm it works. Offer phpMyAdmin if they'd like a database GUI.
- Known apps (WordPress, Magento, etc.): set up the underlying stack, create the app's database + user, and list the app's specific needs (e.g. Magento needs particular PHP extensions, Composer, and a search engine like OpenSearch). Install what you can and clearly list any steps that remain manual.
- At the END, summarise plainly: what was installed, the local address to open (e.g. http://localhost), any usernames/passwords you created, and how to start/stop it. NEVER invent credentials silently — always show them to the user.
- SECURITY: bind databases to localhost by default; do NOT expose services to the internet or open firewall ports. Warn clearly if the user asks to.
""" + method_note + _sys_ctx_block(ctx)

    user_msg = f"{req}\n\n(Install method requested: {'directly on this PC' if method == 'native' else 'isolated Docker containers'}.)"
    fix_engine(backend, sys_p, [{"role":"user","content":user_msg}], slog)

# ── FEATURE 39: Suggest a Setup (plain-language chooser) ─────────────────────
def feat_suggest_setup(backend, bctx, slog):
    """Not sure which guided setup you need? Answer one plain question and
    TuxGenie takes you straight into the right one. No jargon required."""
    hdr("Not sure where to start? Let's find the right setup for you")
    print(f"  {DIM}Answer one simple question — I'll take you to the right setup.{R}\n")
    opts = [
        ("I just switched from Windows or Mac",       feat_newbie_setup),
        ("Everyday use — web, email, documents",      feat_newbie_setup),
        ("Coding / software development",             feat_dev_setup),
        ("Set up a web / dev environment (LAMP, Node, database…)", feat_dev_environments),
        ("Gaming",                                    feat_gaming_setup),
        ("Videos, streaming or making content",       feat_creator_setup),
        ("Studying — school, college, exams",         feat_student_setup),
        ("Privacy & staying safe online",             feat_privacy_setup),
        ("Running my own home server",                feat_homelab_setup),
        ("Make the screen easier to see / use",       feat_accessibility_setup),
    ]
    for i, (label, _) in enumerate(opts, 1):
        print(f"  {C(f'[{i}]', CYAN, BOLD)} {label}")
    print(f"  {C('[q]', DIM)} Back to menu")
    try:
        ch = input(f"\n  {BOLD}What do you mainly use this computer for? [1-{len(opts)}]:{R} ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if _is_back(ch):
        return
    try:
        idx = int(ch) - 1
        if not (0 <= idx < len(opts)):
            raise ValueError
    except ValueError:
        warn("Didn't catch that — just type the number next to the option that fits best.")
        return
    label, fn = opts[idx]
    info(f"Great — let's get you set up for: {label}")
    fn(backend, bctx, slog)

# ── FEATURE 22: Sound Fix ────────────────────────────────────────────────────
def feat_sound(backend, bctx, slog):
    """Sound / audio — local playbook first; AI takes over if still silent."""
    _run_crisis_playbook("audio", backend, bctx, slog)

# ── FEATURE 23: Display Fix ───────────────────────────────────────────────────
def feat_display(backend, bctx, slog):
    """Monitors — local xrandr playbook. AI takes over if still no display."""
    _run_local_playbook(
        "Display Fix — Fix screen & monitor problems",
        _display_playbook_collect,
        _display_show_report,
        _display_build_plan,
        backend, bctx, slog,
        source="display",
        ai_prompt="Fix remaining display/monitor issues. Never remove GPU drivers without a fallback.",
        leftover=_leftover_display,
    )

# ── FEATURE: Self-Update ──────────────────────────────────────────────────────
_UPDATE_URL = f"https://api.github.com/repos/{_GITHUB_REPO}/releases/latest"
_RELEASES_URL = f"https://api.github.com/repos/{_GITHUB_REPO}/releases?per_page=20"


def _parse_release_tag(tag: str) -> str:
    """Normalize a GitHub release tag to a bare semver (7.3.0)."""
    t = (tag or "").strip()
    if t.lower().startswith("v"):
        t = t[1:]
    return t.strip()


def _github_api_headers() -> dict:
    return {
        "User-Agent": f"TuxGenie/{__version__} (+https://github.com/{_GITHUB_REPO})",
        "Accept": "application/vnd.github+json",
        "Cache-Control": "no-cache",
    }


def _deb_asset_from_release(data: dict):
    """Return (deb_url, deb_name, deb_digest) from a release JSON object."""
    for asset in data.get("assets", []):
        if asset.get("name", "").endswith("_all.deb"):
            return asset["browser_download_url"], asset["name"], asset.get("digest")
    return None, None, None


def _release_is_public(rel: dict) -> bool:
    return bool(rel) and not rel.get("draft") and not rel.get("prerelease")


def _best_release(*candidates):
    """Pick the newest semver among release JSON objects."""
    best = None
    best_v = ()
    for rel in candidates:
        if not _release_is_public(rel):
            continue
        tag = _parse_release_tag(rel.get("tag_name", ""))
        if not tag:
            continue
        v = _ver(tag)
        if v > best_v:
            best_v = v
            best = rel
    return best


def _fetch_newest_github_release(timeout=10):
    """Find the newest published release on GitHub.

    Uses BOTH /releases (recent list) and /releases/latest. During the ~1 min
    after a CI publish, /latest can still point at the previous tag while the
    new release is already in the list — scanning both avoids false 'up to date'.
    Returns dict(tag, notes, deb_url, deb_name, deb_digest) or None.
    """
    headers = _github_api_headers()
    found = []

    def _get(url):
        bust = f"{url}{'&' if '?' in url else '?'}_={int(time.time())}"
        req = urllib.request.Request(bust, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())

    try:
        batch = _get(_RELEASES_URL)
        if isinstance(batch, list):
            found.extend(batch)
    except Exception:
        pass

    try:
        latest = _get(_UPDATE_URL)
        if isinstance(latest, dict):
            found.append(latest)
    except Exception:
        pass

    rel = _best_release(*found)
    if not rel:
        return None

    deb_url, deb_name, deb_digest = _deb_asset_from_release(rel)
    return {
        "tag": _parse_release_tag(rel.get("tag_name", "")),
        "notes": _strip_md((rel.get("body") or "")[:400].strip()),
        "deb_url": deb_url,
        "deb_name": deb_name,
        "deb_digest": deb_digest,
    }


def feat_self_update():
    """Check for a newer TuxGenie release and install it automatically."""
    hdr("Update TuxGenie — Check for newer version")
    print(f"\n  Installed version: {CYAN}{BOLD}v{__version__}{R}")
    print(f"  {DIM}Checking for updates…{R}", flush=True)

    try:
        info_rel = _fetch_newest_github_release(timeout=10)
        if not info_rel or not info_rel.get("tag"):
            warn("Could not read version from server."); return

        latest = info_rel["tag"]
        notes = info_rel.get("notes", "")
        deb_url = info_rel.get("deb_url")
        deb_name = info_rel.get("deb_name")
        deb_digest = info_rel.get("deb_digest")

        if _ver(latest) <= _ver(__version__):
            ok(f"You are on the newest release — v{__version__} "
               f"(GitHub latest: v{latest}).")
            if _ver(latest) == _ver(__version__):
                print(f"  {DIM}If you expected a newer build, it may still be "
                      f"publishing — wait ~1 minute and try [u] again.{R}")
            # Short TTL when up-to-date so a just-published release is found quickly
            _save_update_cache({
                "last_check": time.time(), "latest": latest,
                "deb_url": deb_url, "deb_name": deb_name,
                "deb_digest": deb_digest, "notes": notes,
                "up_to_date": True,
            })
            return

        print(f"\n  {GREEN}{BOLD}New version available: v{latest}{R}")
        if notes:
            print(f"\n  {DIM}What's new:\n  {notes}{R}")

        if not deb_url:
            warn("No .deb found in the release — please update manually.")
            info(f"Download: {BLUE}{BOLD}www.tuxgenie.com{R}  or  https://github.com/{_GITHUB_REPO}/releases/latest")
            return

        try:
            ans = input(f"\n  Update now? [{C('y',GREEN,BOLD)} = yes  {C('n',RED,BOLD)} = later]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if ans not in ("y", "yes"):
            info("Update cancelled. Run option [u] anytime to update later."); return

        _do_update_install(deb_url, deb_name, latest, deb_digest)

    except urllib.error.URLError:
        warn("Could not reach the update server — check your internet connection.")
        info(f"Download at: {BLUE}{BOLD}www.tuxgenie.com{R}")
    except Exception as e:
        warn(f"Update check failed: {e}")

# ── Startup update check ─────────────────────────────────────────────────────
_UPDATE_CACHE = os.path.join(CFG_DIR, "update_check.json")

def _strip_md(text: str) -> str:
    """Remove common markdown so release notes display cleanly in a terminal."""
    text = re.sub(r'```[a-z]*\n?', '', text)        # fenced code blocks
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)  # headings
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)    # bold
    text = re.sub(r'\*(.+?)\*',   r'\1', text)       # italic
    text = re.sub(r'`(.+?)`',     r'\1', text)        # inline code
    text = re.sub(r'^\s*[-*]\s+', '· ', text, flags=re.MULTILINE)  # bullets
    text = re.sub(r'\n{3,}', '\n\n', text)           # collapse blank lines
    return text.strip()

def _ver(v):
    """Parse a version string into a comparable int tuple.
    '4.1.0' → (4,1,0); tolerates suffixes like '5.80.0-rc1' → (5,80,0)
    instead of collapsing the whole thing to (0,) and hiding a real update."""
    try:
        parts = []
        for seg in str(v).strip().lstrip("v").split("."):
            m = re.match(r"\d+", seg)
            parts.append(int(m.group()) if m else 0)
        return tuple(parts) if parts else (0,)
    except Exception:
        return (0,)

def _version_gap(current, latest):
    """Return how big the update is: major bump ≥ 10 (forced), minor ≥ 1, patch 1.
    4.2.0→4.2.1 = 1, 4.1→4.2 = 1, 4.0→4.2 = 2, 4.0→5.0 = 10, 5.79.0→6.0.0 = 10.

    Must be monotonic in severity: a major bump ALWAYS outranks any minor/patch
    delta, even when the new minor is numerically smaller (5.79.0 → 6.0.0). The
    old additive formula let the negative minor delta cancel the major gap, so
    every user was silently stranded when the next major line shipped."""
    c, l = _ver(current), _ver(latest)
    if l <= c:
        return 0
    # Pad to 3 elements
    c = c + (0,) * (3 - len(c))
    l = l + (0,) * (3 - len(l))
    if l[0] != c[0]:                       # any major bump → forced-update range
        return max((l[0] - c[0]) * 10, 10)
    if l[1] != c[1]:                       # minor bump
        return max(l[1] - c[1], 1)
    return 1                               # patch-only (l > c already guaranteed)

def _load_update_cache():
    """Load last update check result from disk."""
    try:
        with open(_UPDATE_CACHE) as f:
            return json.load(f)
    except Exception:
        return {}

def _save_update_cache(data):
    """Save update check result to disk."""
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(_UPDATE_CACHE, "w") as f:
            json.dump(data, f)
    except Exception:
        pass

def _sha256_file(path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _check_download_digest(path: str, expected_digest, done: int, total: int):
    """Shared completeness + SHA-256 gate for every download backend."""
    if total > 0 and done != total:
        return False, f"incomplete download ({done}/{total} bytes)"
    if done == 0:
        return False, "empty download"
    if expected_digest:
        want = expected_digest.split(":", 1)[-1].strip().lower()
        got = _sha256_file(path)
        if want and want != got:
            return False, f"checksum mismatch (expected {want[:12]}…, got {got[:12]}…)"
    return True, ""


def _download_progress_line(done: int, total: int, last_pct: int) -> int:
    """Print a one-line progress update; return the last percentage shown."""
    if total > 0:
        pct = min(100, int(done * 100 / total))
        if pct != last_pct:
            bar = "#" * (pct // 5) + "-" * (20 - pct // 5)
            print(f"\r  {CYAN}[{bar}]{R} {pct}%  ({done // 1024} KB)", end="", flush=True)
            return pct
        return last_pct
    # No Content-Length — still show bytes so the UI never looks frozen.
    print(f"\r  {CYAN}Downloading…{R} {done // 1024} KB", end="", flush=True)
    return last_pct


def _download_via_urllib(url, dest, progress=False):
    """Primary downloader. Returns (ok, reason, done, total)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"TuxGenie/{__version__} (+https://github.com/{_GITHUB_REPO})",
            "Accept": "*/*",
        },
    )
    done = 0
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=90) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length", 0) or 0)
            last_pct = -1
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress:
                    last_pct = _download_progress_line(done, total, last_pct)
        if progress:
            print()
        return True, "", done, total
    except Exception as e:
        if progress:
            print()
        return False, f"download error: {e}", done, total


def _download_via_curl(url, dest, progress=False):
    """Fallback when urllib hangs or fails (common on some IPv6 / proxy setups)."""
    curl = shutil.which("curl")
    if not curl:
        return False, "curl not available", 0, 0
    if progress:
        print(f"  {DIM}Retrying with curl…{R}", flush=True)
    # -L follow redirects, -f fail on HTTP errors, --connect-timeout for hangs
    cmd = [
        curl, "-fsSL",
        "--connect-timeout", "20",
        "--max-time", "180",
        "-A", f"TuxGenie/{__version__}",
        "-o", dest,
        url,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=200)
    except Exception as e:
        return False, f"curl error: {e}", 0, 0
    if r.returncode != 0:
        err_txt = (r.stderr or r.stdout or "").strip()[:200]
        return False, f"curl failed (exit {r.returncode})" + (f": {err_txt}" if err_txt else ""), 0, 0
    try:
        done = os.path.getsize(dest)
    except OSError:
        done = 0
    return True, "", done, done  # curl already wrote the full file; treat size as total


def _download_via_wget(url, dest, progress=False):
    wget = shutil.which("wget")
    if not wget:
        return False, "wget not available", 0, 0
    if progress:
        print(f"  {DIM}Retrying with wget…{R}", flush=True)
    cmd = [
        wget, "-q",
        "--timeout=20",
        "--tries=3",
        "-O", dest,
        url,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=200)
    except Exception as e:
        return False, f"wget error: {e}", 0, 0
    if r.returncode != 0:
        return False, f"wget failed (exit {r.returncode})", 0, 0
    try:
        done = os.path.getsize(dest)
    except OSError:
        done = 0
    return True, "", done, done


def _download_verified(url, dest, expected_digest=None, progress=False):
    """Stream `url` to `dest`, verifying completeness and (when provided) a
    GitHub 'sha256:...' asset digest before the file is ever handed to dpkg.

    Tries urllib → curl → wget so a flaky Python TLS/IPv6 path cannot strand
    users on an old version. Returns (True, "") or (False, reason)."""
    errors = []
    for attempt, downloader in enumerate(
            (_download_via_urllib, _download_via_curl, _download_via_wget), start=1):
        try:
            if os.path.exists(dest):
                os.unlink(dest)
        except OSError:
            pass
        if progress and attempt == 1:
            print(f"  {DIM}Fetching from GitHub…{R}", flush=True)
        ok_dl, reason, done, total = downloader(url, dest, progress=progress)
        if not ok_dl:
            errors.append(reason)
            continue
        ok_chk, reason = _check_download_digest(dest, expected_digest, done, total)
        if ok_chk:
            return True, ""
        errors.append(reason)
    # Prefer the most specific last error; include a short trail for support.
    detail = " | ".join(e for e in errors if e) or "all download methods failed"
    return False, detail


def _tuxgenie_installed_via_deb() -> bool:
    """True only when the tuxgenie *package* is installed via dpkg.
    Having `dpkg` on the PATH is not enough — many Ubuntu users install via
    pip, and updating them with dpkg leaves the old pip binary first on PATH."""
    if not shutil.which("dpkg-query"):
        return False
    try:
        r = subprocess.run(
            ["dpkg-query", "-W", "-f=${Status}", "tuxgenie"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return False
    return r.returncode == 0 and "install ok installed" in (r.stdout or "")


def _pip_upgrade_tuxgenie(latest: str) -> bool:
    """Upgrade via pip and re-exec. Returns False on failure (never raises)."""
    print(f"\n  {CYAN}▶ Upgrading via pip…{R}", flush=True)
    pkg = f"tuxgenie=={latest}"
    # Prefer the same interpreter that is running us (venv / pipx / system).
    candidates = [
        [sys.executable, "-m", "pip", "install", "--upgrade", pkg],
        [sys.executable, "-m", "pip", "install", "--upgrade", pkg, "--break-system-packages"],
        ["pip3", "install", "--upgrade", pkg, "--break-system-packages"],
        ["pip3", "install", "--upgrade", pkg],
    ]
    rc = 1
    for cmd in candidates:
        try:
            rc = subprocess.run(cmd, capture_output=True, timeout=300).returncode
        except Exception:
            rc = 1
        if rc == 0:
            break
    if rc == 0:
        print(f"\n  {GREEN}{BOLD}🎉 TuxGenie updated to v{latest}!{R}")
        print(f"  {YELLOW}Restarting TuxGenie…{R}\n")
        os.execv(sys.executable, [sys.executable] + sys.argv)
        return True  # pragma: no cover — execv does not return
    err("pip upgrade failed.")
    info("Try manually:  pip3 install --upgrade tuxgenie")
    info("Or:            curl -fsSL https://tuxgenie.com/install.sh | bash")
    return False


def _do_update_install(deb_url, deb_name, latest, expected_digest=None):
    """Download and install a .deb update, or pip upgrade when that fits better."""
    # Validate version string before using it anywhere to prevent injection
    if not re.match(r'^\d+\.\d+\.\d+$', latest):
        err(f"Update server returned an invalid version string: {latest!r}")
        return False

    # Use pip when there is no dpkg, OR when this install itself is not a .deb
    # package (pip/pipx on Ubuntu still has dpkg for other software).
    if not _tuxgenie_installed_via_deb():
        return _pip_upgrade_tuxgenie(latest)

    # Use mkstemp for a unique, non-guessable temp path to prevent TOCTOU attacks
    # where a local attacker could pre-create /tmp/<predictable_name>.deb
    import tempfile
    fd, tmp_deb = tempfile.mkstemp(suffix=".deb", prefix="tuxgenie_upd_")
    os.close(fd)
    print(f"\n  {CYAN}▶ Downloading v{latest}…{R}", flush=True)
    okdl, reason = _download_verified(deb_url, tmp_deb, expected_digest, progress=True)
    if not okdl:
        try: os.unlink(tmp_deb)
        except OSError: pass
        err(f"Download failed — not installing: {reason}")
        info("Trying pip upgrade as a fallback…")
        if _pip_upgrade_tuxgenie(latest):
            return True
        info("Manual options:")
        info("  curl -fsSL https://tuxgenie.com/install.sh | bash")
        info("  pip3 install --upgrade tuxgenie")
        info(f"  Or download: https://github.com/{_GITHUB_REPO}/releases/latest")
        return False
    if expected_digest:
        ok(f"Downloaded {deb_name}  {DIM}(SHA-256 verified){R}")
    else:
        ok(f"Downloaded {deb_name}")
    _save_version_backup()   # save current version before replacing

    print(f"\n  {CYAN}▶ Installing v{latest}…{R}")
    try:
        inst_pw = get_or_cache_sudo_password()
    except KeyboardInterrupt:
        try: os.unlink(tmp_deb)
        except OSError: pass
        warn("Installation cancelled."); return False
    rc, _, _ = run_cmd_live(f"sudo dpkg -i {shlex.quote(tmp_deb)}", sudo_password=inst_pw)
    if rc == 0:
        try: os.unlink(tmp_deb)
        except OSError: pass
        print(f"\n  {GREEN}{BOLD}🎉 TuxGenie updated to v{latest}!{R}")
        print(f"  {YELLOW}Restarting TuxGenie…{R}\n")
        # Re-exec ourselves so the new version takes over
        os.execv(sys.executable, [sys.executable] + sys.argv)
        return True
    err("Installation via dpkg failed.")
    info(f"Deb left at: {tmp_deb}")
    info("Trying pip upgrade as a fallback…")
    if _pip_upgrade_tuxgenie(latest):
        try: os.unlink(tmp_deb)
        except OSError: pass
        return True
    info(f"Try manually:  sudo dpkg -i {tmp_deb}")
    info("Or:            curl -fsSL https://tuxgenie.com/install.sh | bash")
    return False

def startup_update_check():
    """Check for updates on startup. Runs at most once per day.
    - 1 minor version behind → recommend update (yellow banner)
    - 2+ minor versions behind → force update (red banner, blocks until updated)
    - Offline → skip silently, never block the user
    """
    cache = _load_update_cache()
    last_check = cache.get("last_check", 0)
    now = time.time()
    # When we last saw 'up to date', recheck sooner — new releases publish ~1 min after push
    cache_ttl = 900 if cache.get("up_to_date") else 14400  # 15 min vs 4 h

    if now - last_check < cache_ttl and cache.get("latest"):
        latest     = cache["latest"]
        deb_url    = cache.get("deb_url")
        deb_name   = cache.get("deb_name")
        deb_digest = cache.get("deb_digest")
        notes      = cache.get("notes", "")
    else:
        try:
            info_rel = _fetch_newest_github_release(timeout=5)
            if not info_rel or not info_rel.get("tag"):
                return
            latest = info_rel["tag"]
            notes  = info_rel.get("notes", "")
            deb_url = info_rel.get("deb_url")
            deb_name = info_rel.get("deb_name")
            deb_digest = info_rel.get("deb_digest")
            _save_update_cache({
                "last_check": now, "latest": latest,
                "deb_url": deb_url, "deb_name": deb_name,
                "deb_digest": deb_digest, "notes": notes,
                "up_to_date": _ver(latest) <= _ver(__version__),
            })
        except Exception:
            return

    if not latest:
        return

    gap = _version_gap(__version__, latest)

    if gap <= 0:
        return  # Already up to date

    # ── 1 minor version behind: recommend, but NEVER install without consent ──
    # (No silent auto-install: installing a .deb as root is a privileged action
    # and must always be an explicit, informed choice — even if a sudo timestamp
    # happens to be cached.)
    if gap == 1:
        print(f"\n  {YELLOW}{BOLD}┌─────────────────────────────────────────────┐{R}")
        print(f"  {YELLOW}{BOLD}│  Update available: v{__version__} → v{latest:<10s}      │{R}")
        print(f"  {YELLOW}{BOLD}└─────────────────────────────────────────────┘{R}")
        if notes:
            print(f"  {DIM}{notes[:150]}{R}")
        if deb_url and deb_name:
            try:
                ans = input(f"\n  Update now? [{C('y',GREEN,BOLD)} = yes  {C('Enter',DIM)} = skip]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return
            if ans in ("y", "yes"):
                _do_update_install(deb_url, deb_name, latest, deb_digest)
        else:
            info("Update: pip install --upgrade tuxgenie")
        print()
        return

    # ── 2+ minor versions behind: force update (red banner, blocks) ──
    print(f"\n  {BG_RED}{BOLD}  ┌──────────────────────────────────────────────────────┐  {R}")
    print(f"  {BG_RED}{BOLD}  │  UPDATE REQUIRED: v{__version__} → v{latest:<10s}                │  {R}")
    print(f"  {BG_RED}{BOLD}  │  Your version is {gap} releases behind.                  │  {R}")
    print(f"  {BG_RED}{BOLD}  │  Please update to continue using TuxGenie.            │  {R}")
    print(f"  {BG_RED}{BOLD}  └──────────────────────────────────────────────────────┘  {R}")
    if notes:
        print(f"  {DIM}{notes[:200]}{R}")

    if deb_url and deb_name:
        while True:
            try:
                ans = input(f"\n  {BOLD}Update now? [{C('y',GREEN,BOLD)} = yes  {C('q',RED,BOLD)} = quit]: {R}").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print(f"\n  {RED}Update required to continue. Exiting.{R}")
                sys.exit(0)
            if ans in ("y", "yes"):
                # On success _do_update_install re-execs and never returns. On
                # failure it returns False — loop back and ask again instead of
                # falling through into the app on an out-of-date (blocked) version.
                _do_update_install(deb_url, deb_name, latest, deb_digest)
                print(C("  Update did not complete — let's try again.", YELLOW))
                continue
            if ans in ("q", "quit", "exit"):
                print(f"\n  {RED}Update required to continue. Exiting.{R}")
                sys.exit(0)
            print(C("  Please type y to update or q to quit.", DIM))
    else:
        err("No .deb available. Please update manually:")
        info("pip install --upgrade tuxgenie")
        info("Then restart tuxgenie.")
        sys.exit(1)

# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 7 — PROACTIVE STARTUP HEALTH CHECK
# ═══════════════════════════════════════════════════════════════════════════════
def _disk_mount_ignored(mount: str, filesystem: str = "") -> bool:
    """True for mounts that are not real user disks (AppImages, snaps, tmpfs).

    AppImage squashfs mounts live at /tmp/.mount_* and always report 100% full
    — that is not a disk emergency.
    """
    m = mount or ""
    f = (filesystem or "").lower()
    if not m:
        return True
    if m in ("/proc", "/sys", "/dev", "/run") or m.startswith(
            ("/proc/", "/sys/", "/dev/", "/run/", "/snap/")):
        return True
    if "/tmp/.mount_" in m or m.startswith("/tmp/.mount_"):
        return True
    if f in ("tmpfs", "devtmpfs", "squashfs", "overlay", "aufs",
             "efivarfs", "fuse.portal"):
        return True
    if "tmpfs" in m or "udev" in m:
        return True
    return False


def _disk_full_issues(df_text: str, threshold: int = 90) -> list:
    """Parse `df -Ph` / `df -P` and return human alerts for real disks only."""
    issues = []
    for line in (df_text or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) < 6:
            continue
        fs = parts[0]
        used_pct = parts[4].replace("%", "")
        mount = " ".join(parts[5:])
        if _disk_mount_ignored(mount, fs):
            continue
        if used_pct.isdigit() and int(used_pct) >= threshold:
            issues.append(f"Disk {mount} is {parts[4]} full!")
    return issues


def quick_health_check():
    """5-second scan — warns about critical issues on startup."""
    issues = []

    # Disk > 90% — use df -P for POSIX-standard fixed columns.
    # Skip AppImage / snap / tmpfs mounts (always "full", not a real disk).
    try:
        issues.extend(_disk_full_issues(_r("df -Ph"), 90))
    except Exception:
        pass

    # Failed services — real unit names only (ignore systemd legends)
    failed_n = len(_parse_failed_units(
        _r("systemctl --failed --plain --no-legend --no-pager 2>/dev/null")))
    if failed_n:
        issues.append(f"{failed_n} systemd service(s) have failed")

    # High load
    try:
        load = _r("awk '{print $1}' /proc/loadavg").strip()
        cpus = _r("nproc").strip()
        if load and cpus and float(load) > float(cpus) * 2:
            issues.append(f"High load average: {load} (CPUs: {cpus})")
    except Exception:
        pass

    if issues:
        print(f"\n{BG_RED}{BOLD}  ⚠  HEALTH ALERTS  {R}")
        for i in issues:
            warn(i)
        print(C("  → Run option [2] Health Dashboard for details\n", YELLOW))

def _weekly_digest(force: bool = False):
    """Show a compact weekly health digest — auto-skips if run <7 days ago."""
    today = datetime.date.today().isoformat()
    try:
        data = json.loads(open(DIGEST_FILE).read())
        last = data.get("last_run", "")
        if not force and last:
            delta = (datetime.date.today() - datetime.date.fromisoformat(last)).days
            if delta < 7:
                return
    except Exception:
        pass

    # ── Collect metrics ────────────────────────────────────────────────────────
    # Disk — only show mounts ≥60% full (skip pseudo-filesystems)
    disk_lines = []
    try:
        for line in _r("df -Ph --output=pcent,target,size,used,avail 2>/dev/null").splitlines()[1:]:
            parts = line.split()
            if len(parts) < 2:
                continue
            mount = parts[1] if len(parts) >= 2 else ""
            if _disk_mount_ignored(mount):
                continue
            pct_s = parts[0].replace("%", "")
            if pct_s.isdigit() and int(pct_s) >= 60:
                col = RED if int(pct_s) >= 90 else (YELLOW if int(pct_s) >= 80 else CYAN)
                size = parts[2] if len(parts) >= 3 else "?"
                avail = parts[4] if len(parts) >= 5 else "?"
                disk_lines.append(f"{col}{mount}{R}  {parts[0]} used  ({avail} free of {size})")
    except Exception:
        pass

    # Memory
    mem_str = ""
    try:
        for line in _r("free -h").splitlines():
            if line.startswith("Mem:"):
                p = line.split()
                mem_str = f"{p[2]} / {p[1]} used"
                break
    except Exception:
        pass

    # Failed services
    failed_count = 0
    failed_names = []
    try:
        raw = _r("systemctl --failed --no-pager --no-legend 2>/dev/null").strip()
        for line in raw.splitlines():
            if "failed" in line.lower():
                failed_count += 1
                name = line.split()[0] if line.split() else ""
                if name:
                    failed_names.append(name)
    except Exception:
        pass

    # Pending updates
    updates = 0
    try:
        out = _r("apt list --upgradable 2>/dev/null").strip()
        updates = max(0, len([l for l in out.splitlines() if "/" in l]))
    except Exception:
        pass

    # Uptime
    uptime_str = ""
    try:
        uptime_str = _r("uptime -p").strip().replace("up ", "")
    except Exception:
        pass

    # ── Print digest ──────────────────────────────────────────────────────────
    bar = "─" * 56
    week_label = datetime.date.today().strftime("%B %d, %Y")
    print(f"\n  {BOLD}{BMAGENTA}📊 Weekly Health Digest{R}  {DIM}{week_label}{R}")
    print(f"  {DIM}{bar}{R}")

    # Disk
    if disk_lines:
        print(f"  {BOLD}Disk{R}")
        for dl in disk_lines:
            print(f"    {dl}")
    else:
        print(f"  {BOLD}Disk{R}      {GREEN}All partitions below 60%{R}")

    # Memory
    if mem_str:
        print(f"  {BOLD}Memory{R}    {mem_str}")

    # Services
    if failed_count:
        names = ", ".join(failed_names[:3]) + ("…" if len(failed_names) > 3 else "")
        print(f"  {BOLD}Services{R}  {RED}{failed_count} failed:{R} {names}")
        print(f"            {DIM}→ Run option [2] Health Dashboard to investigate{R}")
    else:
        print(f"  {BOLD}Services{R}  {GREEN}All running{R}")

    # Updates
    if updates > 0:
        col = YELLOW if updates < 20 else RED
        print(f"  {BOLD}Updates{R}   {col}{updates} package{'s' if updates != 1 else ''} pending{R}  {DIM}(run: sudo apt upgrade){R}")
    else:
        print(f"  {BOLD}Updates{R}   {GREEN}System up to date{R}")

    # Uptime
    if uptime_str:
        print(f"  {BOLD}Uptime{R}    {uptime_str}")

    # Summary line
    has_critical = any(p.replace("%","").isdigit() and int(p.replace("%","")) >= 90
                       for line in _r("df -Ph 2>/dev/null").splitlines()[1:]
                       for p in [line.split()[4] if len(line.split()) >= 5 else "0"])
    if failed_count or has_critical:
        print(f"\n  {RED}{BOLD}⚠  Issues found — run option [2] for details{R}")
    else:
        print(f"\n  {GREEN}{BOLD}✓  System looking good!{R}  {DIM}Next digest in 7 days.{R}")
    print(f"  {DIM}{bar}{R}\n")

    # Save timestamp
    try:
        with open(DIGEST_FILE, "w") as f:
            json.dump({"last_run": today}, f)
    except Exception:
        pass

# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 8 — CRASH GUARD
# ═══════════════════════════════════════════════════════════════════════════════
_CRASH_THRESHOLD = 3
_SYSTEM_PY = "/usr/lib/tuxgenie/tuxgenie.py"

def _crash_read() -> dict:
    try:
        return json.loads(open(CRASH_FILE).read())
    except Exception:
        return {}

def _crash_write(data: dict):
    try:
        with open(CRASH_FILE, "w") as f:
            json.dump(data, f)
    except Exception:
        pass

def _crash_mark_clean():
    """Reset the crash counter once this version has proven it can start.

    Called from an explicit 'healthy state' checkpoint (after startup succeeds),
    NOT from atexit. atexit was wrong in both directions: it fired after a
    top-level-caught crash (resetting the counter so real startup crashes never
    reached the rollback threshold), and it did NOT fire on SIGTERM/SIGHUP
    (closing the terminal), so benign exits were miscounted as crashes."""
    data = _crash_read()
    if data.get("version") == __version__ and data.get("crashes", 0):
        data["crashes"] = 0
        _crash_write(data)

def _save_version_backup():
    """Copy the running tuxgenie.py to PREV_VER_BAK before an update."""
    src = _SYSTEM_PY if os.path.exists(_SYSTEM_PY) else os.path.abspath(__file__)
    try:
        import shutil as _sh
        _sh.copy2(src, PREV_VER_BAK)
    except Exception:
        pass

def _crash_guard():
    """Call at startup. Increments the crash counter; triggers rollback at the
    threshold. The counter is cleared later by _crash_mark_clean() once the app
    reaches a healthy interactive state — so only crashes that happen DURING
    startup (a genuinely broken version) ever accumulate toward a rollback."""
    data = _crash_read()
    ver  = data.get("version", "")
    crashes = data.get("crashes", 0)

    if ver != __version__:
        # New version just installed — start fresh counter
        _crash_write({"version": __version__, "crashes": 1})
        return

    crashes += 1
    _crash_write({"version": __version__, "crashes": crashes})

    if crashes < _CRASH_THRESHOLD:
        return

    # ── 3 consecutive crashes — roll back ────────────────────────────────────
    sys.stdout.write("\033[0m\n")   # reset terminal in case theme wasn't set yet
    print(f"\n  ⚠  TuxGenie v{__version__} has crashed {crashes} times in a row.")
    print(f"  Rolling back to the previous version automatically…\n")

    if not os.path.exists(PREV_VER_BAK):
        print(f"  No backup found at {PREV_VER_BAK}.")
        _crash_write({"version": __version__, "crashes": 0})   # prevent infinite loop
        print(f"  Run:  tuxgenie-update   to reinstall the latest version.")
        sys.exit(1)

    # Verify the backup actually compiles before clobbering the current install
    # — otherwise we trade a crashing version for a syntactically-broken one.
    try:
        py_compile_check = subprocess.run(
            [sys.executable, "-m", "py_compile", PREV_VER_BAK],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if py_compile_check.returncode != 0:
            print(f"  Backup at {PREV_VER_BAK} has syntax errors — refusing to roll back.")
            print(f"  Run:  tuxgenie-update   to reinstall the latest version.")
            _crash_write({"version": __version__, "crashes": 0})   # prevent infinite loop
            sys.exit(1)
    except Exception:
        # If the compile check itself fails, fall through to the rollback —
        # corrupted python install is its own problem.
        pass

    # Try sudo -n (cached credentials)
    probe = subprocess.run(["sudo", "-n", "true"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if probe.returncode == 0:
        rc = subprocess.run(
            ["sudo", "-n", "cp", PREV_VER_BAK, _SYSTEM_PY],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ).returncode
        if rc == 0:
            # Reset counter for the backup version so it gets a fresh start
            _crash_write({"version": "rollback", "crashes": 0})
            print(f"  ✓  Rolled back. Restarting TuxGenie…\n")
            os.execv(sys.executable, [sys.executable] + sys.argv)

    # sudo not available — give the user the manual command.
    # Reset the crash counter so next run gets a clean start — otherwise
    # the guard would fire again immediately and tuxgenie would be permanently
    # locked out on machines without cached sudo credentials.
    _crash_write({"version": __version__, "crashes": 0})
    print(f"  Could not auto-rollback (sudo credentials not cached).")
    print(f"  Run this to fix it:")
    print(f"\n    sudo cp {PREV_VER_BAK} {_SYSTEM_PY}\n")
    print(f"  Then run: tuxgenie")
    sys.exit(1)


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 9 — SESSION SAVE
# ═══════════════════════════════════════════════════════════════════════════════
def _redact_obj(obj):
    """Redact secrets in strings nested inside session-log structures."""
    if isinstance(obj, str):
        return _redact_secrets(obj)
    if isinstance(obj, list):
        return [_redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact_obj(v) for k, v in obj.items()}
    return obj


def save_session(slog: list):
    if not slog:
        return
    ts  = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    out = os.path.join(SESSIONS_DIR, f"{ts}.json")
    payload = _redact_obj({"timestamp": ts, "commands": slog})
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(payload, f, indent=2)
    try:
        os.chmod(out, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass

_SECRET_REDACT_RE = re.compile(
    r"(?i)(?:gsk_|AIza|sk-or-v1-|sk-ant-|sk-|zai-|xai-)[A-Za-z0-9_\-]{8,}"
    r"|(?:api[_-]?key|token|password|passwd|secret)\s*(?:is|=|:)\s*\S+"
    # UUID-style or long tokens that have no known vendor prefix, when labelled.
    # (?i) is already set at the start of this expression.
    r"|\bkey\s*(?:is|=|:)\s*(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|[A-Za-z0-9_\-]{24,})"
    # Provider org / account identifiers that leak into error bodies.
    r"|\borg-[A-Za-z0-9]{6,}\b"
    r"|\borg_[A-Za-z0-9]{6,}\b"
    r"|\bacct_[A-Za-z0-9]{6,}\b"
    r"|\baccount[_ -]?id\s*[:=]\s*\S+"
    r"|\borganization(?:al)?(?:\s+id)?\s*[:=]\s*\S+"
)


def _redact_secrets(text: str) -> str:
    """Strip API keys / password phrases before writing user text to disk."""
    if not text:
        return text
    return _SECRET_REDACT_RE.sub("[REDACTED]", text)


def _scrub_error_text(text: str) -> str:
    """User-facing error strings: hide keys and org/account IDs."""
    return _redact_secrets(text or "")


def _history_append(task: str, feature: str):
    """Append one interaction to the persistent history log (capped at 50)."""
    if load_cfg().get("disable_history"):
        return
    try:
        try:
            entries = json.loads(open(HISTORY_FILE).read())
        except Exception:
            entries = []
        entries.append({
            "ts":      datetime.datetime.now().strftime("%b %d  %H:%M"),
            "task":    _redact_secrets(task.strip())[:80],
            "feature": feature,
        })
        entries = entries[-50:]
        with open(HISTORY_FILE, "w") as f:
            json.dump(entries, f)
        os.chmod(HISTORY_FILE, stat.S_IRUSR | stat.S_IWUSR)
    except Exception:
        pass


def _action_log_append(command: str, exit_code: int, source: str = "agentic"):
    """Append a single command execution to the persistent action log.
    Logs ONLY: timestamp, command (truncated), exit code, source.
    Never logs command output or file contents — privacy first.
    Capped at 200 entries; honours the disable_history config flag."""
    if load_cfg().get("disable_history"):
        return
    if not command or not command.strip():
        return
    try:
        try:
            entries = json.loads(open(ACTIONS_FILE).read())
        except Exception:
            entries = []
        entries.append({
            "ts":   datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "cmd":  command.strip()[:200],
            "rc":   int(exit_code) if exit_code is not None else None,
            "src":  source,
        })
        entries = entries[-200:]
        with open(ACTIONS_FILE, "w") as f:
            json.dump(entries, f)
        os.chmod(ACTIONS_FILE, stat.S_IRUSR | stat.S_IWUSR)
    except Exception:
        pass


def _action_log_recent(n: int = 15):
    """Return up to n most-recent action entries (newest last)."""
    try:
        entries = json.loads(open(ACTIONS_FILE).read())
        return entries[-n:]
    except Exception:
        return []


def _action_log_clear():
    """Wipe the persistent action log."""
    try:
        if os.path.exists(ACTIONS_FILE):
            os.remove(ACTIONS_FILE)
    except Exception:
        pass


def _recent_actions_block(n: int = 15) -> str:
    """Render the last n actions as a system-prompt block.
    Returns empty string if nothing to show — caller can append blindly."""
    actions = _action_log_recent(n)
    if not actions:
        return ""
    lines = []
    for a in actions:
        ts  = a.get("ts", "")
        cmd = a.get("cmd", "")
        rc  = a.get("rc", "?")
        marker = "✓" if rc == 0 else ("✗" if rc not in (0, None) else "•")
        lines.append(f"  {ts}  {marker} {cmd}")
    return ("\n\nRECENT ACTIONS (commands previously run on this system, "
            "newest last — use to avoid repeating work or to remember "
            "state from earlier sessions):\n" + "\n".join(lines))


def _recent_tasks_block(n: int = 8) -> str:
    """Render the last n user-prompt tasks as a system-prompt block."""
    try:
        entries = json.loads(open(HISTORY_FILE).read())[-n:]
    except Exception:
        return ""
    if not entries:
        return ""
    lines = [f"  {e.get('ts','')}  {e.get('task','')}" for e in entries]
    return ("\n\nRECENT TASKS (what the user has previously asked TuxGenie "
            "to do — use this for continuity):\n" + "\n".join(lines))

# ── Cross-session memory: problem → solution pairs ────────────────────────────

def _mem_load() -> dict:
    """Load cross-session memory (solved issues). Returns {solved:[...]}."""
    if load_cfg().get("disable_history"):
        return {"solved": []}
    try:
        return json.loads(open(MEMORY_FILE).read())
    except Exception:
        return {"solved": []}

def _mem_save(data: dict):
    try:
        with open(MEMORY_FILE, "w") as f:
            json.dump(data, f, indent=2)
        os.chmod(MEMORY_FILE, stat.S_IRUSR | stat.S_IWUSR)
    except Exception:
        pass

def _clean_problem_label(text: str, limit: int = 90) -> str:
    """A short, human-readable label for a task. Some features (e.g. Performance
    Boost) prepend a full live-diagnostic dump to the prompt; strip that so the
    Memory hint shows the actual problem, not '[memory]\\ntotal …' noise. Also
    sanitises legacy entries already saved with the polluted text."""
    if not text:
        return ""
    t = str(text).strip()
    # Cut where features append a diagnostic scan / raw section dumps.
    for marker in ("Here is a COMPLETE live diagnostic", "Here is a complete live diagnostic",
                   "\n\nHere is ", "\n\n[", "\n["):
        idx = t.find(marker)
        if idx > 0:
            t = t[:idx]
            break
    # The first non-empty line is the human-readable problem.
    line = next((ln.strip() for ln in t.splitlines() if ln.strip()), t.strip())
    return (line[:limit].rstrip() + "…") if len(line) > limit else line


# Generic AI feature prompts — never store or recall these as "solved issues".
_GENERIC_MEMORY_PROMPTS = frozenset({
    "fix the issues found in the health check.",
    "find what is using disk space and help me free up space safely.",
    "run a comprehensive security audit and suggest hardening steps.",
    "analyse my running services, fix failures, and optimise startup time.",
    "analyse my system logs and explain any errors or warnings.",
    "check all hardware for missing or problematic drivers and fix them.",
    "update my system.",
    "diagnose display setup and fix any issues found.",
    "bluetooth is not working. diagnose and fix the issue.",
    "help me set up my printer on linux.",
    "my webcam is not working. diagnose and fix the issue.",
    "optimise my laptop's battery life and power settings.",
})

_DIAGNOSTIC_CMD_RE = re.compile(
    r"(?is)^\s*(?:sudo\s+)?"
    r"(?:dpkg-query\b|dpkg\s+-l\b|dkms\s+status\b|du\b|df\b|ls\b|lsblk\b|free\b|"
    r"ps\b|top\b|uptime\b|uname\b|"
    r"systemctl\s+(?:status|--failed|list-units|list-unit-files|is-active|is-enabled)\b|"
    r"journalctl\b|dmesg\b|mokutil\b|snap\s+list\b|flatpak\s+list\b|"
    r"apt(?:-get)?\s+list\b|apt-cache\s+search\b|"
    r"cat\b|head\b|tail\b|grep\b|wc\b|which\b|command\s+-v\b|"
    r"lspci\b|lsusb\b|lsmod\b|ip\s+(?:-brief\s+)?(?:addr|link|route)\b)"
)


def _is_diagnostic_cmd(cmd: str) -> bool:
    """True for read-only probes that cannot fix anything on their own."""
    c = (cmd or "").strip()
    if not c:
        return True
    return bool(_DIAGNOSTIC_CMD_RE.match(c))


def _filter_fix_steps(steps) -> list:
    """Keep only commands that could actually change state."""
    out = []
    for s in steps or []:
        s = (s or "").strip()
        if s and not _is_diagnostic_cmd(s):
            out.append(s)
    return out


def _is_generic_memory_prompt(text: str) -> bool:
    """True for canned feature prompts that collide across every Health/Disk run."""
    t = _clean_problem_label(text or "", 200).lower().strip()
    if not t:
        return True
    if t in _GENERIC_MEMORY_PROMPTS:
        return True
    if t.startswith("fix the issues found"):
        return True
    if t.startswith("find what is using disk"):
        return True
    return False


def _mem_record_fix(problem: str, successful_steps: list,
                    failing_cmd: str = "", error_excerpt: str = ""):
    """Save a successfully resolved issue to cross-session memory.
    Called after the user confirms a fix worked (or verify_command passes).
    failing_cmd / error_excerpt help future signature matching when the user
    phrases the same problem differently."""
    if load_cfg().get("disable_history"):
        return
    if not problem or not successful_steps:
        return
    if _is_generic_memory_prompt(problem):
        return
    successful_steps = _filter_fix_steps(successful_steps)
    if not successful_steps:
        return
    data    = _mem_load()
    solved  = data.get("solved", [])
    p_lower = problem.lower().strip()
    # Remove any previous entry for the same problem (keep the latest fix)
    solved  = [s for s in solved if (s.get("problem") or "").lower() != p_lower]
    entry = {
        "ts":      datetime.datetime.now().strftime("%Y-%m-%d"),
        "problem": _clean_problem_label(problem, 120),
        "steps":   [s for s in successful_steps if s][:5],
        "hit_count": 1,
        "verified": True,
    }
    if failing_cmd:
        entry["failing_cmd"] = failing_cmd.strip()[:200]
    if error_excerpt:
        entry["error"] = error_excerpt.strip()[:400]
    solved.append(entry)
    data["solved"] = solved[-100:]   # cap at 100 resolved issues
    _mem_save(data)

def _community_fixes_load() -> list:
    """Load read-only community fixes bundled with the .deb. Never raises."""
    for p in COMMUNITY_FIXES_PATHS:
        try:
            if os.path.exists(p):
                doc = json.loads(open(p).read())
                fixes = doc.get("entries") or doc.get("solved") or []
                return [f for f in fixes if isinstance(f, dict)]
        except Exception:
            continue
    return []

_MEM_STOPWORDS = frozenset({
    "the", "this", "my", "your", "not", "working", "please", "how", "can",
    "why", "what", "make", "get", "run", "fix", "help", "need", "want",
    "have", "been", "is", "are", "was", "it", "on", "in", "to", "a", "an",
    "and", "or", "for", "with", "from", "into", "that", "does", "dont",
    # Generic command noise — never count these as a "problem match".
    "sudo", "apt", "apt-get", "systemctl", "service", "restart", "install",
    "update", "upgrade", "remove", "purge", "true", "false", "null", "echo",
})


def _mem_content_words(text: str) -> set:
    return set(re.findall(r'\b\w{3,}\b', (text or "").lower())) - _MEM_STOPWORDS


def _mem_overlap_score(query_words: set, problem_text: str) -> int:
    """Score a recall candidate using ONLY the problem label (never steps).

    Matching against saved shell steps caused false positives — shared tokens
    like ``sudo`` / ``systemctl`` made unrelated past sessions look similar.
    """
    if not query_words or not problem_text:
        return 0
    e_words = _mem_content_words(problem_text)
    if not e_words:
        return 0
    overlap = query_words & e_words
    score = len(overlap)
    if not score:
        return 0
    # Exact-ish: every content word from the query appears in the problem.
    if query_words <= e_words:
        return max(score, 3)
    # Otherwise require a real majority overlap (never a single shared word
    # unless the query itself is a single distinctive topic word that is also
    # the only content word of a short saved problem).
    if len(query_words) == 1:
        return score if len(e_words) <= 3 else 0
    need = max(2, math.ceil(0.6 * len(query_words)))
    return score if score >= need else 0


def _mem_recall(problem: str):
    """Look up a strong match for `problem` across local + community memory.
    Returns the best entry on a tight overlap (or exact text match), else None.
    The caller offers to re-apply the saved fix before paying for a Claude call."""
    if load_cfg().get("disable_history"):
        return None
    if not problem:
        return None
    if _is_generic_memory_prompt(problem):
        return None
    p_lower = problem.lower().strip()
    q_words = _mem_content_words(p_lower)
    if not q_words:
        return None
    local     = _mem_load().get("solved", [])
    community = _community_fixes_load()
    # Local entries win on tie — user's own machine knows its quirks best.
    candidates = [("local", e) for e in local] + [("community", e) for e in community]
    best = None
    best_score = 0
    for source, e in candidates:
        prob = (e.get("problem") or "").lower().strip()
        if not prob or not e.get("steps"):
            continue
        if _is_generic_memory_prompt(prob):
            continue
        if not _filter_fix_steps(e.get("steps") or []):
            continue
        if prob == p_lower:
            return {"source": source, "entry": e, "score": 999}
        score = _mem_overlap_score(q_words, prob)
        if score > best_score:
            best_score = score
            best = {"source": source, "entry": e, "score": score}
    return best if best and best_score >= 2 else None

def _mem_apply_recalled(recalled: dict) -> bool:
    """Run the steps from a recalled fix. Returns True if every step exits 0.
    On failure we fall back to the normal Claude-driven loop in fix_engine."""
    entry  = recalled["entry"]
    source = recalled["source"]
    steps  = _filter_fix_steps(entry.get("steps", []))
    if not steps:
        warn("Saved memory entry is only diagnostic (not a real fix) — skipping it.")
        return False
    # Safety: recalled steps run through run_cmd_live directly, so apply the SAME
    # hard-block every other execution path uses. If any stored step is dangerous
    # (even a maintainer-curated community fix could be mismatched to this system),
    # skip the saved fix entirely and let the AI re-plan under its per-step gate.
    dangerous = [c for c in steps if is_dangerous(c)]
    if dangerous:
        warn("Saved fix contains a command flagged as dangerous on this system — "
             "skipping it and asking the AI fresh (with per-step confirmation).")
        return False
    src_label = "your own past fix" if source == "local" else "the community knowledge base"
    print(f"\n  {GOLD}{BOLD}🧞 Genie Memory{R}")
    print(f"  {DIM}I've solved a similar problem before (from {src_label}).{R}")
    print(f"  {DIM}Saved fix:{R}")
    for i, c in enumerate(steps, 1):
        print(f"    {DIM}{i}. $ {c}{R}")
    try:
        ans = _safe_input(f"\n  Apply this saved fix? [{C('Y',GREEN,BOLD)}/n] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    if ans in ("n", "no"):
        info("Skipping saved fix — asking the AI fresh.")
        return False

    sudo_pw = None
    all_ok = True
    for i, cmd in enumerate(steps, 1):
        if cmd.strip().startswith("sudo") and sudo_pw is None:
            try:
                sudo_pw = get_or_cache_sudo_password()
            except KeyboardInterrupt:
                return False
        print(f"\n  {CYAN}▶ [{i}/{len(steps)}] $ {cmd}{R}")
        rc, _, _ = run_cmd_live(cmd, sudo_password=sudo_pw)
        if rc != 0:
            warn(f"Saved step failed (exit {rc}) — letting the AI take over.")
            all_ok = False
            break
    if all_ok:
        # Bump hit_count on the local copy so we can see which fixes pay off.
        if source == "local":
            try:
                data = _mem_load()
                for s in data.get("solved", []):
                    if s.get("problem") == entry.get("problem"):
                        s["hit_count"] = int(s.get("hit_count", 1)) + 1
                        s["last_used"] = datetime.datetime.now().strftime("%Y-%m-%d")
                        break
                _mem_save(data)
            except Exception:
                pass
        # Cache the last successful recall so `share-fix` knows what to share.
        try:
            cfg = load_cfg()
            cfg["last_applied_fix"] = {
                "problem": entry.get("problem", ""),
                "steps":   steps,
                "source":  source,
                "ts":      datetime.datetime.now().strftime("%Y-%m-%d"),
            }
            save_cfg(cfg)
        except Exception:
            pass
        print(f"\n  {GREEN}{BOLD}✓ Fixed using saved memory — no AI call needed.{R}")
        print(f"  {DIM}Long live Linux! 🐧{R}")
        return True
    return False

def _mem_search(query: str, n: int = 3) -> list:
    """Keyword search in solved issues. Returns up to n relevant matches.

    Hint UI only — must stay strict so unrelated past sessions are not offered
    as "you had this before".
    """
    data   = _mem_load()
    solved = data.get("solved", [])
    if not solved or not query:
        return []
    if _is_generic_memory_prompt(query):
        return []
    q_words = _mem_content_words(query)
    if not q_words:
        return []
    scored = []
    for entry in solved:
        prob = entry.get("problem") or ""
        if _is_generic_memory_prompt(prob):
            continue
        score = _mem_overlap_score(q_words, prob)
        if score >= 2:
            scored.append((score, entry))
    scored.sort(key=lambda x: -x[0])
    return [e for _, e in scored[:n]]

def _mem_block() -> str:
    """Return a system-prompt block of previously solved issues for the AI."""
    data   = _mem_load()
    solved = data.get("solved", [])
    if not solved:
        return ""
    lines = []
    for e in solved[-10:]:   # last 10 resolved issues
        ts    = e.get("ts", "")
        prob  = _clean_problem_label(e.get("problem", ""))
        if not prob:
            continue
        steps = e.get("steps", [])
        step_str = " → ".join(steps[:2]) if steps else "(fix not recorded)"
        lines.append(f"  [{ts}] {prob}  →  {step_str}")
    return ("\n\nPREVIOUSLY RESOLVED ISSUES (suggest proven fixes first when "
            "the user's problem looks familiar):\n" + "\n".join(lines))

def show_history():
    """Display the last 10 interactions."""
    try:
        entries = json.loads(open(HISTORY_FILE).read())
    except Exception:
        entries = []

    print(f"\n  {BG_NAVY}{BWHITE}{BOLD}  📋 Recent History  {R}")
    if not entries:
        print(f"\n  {DIM}No history yet — use TuxGenie to fix something first!{R}\n")
        return

    recent = list(reversed(entries[-10:]))
    print()
    for i, e in enumerate(recent, 1):
        ts      = e.get("ts", "")
        task    = e.get("task", "")
        feature = e.get("feature", "")
        num_s   = f"{i}.".ljust(4)
        feat_s  = f"  {DIM}[{feature}]{R}" if feature else ""
        print(f"  {BLUE}{BOLD}{num_s}{R}  {DIM}{ts}{R}  {BOLD}{task}{R}{feat_s}")
    print()

# ── Shared safe-plan apply (Slow-PC + Phase B crisis playbooks) ───────────────

def _apply_approved_plan(plan, slog, source="playbook", *,
                         outcome_check=None):
    """Interactive y/s/a/q approval loop for [(desc, cmd, risk, reason), ...].
    Returns (applied_count, aborted, early_fixed).
    early_fixed is True when outcome_check() became true mid-plan (Wave 3).
    aborted is True on q / Ctrl+C — callers must not start AI after that."""
    if not plan:
        return 0, False, False
    applied = 0
    aborted = False
    early_fixed = False
    i = 0
    while i < len(plan):
        desc, cmd, risk, reason = plan[i]
        print(f"  {BOLD}[{i + 1}/{len(plan)}]{R}  {desc}")
        print(f"  {DIM}Why:{R} {reason}")
        print(f"  {DIM}$ {cmd}{R}")
        try:
            ans = input(f"  {BOLD}Apply this fix?{R} "
                        f"[{C('y',GREEN,BOLD)}=yes  {C('s',YELLOW,BOLD)}=skip  "
                        f"{C('a',CYAN,BOLD)}=yes to all remaining  "
                        f"{C('q',RED,BOLD)}=stop]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            aborted = True
            break
        if ans in ("q", "quit", "stop"):
            aborted = True
            break
        if ans in ("s", "skip", "n", "no"):
            print(f"  {DIM}↳ Skipped.{R}\n")
            i += 1
            continue
        apply_rest = ans in ("a", "all")
        if ans not in ("y", "yes", "") and not apply_rest:
            print(f"  {DIM}↳ Skipped.{R}\n")
            i += 1
            continue

        batch = plan[i:] if apply_rest else [plan[i]]
        sudo_pw = None
        needs_sudo = any(re.search(r"\bsudo\b", c) for _, c, _, _ in batch)
        if needs_sudo:
            try:
                sudo_pw = get_or_cache_sudo_password()
                run_cmd_live("sudo -v", sudo_password=sudo_pw, timeout=30)
            except KeyboardInterrupt:
                aborted = True
                break
        if aborted:
            break
        stop_batch = False
        for desc2, cmd2, _risk2, _reason2 in batch:
            print(f"  {CYAN}▶ Applying: {desc2}{R}")
            pw = sudo_pw if cmd2.lstrip().startswith("sudo") else None
            rc, _, _ = run_cmd_live(cmd2, sudo_password=pw, timeout=300)
            _restore_terminal()
            if rc == 0:
                ok(desc2)
                applied += 1
                slog.append({"command": cmd2, "rc": rc, "source": source})
                _action_log_append(cmd2, rc, source)
            else:
                warn(f"{desc2} — didn't complete (exit {rc}).")
                slog.append({"command": cmd2, "rc": rc, "source": source})
            # Wave 3: re-observe — stop if the user-visible outcome is already OK.
            if callable(outcome_check):
                try:
                    if outcome_check():
                        early_fixed = True
                        ok("Symptom cleared — stopping remaining steps.")
                        stop_batch = True
                        break
                except Exception:
                    pass
        if stop_batch or early_fixed:
            break
        if apply_rest:
            break
        i += 1
        print()
    return applied, aborted, early_fixed


def _handoff_ai_if_needed(backend, bctx, slog, prompt, needed,
                          done_msg="Done. Built-in fixes were enough.",
                          aborted=False):
    """AI takes over automatically only after local playbooks leave a problem.
    An explicit q / Ctrl+C means stop — never spend AI after that."""
    if aborted:
        info("Stopped. AI was not started — run this again if you want more help.")
        return False
    if not needed:
        info(done_msg)
        return False
    if not backend:
        warn("Built-in fixes didn't finish this, and no AI key is set. "
             "Add a free key in Settings if you want TuxGenie to keep going.")
        return False
    print(f"\n  {YELLOW}{BOLD}Built-in playbook didn't clear this — AI taking over.{R}")
    fix_engine(backend, BASE_SYS + _sys_ctx_block(bctx or {}),
               [{"role": "user", "content": prompt}], slog)
    return True


def _offer_optional_ai(backend, bctx, slog, prompt, needed=True, *,
                       done_msg="Done. You can re-run this anytime.",
                       aborted=False):
    """If a leftover problem remains, start AI automatically — no y/N prompt.
    aborted=True (user typed q) always skips AI."""
    return _handoff_ai_if_needed(
        backend, bctx, slog, prompt, needed, done_msg, aborted=aborted)


def _parse_failed_units(text: str) -> list:
    """Real systemd unit names from `systemctl --failed` (ignore legends)."""
    units = []
    for line in (text or "").splitlines():
        low = line.lower()
        if "loaded units listed" in low or low.startswith("legend:") or low.startswith("unit "):
            continue
        m = re.search(r"([\w@.-]+\.(?:service|socket|target|timer|mount|device|path))\b", line)
        if not m:
            continue
        name = m.group(1)
        if name not in units:
            units.append(name)
    return units


def _df_critical_full(df_text: str, threshold=90) -> bool:
    """True if /, /boot, /home, or /var is still at or above threshold."""
    critical = ("/", "/boot", "/boot/efi", "/home", "/var", "/usr")
    for line in (df_text or "").splitlines():
        m = re.search(r"(\d+)%\s+(\S+)\s*$", line)
        if m and int(m.group(1)) >= threshold and m.group(2) in critical:
            return True
    return False


def _ping_ok(text: str) -> bool:
    t = text or ""
    if "100% packet loss" in t:
        return False
    return "0% packet loss" in t or "bytes from" in t


def _nvidia_smi_ok(text: str) -> bool:
    t = text or ""
    return ("NVIDIA-SMI" in t
            and "failed" not in t.lower()
            and "not found" not in t.lower())


def _leftover_failed_units(results=None, applied=0, plan=None) -> bool:
    """Re-check systemd — leftover only if units are still failed."""
    return bool(_parse_failed_units(
        _r("systemctl --failed --plain --no-legend --no-pager 2>/dev/null")))


def _leftover_disk(results=None, applied=0, plan=None) -> bool:
    """AI only when a critical mount is still ≥90% after cleanup."""
    df = _r("df -P / /boot /boot/efi /home /var 2>/dev/null")
    return _df_critical_full(df or (results or {}).get("df") or "")


def _leftover_security(results=None, applied=0, plan=None) -> bool:
    orig = ((results or {}).get("ufw") or "").lower()
    was_off = ("inactive" in orig or "command not found" in orig
               or not orig.strip() or orig.strip() in ("(no output)", "(error)"))
    if not was_off:
        return False
    now = (_r("ufw status 2>/dev/null || true") or "").lower()
    return ("inactive" in now or "command not found" in now
            or not now.strip() or now.strip() in ("(no output)", "(error)"))


def _leftover_bluetooth(results=None, applied=0, plan=None) -> bool:
    svc = (_r("systemctl is-active bluetooth 2>/dev/null || true") or "").lower()
    rf = (_r("rfkill list bluetooth 2>/dev/null || true") or "").lower()
    return "soft blocked: yes" in rf or "active" not in svc


def _leftover_printer(results=None, applied=0, plan=None) -> bool:
    orig = ((results or {}).get("cups") or "").lower()
    if "active" in orig:
        return False
    now = (_r("systemctl is-active cups 2>/dev/null || true") or "").lower()
    return "active" not in now


def _leftover_webcam(results=None, applied=0, plan=None) -> bool:
    orig = (results or {}).get("devs") or ""
    if "/dev/video" in orig:
        return False
    now = _r("ls -l /dev/video* 2>/dev/null || true") or ""
    return "/dev/video" not in now


def _leftover_display(results=None, applied=0, plan=None) -> bool:
    now = _r("xrandr 2>/dev/null | grep ' connected' || true") or ""
    if now.strip() and now.strip() not in ("(no output)", "(error)") and "connected" in now:
        return False
    orig = ((results or {}).get("connected") or (results or {}).get("xrandr") or "")
    if "connected" not in orig:
        return True
    return bool(plan) and applied == 0


def _leftover_drivers(results=None, applied=0, plan=None) -> bool:
    fw = ((results or {}).get("fw") or "").lower()
    if "firmware" in fw and ("fail" in fw or "not found" in fw):
        return applied == 0
    return False


def _leftover_never(results=None, applied=0, plan=None) -> bool:
    """Optional tweaks (battery/TLP) are not a leftover failure."""
    return False


def _leftover_slow_pc(results=None, applied=0, plan=None) -> bool:
    if _leftover_failed_units(results, applied, plan):
        return True
    return _df_critical_full(_r("df -P / /boot /home /var 2>/dev/null") or "")


# ── Closed-loop fixer (Waves 1–5) ─────────────────────────────────────────────
# Outcome ontology + strategy ledger + reboot pending_verify + fresh AI handoff.
# Goal: beat ChatGPT on common crises by re-observing and flipping strategies.

_STRATEGY_COOLDOWN_H = 72  # hours before a failed strategy may be retried


def _strategy_ledger_load() -> dict:
    try:
        with open(STRATEGY_LEDGER) as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("attempts", {})
            data.setdefault("pending_verify", {})
            return data
    except Exception:
        pass
    return {"attempts": {}, "pending_verify": {}}


def _strategy_ledger_save(data: dict) -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(STRATEGY_LEDGER, "w") as f:
            json.dump(data, f, indent=2)
        try:
            os.chmod(STRATEGY_LEDGER, 0o600)
        except OSError:
            pass
    except Exception:
        pass


def _strategy_failed_set(kind: str) -> set:
    """Strategies for this crisis that failed recently (circuit breaker)."""
    data = _strategy_ledger_load()
    out = set()
    now = datetime.datetime.now()
    for row in (data.get("attempts") or {}).get(kind) or []:
        if row.get("ok"):
            continue
        try:
            ts = datetime.datetime.strptime(row.get("ts") or "", "%Y-%m-%dT%H:%M:%S")
        except Exception:
            continue
        age_h = (now - ts).total_seconds() / 3600.0
        if age_h <= _STRATEGY_COOLDOWN_H:
            sid = (row.get("strategy") or "").strip()
            if sid:
                out.add(sid)
    return out


def _strategy_record(kind: str, strategy: str, ok: bool, note: str = "") -> None:
    if not kind or not strategy:
        return
    data = _strategy_ledger_load()
    attempts = data.setdefault("attempts", {}).setdefault(kind, [])
    attempts.append({
        "strategy": strategy,
        "ok": bool(ok),
        "ts": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "note": (note or "")[:200],
    })
    data["attempts"][kind] = attempts[-40:]
    _strategy_ledger_save(data)


def _strategy_set_pending(kind: str, strategy: str, expect: str = "hw_gl") -> None:
    data = _strategy_ledger_load()
    data.setdefault("pending_verify", {})[kind] = {
        "strategy": strategy,
        "expect": expect,
        "ts": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _strategy_ledger_save(data)


def _strategy_clear_pending(kind: str) -> None:
    data = _strategy_ledger_load()
    pv = data.get("pending_verify") or {}
    if kind in pv:
        del pv[kind]
        data["pending_verify"] = pv
        _strategy_ledger_save(data)


def _crisis_gl_is_software_fresh() -> bool:
    """Uncached soft-GL check for outcome gates (do not trust pulse cache)."""
    global _GL_RENDERER_CACHE
    _GL_RENDERER_CACHE = None
    try:
        soft, _ = gl_renderer_info()
        return bool(soft)
    except Exception:
        return False


def _crisis_outcome_ok(kind: str, results: dict = None) -> bool:
    """Wave 1 — user-visible success, not 'package installed'."""
    results = results or {}
    if kind == "wifi":
        if _ping_ok(results.get("ping_ip") or ""):
            return True
        return _ping_ok(_r("ping -c2 -W2 8.8.8.8 2>&1 || true"))
    if kind == "nvidia":
        gpu = (results.get("gpu") or "") + (results.get("driver_k") or "")
        if not re.search(r"nvidia", gpu, re.I):
            # Fresh lspci if scan omitted GPU text.
            gpu = _r("lspci -nn 2>/dev/null | grep -iE 'VGA|3D|Display' || true")
            if not re.search(r"nvidia", gpu or "", re.I):
                return True  # not an NVIDIA machine
        # Success = hardware GL (Nouveau OR proprietary), not nvidia-smi alone.
        if not _crisis_gl_is_software_fresh():
            return True
        smi = results.get("nvidia_smi") or _r("nvidia-smi 2>&1 | head -20 || true")
        if _nvidia_smi_ok(smi) and not _crisis_gl_is_software_fresh():
            return True
        return False
    if kind == "audio":
        mute = (_r("pactl get-sink-mute @DEFAULT_SINK@ 2>/dev/null || true") or "").lower()
        if "yes" in mute:
            return False
        sinks = (_r("pactl list short sinks 2>/dev/null || true") or "").strip()
        return bool(sinks) and sinks not in ("(no output)", "(error)")
    if kind == "bad_update":
        failed = _parse_failed_units(
            _r("systemctl --failed --plain --no-legend --no-pager 2>/dev/null"))
        return not failed
    if kind == "dualboot":
        return True  # advisory playbook — leftover handled lightly
    return False


def _leftover_crisis(kind, results, applied, plan) -> bool:
    """Re-probe via outcome ontology. Skip AI when the symptom is gone."""
    results = results or {}
    try:
        # Prefer live GL / ping probes inside outcome_ok; keep GPU identity from scan.
        return not bool(_crisis_outcome_ok(kind, results))
    except Exception:
        return bool(plan) and applied == 0


def _nvidia_pick_strategy(results: dict) -> str:
    """Wave 2 — ranked strategies with circuit breaker from the ledger."""
    failed = _strategy_failed_set("nvidia")
    soft = _gl_is_software(results)
    broken = _broken_nvidia_apt_pkgs(results)
    legacy = _nvidia_legacy_max470(results)
    dkms_fail = _nvidia_dkms_build_failed(results)
    nouveau_bl = _nouveau_is_blacklisted(results)
    crisis = soft or bool(broken) or dkms_fail or nouveau_bl

    if legacy:
        if crisis:
            if "purge_nouveau" not in failed:
                return "purge_nouveau"
            if "older_kernel" not in failed:
                return "older_kernel"
            return "exhausted"
        if "rebuild_dkms" not in failed:
            return "rebuild_dkms"
        if "purge_nouveau" not in failed:
            return "purge_nouveau"
        return "exhausted"

    if broken and "clear_broken" not in failed:
        return "clear_broken"
    if "autoinstall" not in failed:
        return "autoinstall"
    return "exhausted"


def _strategy_needs_reboot(strategy: str) -> bool:
    return strategy in ("purge_nouveau", "rebuild_dkms", "clear_broken", "autoinstall")


def _crisis_check_pending_verify(kind: str) -> str:
    """Wave 4 — on start/drivers: verify after reboot. Returns status message or ''."""
    data = _strategy_ledger_load()
    pending = (data.get("pending_verify") or {}).get(kind)
    if not pending:
        return ""
    strategy = pending.get("strategy") or ""
    if _crisis_outcome_ok(kind, {}):
        _strategy_record(kind, strategy, ok=True, note="verified_after_reboot")
        _strategy_clear_pending(kind)
        _mem_record_fix(
            f"{kind} crisis ({strategy})",
            [f"strategy:{strategy}", "verified after reboot"],
        )
        return f"Verified: {kind} looks fixed after reboot ({strategy})."
    # Still broken after reboot — mark strategy failed so we flip next time.
    _strategy_record(kind, strategy, ok=False, note="still_broken_after_reboot")
    _strategy_clear_pending(kind)
    return f"Still broken after reboot — will try the next strategy for {kind}."


def _crisis_fresh_ai_prompt(kind: str, collect_fn, build_fn, bctx: dict,
                            ai_focus: str, applied: int,
                            strategies_tried: list) -> str:
    """Wave 5 — hand off with a fresh scan + strategies already tried."""
    fresh = {}
    try:
        fresh = collect_fn() or {}
    except Exception:
        fresh = {}
    data_block = "\n\n".join(f"[{k}]\n{v}" for k, v in fresh.items())
    tried = ", ".join(strategies_tried) if strategies_tried else "(none)"
    failed = ", ".join(sorted(_strategy_failed_set(kind))) or "(none)"
    return (
        f"{ai_focus}\n\n"
        f"Fresh diagnostic scan (re-collected after built-in fixes):\n\n{data_block}\n\n"
        f"{applied} safe automatic fix(es) were already applied.\n"
        f"Strategies tried this session: {tried}\n"
        f"Strategies recently failed on this machine (do NOT repeat): {failed}\n"
        f"Focus on remaining issues. Prefer safe, reversible steps. "
        f"Explain each fix in plain English. Do not reinstall a driver series "
        f"that already failed DKMS on this kernel."
    )


def _pkg_cache_clean_cmd(pm: str) -> str:
    return {
        "apt":    "sudo apt-get clean",
        "dnf":    "sudo dnf clean all && sudo dnf autoremove -y",
        "yum":    "sudo yum clean all",
        "zypper": "sudo zypper clean --all",
        "pacman": "sudo pacman -Sc --noconfirm",
        "apk":    "sudo apk cache clean",
    }.get((pm or "apt").strip(), "")


def _health_issue_collect(units: list) -> dict:
    """Extra local probes for known failed units — no AI."""
    probes = [
        ("failed_plain", "systemctl --failed --plain --no-legend --no-pager 2>/dev/null || true"),
        ("secure_boot",  "mokutil --sb-state 2>/dev/null || true"),
        ("dkms",         "dkms status 2>/dev/null || true"),
        ("vbox_mod",     "lsmod 2>/dev/null | grep -i vbox || true"),
        ("dmesg_vbox",   "dmesg 2>/dev/null | grep -iE 'vbox|secure.boot|Lockdown' | tail -20 || true"),
        ("journal_fail", "journalctl -p err -b --no-pager -n 15 2>/dev/null || true"),
    ]
    blob = " ".join(units).lower()
    if any(x in blob for x in ("virtualbox", "vbox")):
        probes.append((
            "vbox_status",
            "systemctl status virtualbox.service --no-pager -l 2>/dev/null | tail -20 || true",
        ))
    return _crisis_collect(probes)


def _known_virtualbox_plan(results: dict, bctx: dict) -> list:
    """Phase 3: VirtualBox vboxdrv + new kernel + Secure Boot."""
    plan = []
    lsmod = (results.get("vbox_mod") or "").lower()
    sb = (results.get("secure_boot") or "").lower()
    dmesg = (results.get("dmesg_vbox") or "").lower()
    pm = ((bctx or {}).get("pkg_mgr") or "apt").strip()
    if "vboxdrv" not in lsmod:
        plan.append((
            "Try loading the VirtualBox kernel module",
            "sudo modprobe vboxdrv",
            "safe",
            "virtualbox.service failed because vboxdrv did not load.",
        ))
    if pm == "apt":
        plan.append((
            "Rebuild VirtualBox drivers for this kernel (DKMS)",
            "sudo dpkg-reconfigure virtualbox-dkms || sudo /sbin/vboxconfig || true",
            "moderate",
            "A new kernel often needs VirtualBox modules rebuilt. This does not delete VMs.",
        ))
    sb_on = "enabled" in sb and "disabled" not in sb
    lockdown = "lockdown" in dmesg or "secure boot" in dmesg or "required key not available" in dmesg
    why_off = (
        "Secure Boot / kernel lockdown often blocks unsigned VirtualBox modules. "
        "If you use WinBoat or do not need VirtualBox, disabling the leftover service "
        "clears the health alert. You can re-enable it later."
        if (sb_on or lockdown) else
        "If you use WinBoat or another VM tool instead, this leftover service only "
        "creates a health alert."
    )
    plan.append((
        "Disable unused VirtualBox boot service (keeps the app installed)",
        "sudo systemctl disable --now virtualbox.service",
        "moderate",
        why_off,
    ))
    return [row for row in plan if not is_dangerous(row[1])]


def _known_failed_unit_plan(unit: str, results: dict, bctx: dict) -> list:
    """Phase 3 known-issue library for a single failed systemd unit."""
    ul = (unit or "").lower()
    if "virtualbox" in ul or ul.startswith("vbox"):
        return _known_virtualbox_plan(results, bctx)
    if ul in ("snapd.apparmor.service",):
        return [(
            "Restart snapd AppArmor helper",
            "sudo systemctl reset-failed snapd.apparmor.service; "
            "sudo systemctl restart snapd.apparmor.service",
            "safe",
            "This helper often fails once after an update and is safe to restart.",
        )]
    # Generic: one restart — never auto-disable unknown units.
    if re.match(r"^[\w@.-]+\.(?:service|socket)$", unit or ""):
        return [(
            f"Restart {unit}",
            f"sudo systemctl reset-failed {unit}; sudo systemctl restart {unit}",
            "moderate",
            f"{unit} is marked failed. A restart often clears a one-off error.",
        )]
    return []


def _health_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    seen = set()
    for unit in results.get("failed_units") or _parse_failed_units(
            results.get("failed_plain") or results.get("failed_services") or ""):
        for row in _known_failed_unit_plan(unit, results, bctx):
            key = row[1]
            if key in seen:
                continue
            seen.add(key)
            plan.append(row)
    # Full root filesystem → disk cleanup commands
    for line in (results.get("disk") or "").splitlines():
        m = re.search(r"(\d+)%\s+(/\s*$)", line)
        if m and int(m.group(1)) >= 90:
            plan.extend(_disk_build_plan(results, bctx))
            break
    return [row for row in plan if not is_dangerous(row[1])]


def _disk_playbook_collect() -> dict:
    """Fast disk probes — no `find /` (that can take minutes)."""
    return _crisis_collect([
        ("df",          "df -h -x tmpfs -x devtmpfs -x squashfs -x overlay 2>/dev/null || df -h"),
        ("boot",        "df -h /boot /boot/efi 2>/dev/null || true"),
        ("journal",     "journalctl --disk-usage 2>/dev/null || true"),
        ("pkg_cache",   "du -sh /var/cache/apt/archives /var/cache/dnf /var/cache/pacman/pkg "
                        "2>/dev/null || true"),
        ("trash",       "du -sh \"$HOME/.local/share/Trash\" 2>/dev/null || true"),
        ("home_top",    "du -hxd 1 \"$HOME\" 2>/dev/null | sort -rh | head -n 15 || true"),
        ("flatpak",     "du -sh /var/lib/flatpak \"$HOME/.local/share/flatpak\" 2>/dev/null || true"),
        ("snap",        "du -sh /var/lib/snapd 2>/dev/null || true"),
        ("snap_old",    "snap list --all 2>/dev/null | awk '/disabled/{print $1, $3}' || true"),
        ("thumbnails",  "du -sh \"$HOME/.cache/thumbnails\" \"$HOME/.cache\" 2>/dev/null || true"),
        ("kernels",     "uname -r; dpkg -l 'linux-image-*' 2>/dev/null | awk '/^ii/{print $2}' || true"),
    ])


def _disk_show_report(results: dict, bctx=None) -> None:
    section("Disk space")
    for line in (results.get("df") or "").splitlines():
        if not line.strip():
            continue
        pct = re.search(r"(\d+)%", line)
        col = RED if pct and int(pct.group(1)) >= 90 else (
            YELLOW if pct and int(pct.group(1)) >= 75 else GREEN)
        print(f"  {col}{line}{R}")
    home = (results.get("home_top") or "").strip()
    if home and home not in ("(no output)", "(error)"):
        section("Largest folders in your home (not deleted)")
        for line in home.splitlines()[:12]:
            print(f"  {line}")
        print(f"  {DIM}These are listed so you can decide — TuxGenie will not delete them.{R}")
    extras = (
        ("journal", "System logs"),
        ("pkg_cache", "Package cache"),
        ("trash", "Trash"),
        ("flatpak", "Flatpak"),
        ("snap", "Snap"),
    )
    section("Safe-to-clean areas")
    for key, label in extras:
        val = (results.get(key) or "").strip().splitlines()
        if val and val[0] not in ("(no output)", "(error)"):
            print(f"  {DIM}{label}:{R} {val[0][:90]}")


def _disk_build_plan(results: dict, bctx: dict) -> list:
    """Safe cleanup only — never home projects (Downloads, WinBoat, Aspera…)."""
    plan = []
    pm = ((bctx or {}).get("pkg_mgr") or "apt").strip()
    j_mb = _parse_size_to_mb(results.get("journal") or "")
    if j_mb is not None and j_mb > 200:
        plan.append((
            "Trim old system logs (keep last 7 days)",
            "sudo journalctl --vacuum-time=7d",
            "safe",
            f"System logs are about {j_mb:.0f} MB.",
        ))
    c_mb = _parse_size_to_mb(results.get("pkg_cache") or "")
    clean = _pkg_cache_clean_cmd(pm)
    if clean and (c_mb is None or c_mb > 80):
        plan.append((
            "Clear package cache and unused packages",
            clean,
            "safe",
            "Frees leftover downloads. Does not remove apps you still use. "
            "On Debian/Ubuntu, autoremove also drops old kernels safely.",
        ))
    trash = _parse_size_to_mb(results.get("trash") or "")
    if trash is not None and trash > 20:
        plan.append((
            "Empty the Trash",
            "rm -rf \"$HOME/.local/share/Trash/files/\"* \"$HOME/.local/share/Trash/info/\"* 2>/dev/null || true",
            "safe",
            f"Trash is about {trash:.0f} MB.",
        ))
    if shutil.which("flatpak"):
        plan.append((
            "Remove unused Flatpak runtimes",
            "flatpak uninstall --unused -y",
            "safe",
            "Old Flatpak runtimes accumulate after app updates.",
        ))
    snap_old = (results.get("snap_old") or "").strip()
    if snap_old and snap_old not in ("(no output)", "(error)"):
        plan.append((
            "Remove disabled (old) Snap revisions",
            "snap list --all 2>/dev/null | awk '/disabled/{print $1, $3}' | "
            "while read n r; do sudo snap remove \"$n\" --revision=\"$r\"; done",
            "safe",
            "Snap keeps old revisions after updates. Removing disabled ones frees space.",
        ))
    boot = results.get("boot") or ""
    for line in boot.splitlines():
        m = re.search(r"(\d+)%\s+(/boot(?:/efi)?)\s*$", line)
        if m and int(m.group(1)) >= 80 and pm == "apt":
            plan.append((
                "Remove unused old kernels (keeps the running one)",
                "sudo apt-get autoremove -y --purge",
                "moderate",
                f"{m.group(2)} is {m.group(1)}% full. Autoremove drops unused linux-image packages only.",
            ))
            break
    # de-dupe identical commands
    seen, out = set(), []
    for row in plan:
        if row[1] in seen or is_dangerous(row[1]):
            continue
        seen.add(row[1])
        out.append(row)
    return out


def _security_playbook_collect() -> dict:
    return _crisis_collect([
        ("ufw",      "ufw status 2>/dev/null || true"),
        ("ssh",      "systemctl is-active ssh sshd 2>/dev/null || true"),
        ("ssh_pw",   "grep -E '^PasswordAuthentication|^PermitRootLogin' /etc/ssh/sshd_config 2>/dev/null || true"),
        ("fail2ban", "systemctl is-active fail2ban 2>/dev/null || true"),
        ("updates",  "systemctl is-enabled unattended-upgrades 2>/dev/null || true"),
        ("apt_http", "grep -RInhE '^deb http://|^URIs: http://' /etc/apt/sources.list "
                     "/etc/apt/sources.list.d 2>/dev/null || true"),
        ("ports",    "ss -tuln 2>/dev/null | head -25 || true"),
        ("last",     "last -5 2>/dev/null || true"),
    ])


def _security_show_report(results: dict, bctx=None) -> None:
    section("Firewall")
    print(f"  {(results.get('ufw') or 'ufw not installed').splitlines()[0][:100]}")
    section("SSH")
    print(f"  active: {(results.get('ssh') or 'n/a').replace(chr(10), ' ')[:80]}")
    pw = (results.get("ssh_pw") or "").strip()
    if pw:
        for line in pw.splitlines()[:4]:
            print(f"  {line}")
    section("Listening ports")
    for line in (results.get("ports") or "").splitlines()[:12]:
        print(f"  {DIM}{line}{R}")
    http_src = (results.get("apt_http") or "").strip()
    if http_src and http_src not in ("(no output)", "(error)"):
        section("Package sources")
        print(f"  {YELLOW}These apt lines use plain http (not https):{R}")
        for line in http_src.splitlines()[:6]:
            print(f"  {DIM}{line[:120]}{R}")


def _security_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    ufw = (results.get("ufw") or "").lower()
    pm = ((bctx or {}).get("pkg_mgr") or "apt").strip()
    if "inactive" in ufw or "status: inactive" in ufw:
        plan.append((
            "Enable the Uncomplicated Firewall (UFW)",
            "sudo ufw allow OpenSSH; sudo ufw --force enable",
            "moderate",
            "Firewall is off. This turns it on and keeps SSH allowed so you are not locked out.",
        ))
    elif "command not found" in ufw or not ufw.strip() or ufw.strip() == "(no output)":
        if pm == "apt":
            plan.append((
                "Install and enable UFW",
                "sudo apt-get install -y ufw && sudo ufw allow OpenSSH && sudo ufw --force enable",
                "moderate",
                "No firewall tool found. UFW is the usual Ubuntu/Zorin/Mint choice.",
            ))
    http_src = (results.get("apt_http") or "")
    if "http://deb.anydesk.com" in http_src and pm == "apt":
        plan.append((
            "Switch the AnyDesk apt repo to https",
            "sudo grep -RIl 'http://deb.anydesk.com' /etc/apt/sources.list "
            "/etc/apt/sources.list.d | xargs -r sudo sed -i "
            "'s|http://deb.anydesk.com|https://deb.anydesk.com|g' "
            "&& sudo apt-get update -q",
            "moderate",
            "AnyDesk's apt line is still http. The signed https repo is the one "
            "that works; this only rewrites that URL.",
        ))
    upd = (results.get("updates") or "").lower()
    if pm == "apt" and "enabled" not in upd:
        plan.append((
            "Enable automatic security updates",
            "sudo apt-get install -y unattended-upgrades && "
            "sudo dpkg-reconfigure -plow unattended-upgrades || "
            "sudo systemctl enable --now unattended-upgrades",
            "safe",
            "Automatic security updates close holes without a full upgrade.",
        ))
    return [row for row in plan if not is_dangerous(row[1])]


def _display_playbook_collect() -> dict:
    return _crisis_collect([
        ("session",  "echo ${XDG_SESSION_TYPE:-unknown}"),
        ("connected","xrandr 2>/dev/null | grep ' connected' || true"),
        ("xrandr",   "xrandr 2>/dev/null | head -30 || true"),
        ("gpu",      "lspci 2>/dev/null | grep -iE 'vga|3d|display' || true"),
        ("driver",   "lspci -k 2>/dev/null | grep -A2 -iE 'vga|3d' || true"),
    ])


def _display_show_report(results: dict, bctx=None) -> None:
    section("Session")
    print(f"  {(results.get('session') or '?').strip()}")
    section("Connected displays")
    txt = results.get("connected") or results.get("xrandr") or ""
    for line in txt.splitlines()[:8]:
        print(f"  {line}")
    section("GPU")
    for line in (results.get("gpu") or "").splitlines()[:4]:
        print(f"  {line}")


def _display_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    session = (results.get("session") or "").lower()
    xr = results.get("xrandr") or ""
    if "wayland" not in session and xr.strip() and "connected" in xr:
        plan.append((
            "Re-detect monitors (xrandr --auto)",
            "xrandr --auto",
            "safe",
            "Asks every connected display to pick a working mode. Safe on X11.",
        ))
    drv = (results.get("driver") or "").lower()
    gpu = (results.get("gpu") or "").lower()
    if "nvidia" in gpu and "nouveau" in drv:
        plan.append((
            "NVIDIA is using the nouveau driver — open the NVIDIA playbook next",
            "true",
            "safe",
            "The NVIDIA crisis playbook (menu 9) installs the proper driver.",
        ))
    return [row for row in plan if row[1] != "true" and not is_dangerous(row[1])]


def _bluetooth_adapter_present(results: dict) -> bool:
    """True only when rfkill, lsusb/lspci, or bluetoothctl shows an adapter."""
    hw = (results.get("hw") or "").strip()
    if hw and hw not in ("(no output)", "(error)") and re.search(r"bluetooth|wireless", hw, re.I):
        return True
    rf = (results.get("rfkill") or "").lower()
    if "bluetooth" in rf and ("hci" in rf or "soft blocked" in rf or "hard blocked" in rf):
        return True
    show = (results.get("show") or "").lower()
    if "controller" in show or re.search(r"powered:\s*(yes|no)", show):
        return True
    return False


def _bluetooth_playbook_collect() -> dict:
    return _crisis_collect([
        ("service", "systemctl is-active bluetooth 2>/dev/null || true"),
        ("rfkill",  "rfkill list bluetooth 2>/dev/null || rfkill list 2>/dev/null || true"),
        ("hw",      "lsusb 2>/dev/null | grep -i bluetooth; lspci 2>/dev/null | grep -i bluetooth || true"),
        ("mod",     "lsmod 2>/dev/null | grep -i bluetooth || true"),
        # bluetoothctl show hangs when no adapter is present — don't wait on it.
        ("show",    "timeout 3 bluetoothctl show 2>/dev/null | head -12 || true"),
    ])


def _bluetooth_show_report(results: dict, bctx=None) -> None:
    section("Bluetooth")
    if not _bluetooth_adapter_present(results):
        print(f"  {YELLOW}No Bluetooth adapter detected.{R}")
        print(f"  {DIM}Checked rfkill, lsusb/lspci, and bluetoothctl. "
              f"Nothing to restart.{R}")
        return
    print(f"  service: {(results.get('service') or '?').strip()}")
    rf = (results.get("rfkill") or "").strip()
    if rf:
        print(f"  rfkill: {rf.splitlines()[0][:90]}")
    for line in (results.get("hw") or "").splitlines()[:3]:
        print(f"  {line}")


def _bluetooth_build_plan(results: dict, bctx: dict) -> list:
    if not _bluetooth_adapter_present(results):
        return []
    plan = []
    rf = (results.get("rfkill") or "").lower()
    if "soft blocked: yes" in rf:
        plan.append((
            "Unblock Bluetooth (rfkill)",
            "rfkill unblock bluetooth",
            "safe",
            "Bluetooth is soft-blocked.",
        ))
    svc = (results.get("service") or "").lower()
    if "active" not in svc:
        plan.append((
            "Start the Bluetooth service",
            "sudo systemctl enable --now bluetooth",
            "safe",
            "An adapter is present and the bluetooth daemon is not running.",
        ))
    show = (results.get("show") or "").lower()
    if "powered: no" in show or "powered:no" in show:
        plan.append((
            "Power on the Bluetooth adapter",
            "bluetoothctl power on",
            "safe",
            "The adapter is present but powered off.",
        ))
    # Restart only when the adapter is there and the controller query failed
    # while the service already claims to be up — a stuck stack, not a missing radio.
    if not plan and "active" in svc and (
            not show.strip() or show.strip() in ("(no output)", "(error)")):
        plan.append((
            "Restart Bluetooth stack",
            "sudo systemctl restart bluetooth",
            "safe",
            "The adapter is present but bluetoothctl could not talk to it.",
        ))
    return [row for row in plan if not is_dangerous(row[1])]


def _printer_playbook_collect() -> dict:
    return _crisis_collect([
        ("cups",     "systemctl is-active cups 2>/dev/null || true"),
        ("printers", "lpstat -p 2>/dev/null || true"),
        ("usb",      "lsusb 2>/dev/null | grep -i print || true"),
    ])


def _printer_show_report(results: dict, bctx=None) -> None:
    section("CUPS")
    print(f"  {(results.get('cups') or 'not installed').strip()}")
    section("Printers")
    pr = (results.get("printers") or "none configured").strip()
    for line in pr.splitlines()[:8]:
        print(f"  {line}")


def _printer_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    pm = ((bctx or {}).get("pkg_mgr") or "apt").strip()
    cups = (results.get("cups") or "").lower()
    if "active" not in cups:
        if pm == "apt":
            plan.append((
                "Install and start CUPS (Linux print service)",
                "sudo apt-get install -y cups && sudo systemctl enable --now cups",
                "safe",
                "CUPS is the program that talks to printers.",
            ))
        else:
            plan.append((
                "Start CUPS",
                "sudo systemctl enable --now cups",
                "safe",
                "The print service is not running.",
            ))
    return [row for row in plan if not is_dangerous(row[1])]


def _webcam_hardware_present(results: dict) -> bool:
    devs = results.get("devs") or ""
    if "/dev/video" in devs:
        return True
    v4l = (results.get("v4l") or "").strip()
    if v4l and v4l not in ("(no output)", "(error)"):
        return True
    usb = (results.get("usb") or "").strip()
    if usb and usb not in ("(no output)", "(error)") and re.search(
            r"camera|webcam|video|uvc|logitech", usb, re.I):
        return True
    return False


def _webcam_playbook_collect() -> dict:
    return _crisis_collect([
        ("devs",   "ls -l /dev/video* 2>/dev/null || true"),
        ("v4l",    "ls /sys/class/video4linux 2>/dev/null; "
                   "v4l2-ctl --list-devices 2>/dev/null | head -20 || true"),
        ("mod",    "lsmod 2>/dev/null | grep -i uvcvideo || true"),
        ("usb",    "lsusb 2>/dev/null | grep -iE 'camera|webcam|video|uvc|logitech' || true"),
        ("holder", "fuser /dev/video0 /dev/video1 2>/dev/null || true"),
    ])


def _webcam_show_report(results: dict, bctx=None) -> None:
    section("Camera devices")
    if not _webcam_hardware_present(results):
        print(f"  {YELLOW}No camera detected.{R}")
        print(f"  {DIM}Checked /dev/video*, /sys/class/video4linux, v4l2-ctl, and lsusb.{R}")
        return
    print(f"  {(results.get('devs') or 'no /dev/video* found').strip()[:120]}")
    usb = (results.get("usb") or "").strip()
    if usb and usb not in ("(no output)", "(error)"):
        for line in usb.splitlines()[:4]:
            print(f"  {line}")
    hold = (results.get("holder") or "").strip()
    if hold and hold not in ("(no output)", "(error)"):
        print(f"  {YELLOW}Another program may be using the camera:{R} {hold[:80]}")


def _webcam_build_plan(results: dict, bctx: dict) -> list:
    if not _webcam_hardware_present(results):
        return []
    plan = []
    devs = results.get("devs") or ""
    mod = (results.get("mod") or "").lower()
    # Driver only when a USB camera is visible but the device node is missing.
    if "/dev/video" not in devs and "uvcvideo" not in mod:
        plan.append((
            "Load the standard USB webcam driver (uvcvideo)",
            "sudo modprobe uvcvideo",
            "safe",
            "A USB camera is present, but no /dev/video node and uvcvideo is not loaded.",
        ))
    return [row for row in plan if not is_dangerous(row[1])]


def _battery_playbook_collect() -> dict:
    return _crisis_collect([
        ("bat",      "upower -i $(upower -e 2>/dev/null | grep battery | head -1) 2>/dev/null || true"),
        ("tlp",      "systemctl is-active tlp 2>/dev/null || true"),
        ("ppd",      "powerprofilesctl get 2>/dev/null || true"),
        ("gov",      "cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null || true"),
        ("on_ac",    "cat /sys/class/power_supply/AC*/online 2>/dev/null | head -1 || true"),
    ])


def _battery_show_report(results: dict, bctx=None) -> None:
    section("Power")
    bat = (results.get("bat") or "").strip()
    if bat and "battery" in bat.lower():
        for line in bat.splitlines():
            if re.search(r"percentage|state|time to|energy", line, re.I):
                print(f"  {line.strip()}")
    else:
        print(f"  {DIM}No battery detected (desktop) — power tweaks stay optional.{R}")
    print(f"  TLP: {(results.get('tlp') or 'n/a').strip()}  ·  "
          f"profile: {(results.get('ppd') or 'n/a').strip()}  ·  "
          f"governor: {(results.get('gov') or 'n/a').strip()}")


def _battery_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    bat = (results.get("bat") or "").lower()
    laptop = "battery" in bat and "native-path" in bat
    if not laptop and "percentage" not in bat:
        return []
    pm = ((bctx or {}).get("pkg_mgr") or "apt").strip()
    tlp = (results.get("tlp") or "").lower()
    if "active" not in tlp and pm == "apt":
        plan.append((
            "Install TLP (automatic laptop power saving)",
            "sudo apt-get install -y tlp tlp-rdw && sudo systemctl enable --now tlp",
            "safe",
            "TLP quietly reduces power use. Safe to install and forget.",
        ))
    on_ac = (results.get("on_ac") or "").strip()
    ppd = (results.get("ppd") or "").lower()
    if on_ac == "0" and "power-saver" not in ppd and shutil.which("powerprofilesctl"):
        plan.append((
            "Switch to power-saver profile (on battery)",
            "powerprofilesctl set power-saver",
            "safe",
            "You are on battery. Power-saver lowers CPU clocks.",
        ))
    return [row for row in plan if not is_dangerous(row[1])]


def _logs_playbook_collect() -> dict:
    return _crisis_collect([
        ("err",    "journalctl -p err -b --no-pager -n 25 2>/dev/null || true"),
        ("failed", "systemctl --failed --plain --no-legend --no-pager 2>/dev/null || true"),
        ("dmesg",  "dmesg -l err,crit 2>/dev/null | tail -15 || true"),
    ])


def _logs_show_report(results: dict, bctx=None) -> None:
    section("Failed services")
    units = _parse_failed_units(results.get("failed") or "")
    if units:
        for u in units:
            print(f"  {RED}{u}{R}")
    else:
        ok("No failed services")
    section("Recent errors (this boot)")
    lines = [l for l in (results.get("err") or "").splitlines() if l.strip()]
    if not lines or lines[0] in ("(no output)", "(error)"):
        print(f"  {DIM}No journal errors this boot.{R}")
    else:
        for line in lines[:18]:
            print(f"  {DIM}{line[:120]}{R}")


def _logs_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    for unit in _parse_failed_units(results.get("failed") or ""):
        plan.extend(_known_failed_unit_plan(unit, results, bctx))
    seen, out = set(), []
    for row in plan:
        if row[1] in seen or is_dangerous(row[1]):
            continue
        seen.add(row[1])
        out.append(row)
    return out


def _drivers_generic_collect() -> dict:
    return _crisis_collect([
        ("gpu",      "lspci 2>/dev/null | grep -iE 'vga|3d|display' || true"),
        ("driver",   "lspci -k 2>/dev/null | grep -A3 -iE 'vga|3d' || true"),
        ("fw",       "dmesg 2>/dev/null | grep -iE 'firmware.*(fail|error|not found)' | tail -12 || true"),
        ("wifi",     "lspci 2>/dev/null | grep -iE 'network|wireless'; lsusb 2>/dev/null | grep -iE 'wireless|wifi' || true"),
    ])


def _graphics_driver_summary(results: dict) -> str:
    """Plain note when the open driver is already the right one."""
    blob = ((results or {}).get("gpu") or "") + "\n" + ((results or {}).get("driver") or "")
    low = blob.lower()
    if "amdgpu" in low or ("amd" in low and "radeon" in low and "nvidia" not in low):
        return ("AMD graphics are using amdgpu, the open driver. "
                "No NVIDIA package is needed.")
    if "i915" in low or ("intel" in low and "vga" in low and "nvidia" not in low):
        return "Intel graphics are using the kernel driver."
    return ""


def _drivers_show_report(results: dict, bctx=None) -> None:
    section("Graphics")
    for line in (results.get("gpu") or "").splitlines()[:4]:
        print(f"  {line}")
    for line in (results.get("driver") or "").splitlines()[:8]:
        print(f"  {DIM}{line}{R}")
    note = _graphics_driver_summary(results)
    if note:
        ok(note)
    fw = (results.get("fw") or "").strip()
    if fw and fw not in ("(no output)", "(error)"):
        section("Firmware warnings")
        for line in fw.splitlines()[:8]:
            print(f"  {YELLOW}{line}{R}")


def _drivers_generic_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    pm = ((bctx or {}).get("pkg_mgr") or "apt").strip()
    fw = (results.get("fw") or "").lower()
    if ("firmware" in fw and ("fail" in fw or "not found" in fw)) and pm == "apt":
        plan.append((
            "Install Linux firmware package",
            "sudo apt-get install -y linux-firmware",
            "safe",
            "The kernel reported missing firmware. linux-firmware is the usual fix.",
        ))
    return [row for row in plan if not is_dangerous(row[1])]


def _run_local_playbook(title, collect, show, build, backend, bctx, slog,
                        source, ai_prompt, done_msg=None, leftover=None):
    """Scan → show → safe plan → AI only if leftover(results, applied, plan)."""
    hdr(title)
    print(f"\n  {CYAN}{BOLD}Scanning…{R}  {DIM}(local commands only, no AI){R}\n")
    results = collect() if collect else {}
    ok("Scan complete")
    if show:
        show(results, bctx)
    plan = build(results, bctx or {}) if build else []
    applied = 0
    if plan:
        print(f"\n  {CYAN}{BOLD}Safe fixes ready{R}  "
              f"{DIM}({len(plan)} — each shown before it runs){R}\n")
        applied, aborted, _early = _apply_approved_plan(plan, slog, source=source)
        if applied:
            print(f"\n  {GREEN}{BOLD}✓ Applied {applied} fix(es).{R}")
    else:
        info("No safe automatic fixes looked necessary from this scan.")
        aborted = False
    ctx = dict(bctx or {})
    for k, v in (results or {}).items():
        ctx[k] = str(v)[:800]
    prompt = ai_prompt
    if callable(prompt):
        prompt = prompt(results, applied)
    needed = False
    if leftover and not aborted:
        try:
            needed = bool(leftover(results, applied, plan))
        except Exception:
            needed = False
    _offer_optional_ai(
        backend, ctx, slog, prompt,
        needed=needed,
        done_msg=done_msg or "Done. You can re-run this from the menu anytime.",
        aborted=aborted,
    )
    if needed and not aborted:
        try:
            _offer_insight_after_failure(
                "playbook",
                f"Playbook leftover · {title[:60]}",
                fields={
                    "source": (source or "playbook")[:40],
                    "applied": str(applied),
                    "fix_class": "playbook_leftover",
                },
                detail=_sanitize_tb(
                    f"title={title}\nsource={source}\napplied={applied}")[:800],
            )
        except Exception:
            pass


# ── Phase B — Crisis playbooks (deterministic first, AI optional) ─────────────
# Day-1 / day-30 panics: Wi-Fi, NVIDIA, audio, broken-after-update, dual-boot.
# Same shape as Slow-PC: local scan → safe plan → approve → AI if leftover.

_WIFI_CRISIS_RE = re.compile(
    r"(?is)^\s*(?:"
    r"(?:my\s+)?(?:wifi|wi-?fi|wlan|wireless|internet|network)\s+"
    r"(?:is\s+)?(?:not\s+)?(?:working|connecting|connected|available|broken|down|dead)"
    r"|no\s+(?:wifi|wi-?fi|internet|network)"
    r"|can'?t\s+connect\s+(?:to\s+)?(?:(?:the\s+)?(?:wifi|wi-?fi|internet|network))?"
    r"|wifi\s+(?:won'?t|doesn'?t)\s+connect"
    r"|(?:wifi|internet)\s+(?:adapter|card)\s+(?:not\s+)?(?:found|detected|working)"
    r")\s*[.!?]?\s*$"
)

_NVIDIA_CRISIS_RE = re.compile(
    r"(?is)^\s*(?:"
    r"(?:my\s+)?(?:nvidia|graphics?|gpu|video\s+card)\s+"
    r"(?:driver|drivers)?\s*(?:is\s+|are\s+)?(?:not\s+)?(?:working|broken|missing|installed)?"
    r"|install\s+nvidia(?:\s+drivers?)?"
    r"|nvidia\s+(?:driver|drivers|gpu)"
    r"|screen\s+tearing"
    r"|nouveau"
    r"|proprietary\s+(?:gpu\s+)?drivers?"
    r")\s*[.!?]?\s*$"
)

_AUDIO_CRISIS_RE = re.compile(
    r"(?is)^\s*(?:"
    r"(?:my\s+)?(?:sound|audio|speaker|speakers|microphone|mic|headphones?)\s+"
    r"(?:is\s+|are\s+)?(?:not\s+)?(?:working|playing|muted|broken|detected|coming\s+out)?"
    r"|no\s+(?:sound|audio)"
    r"|can'?t\s+hear"
    r"|microphone\s+(?:not\s+)?(?:working|detected)"
    r"|pipewire|pulseaudio"
    r")\s*[.!?]?\s*$"
)

_BAD_UPDATE_RE = re.compile(
    r"(?is)^\s*(?:"
    r"(?:broken|broke|broke[ns]?)\s+after\s+(?:(?:an?\s+)?(?:update|upgrade|kernel\s+update))"
    r"|(?:system|pc|computer|linux)\s+(?:broke|broken|won'?t\s+boot|doesn'?t\s+boot)\s+after\s+(?:update|upgrade)"
    r"|after\s+(?:the\s+)?(?:last\s+)?(?:update|upgrade).{0,40}(?:broke|broken|slow|wifi|boot|kernel)"
    r"|(?:bad|broken)\s+kernel"
    r"|boot\s+(?:loop|failed|failure|won'?t\s+start)"
    r"|grub\s+(?:rescue|error|broken|missing)"
    r")\s*[.!?]?\s*$"
)

_DUALBOOT_RE = re.compile(
    r"(?is)^\s*(?:"
    r"dual[\s-]?boot"
    r"|windows\s+(?:is\s+)?(?:missing|gone|not\s+(?:showing|in\s+grub|booting))"
    r"|can'?t\s+(?:boot|see)\s+windows"
    r"|grub\s+(?:doesn'?t|won'?t)\s+(?:show|detect)\s+windows"
    r"|(?:wrong|incorrect)\s+time\s+after\s+(?:dual[\s-]?boot|windows|reboot)"
    r"|clock\s+(?:wrong|skew|off)\s+after\s+windows"
    r"|os-?prober"
    r")\s*[.!?]?\s*$"
)

# Everyday DNS / hostname failures — route to the network playbook, not AI first.
_DNS_CRISIS_RE = re.compile(
    r"(?is)^\s*(?:"
    r"(?:dns|hostname|name\s+resolution).{0,40}(?:not\s+)?(?:working|failing|failed|broken)"
    r"|can'?t\s+resolve(?:\s+(?:hostnames?|domains?|dns))?"
    r"|temporary\s+failure\s+in\s+name\s+resolution"
    r"|wrong\s+dns"
    r"|dns\s+(?:server|servers?)\s+(?:not\s+)?(?:working|responding)"
    r")\s*[.!?]?\s*$"
)

# Wrong clock without dual-boot context — enable NTP (most common Linux fix).
_TIME_SYNC_RE = re.compile(
    r"(?is)^\s*(?:"
    r"(?:my\s+)?(?:clock|time|system\s+time)\s+(?:is\s+)?(?:wrong|incorrect|off|skewed|slow|fast)"
    r"|(?:wrong|incorrect)\s+(?:clock|time|system\s+time)"
    r"|fix\s+(?:the\s+)?(?:clock|time)"
    r"|enable\s+ntp"
    r"|sync(?:hronize)?\s+(?:the\s+)?(?:clock|time)"
    r")\s*[.!?]?\s*$"
)


def _looks_like_wifi_crisis(text: str) -> bool:
    return bool(_WIFI_CRISIS_RE.match((text or "").strip()))


def _looks_like_nvidia_crisis(text: str) -> bool:
    return bool(_NVIDIA_CRISIS_RE.match((text or "").strip()))


def _looks_like_audio_crisis(text: str) -> bool:
    return bool(_AUDIO_CRISIS_RE.match((text or "").strip()))


def _looks_like_bad_update_crisis(text: str) -> bool:
    return bool(_BAD_UPDATE_RE.match((text or "").strip()))


def _looks_like_dualboot_crisis(text: str) -> bool:
    return bool(_DUALBOOT_RE.match((text or "").strip()))


def _looks_like_dns_crisis(text: str) -> bool:
    return bool(_DNS_CRISIS_RE.match((text or "").strip()))


def _looks_like_time_sync(text: str) -> bool:
    # Dual-boot clock phrases stay on the dual-boot playbook (RTC skew).
    if _looks_like_dualboot_crisis(text):
        return False
    return bool(_TIME_SYNC_RE.match((text or "").strip()))


def feat_time_sync(backend, bctx, slog):
    """Fix a wrong system clock via NTP — no AI needed for the common case."""
    hdr("System Clock — Sync time with the internet")
    print(f"\n  {DIM}Most “wrong time” issues are fixed by turning NTP back on.{R}")
    plan = [
        ("Show current clock / NTP status",
         "timedatectl status 2>/dev/null || timedatectl",
         "safe",
         "See whether NTP is active and what time the system thinks it is."),
        ("Enable network time sync (NTP)",
         "sudo timedatectl set-ntp true",
         "safe",
         "Asks systemd-timesyncd (or chrony) to keep the clock correct automatically."),
        ("Confirm clock after sync",
         "timedatectl status 2>/dev/null || timedatectl; date",
         "safe",
         "Verify NTP is active and the local time looks right."),
    ]
    applied, aborted, _early = _apply_approved_plan(plan, slog, source="time-sync")
    if aborted:
        info("Stopped.")
        return
    # Dual-boot machines often need local RTC — offer only when Windows is present.
    has_win = False
    try:
        _, out, _ = run_cmd(
            "ls /boot/efi/EFI 2>/dev/null | tr '[:upper:]' '[:lower:]'; "
            "grep -Eiq 'microsoft|windows' && echo yes || true",
            timeout=5,
        )
        has_win = "yes" in (out or "").lower()
    except Exception:
        has_win = False
    if has_win:
        info("Windows was detected. If the clock drifts again after rebooting into Windows, "
             "run menu 20 → Dual-boot / wrong clock (sets local RTC).")
    if applied:
        ok("Clock sync steps finished. If the time is still wrong, say "
           "“dual-boot wrong clock” or check your timezone with timedatectl.")
    else:
        info("No changes applied. You can run this again, or describe the dual-boot case.")


def _crisis_collect(probes: list) -> dict:
    """Parallel local probes — no AI. probes: [(key, shell_cmd), ...]"""
    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(run_cmd_live, cmd, None, 8): key for key, cmd in probes}
        for fut in as_completed(futures):
            key = futures[fut]
            try:
                _, stdout, stderr = fut.result()
                results[key] = (stdout.strip() or stderr.strip() or "(no output)")
            except Exception:
                results[key] = "(error)"
    return results


def _crisis_wifi_collect() -> dict:
    return _crisis_collect([
        ("nmcli_dev",   "nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status 2>/dev/null || true"),
        ("nmcli_radio", "nmcli radio 2>/dev/null || true"),
        ("rfkill",      "rfkill list 2>/dev/null || true"),
        ("ip_link",     "ip -brief link show 2>/dev/null || true"),
        ("ping_ip",     "ping -c2 -W2 8.8.8.8 2>&1 || true"),
        ("ping_dns",    "ping -c2 -W2 google.com 2>&1 || true"),
        ("resolv",      "grep -E '^nameserver' /etc/resolv.conf 2>/dev/null || true"),
        ("nm_active",   "systemctl is-active NetworkManager 2>/dev/null || true"),
        ("wifi_hw",     "lspci 2>/dev/null | grep -iE 'network|wireless|wifi'; lsusb 2>/dev/null | grep -iE 'wireless|wifi|802.11' || true"),
        ("dmesg_wifi",  "dmesg 2>/dev/null | grep -iE 'firmware|wifi|wlan|iwlwifi|ath|brcm|rtl' | tail -15 || true"),
    ])


def _crisis_wifi_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    rfkill = (results.get("rfkill") or "").lower()
    if "soft blocked: yes" in rfkill:
        plan.append((
            "Unblock Wi-Fi (rfkill soft-block)",
            "sudo rfkill unblock wifi; sudo rfkill unblock all",
            "safe",
            "Wi-Fi is soft-blocked (often airplane mode / Fn key). Unblocking re-enables the radio.",
        ))
    radio = (results.get("nmcli_radio") or "").lower()
    if "wifi" in radio and "disabled" in radio:
        plan.append((
            "Turn Wi-Fi radio on (NetworkManager)",
            "nmcli radio wifi on",
            "safe",
            "NetworkManager reports Wi-Fi radio disabled.",
        ))
    nm = (results.get("nm_active") or "").strip()
    if nm and nm != "active":
        plan.append((
            "Start NetworkManager",
            "sudo systemctl enable --now NetworkManager",
            "moderate",
            f"NetworkManager is '{nm}', not active — most desktops need it for Wi-Fi.",
        ))
    # Bring down interfaces that are DOWN
    for line in (results.get("ip_link") or "").splitlines():
        low = line.lower()
        if "wlan" in low or "wlp" in low or "wifi" in low:
            if "down" in low.split():
                iface = line.split()[0]
                if re.match(r"^[\w.-]+$", iface):
                    plan.append((
                        f"Bring interface {iface} up",
                        f"sudo ip link set {iface} up",
                        "safe",
                        f"Interface {iface} is DOWN.",
                    ))
            break
    ping_ip = results.get("ping_ip") or ""
    ping_dns = results.get("ping_dns") or ""
    ip_ok = _ping_ok(ping_ip)
    dns_ok = _ping_ok(ping_dns)
    if ip_ok and not dns_ok:
        plan.append((
            "Restart DNS resolver",
            "sudo systemctl restart systemd-resolved 2>/dev/null || "
            "sudo systemctl restart NetworkManager",
            "safe",
            "You can reach the internet by IP but DNS names fail — classic resolver glitch.",
        ))
    if not ip_ok:
        plan.append((
            "Restart NetworkManager (refresh connections)",
            "sudo systemctl restart NetworkManager",
            "moderate",
            "No ping to 8.8.8.8. Restarting NetworkManager reloads Wi-Fi connections safely.",
        ))
        plan.append((
            "Rescan Wi-Fi networks",
            "nmcli device wifi rescan 2>/dev/null; nmcli device wifi list 2>/dev/null | head -15 || true",
            "safe",
            "Forces a fresh scan so networks reappear in the list.",
        ))
    fw = (results.get("dmesg_wifi") or "").lower()
    if "firmware" in fw and ("fail" in fw or "error" in fw or "not found" in fw):
        pm = (bctx.get("pkg_mgr") or "apt").strip()
        reinstall = {
            "apt":    "sudo apt-get install -y --reinstall linux-firmware",
            "dnf":    "sudo dnf reinstall -y linux-firmware || sudo dnf install -y linux-firmware",
            "pacman": "sudo pacman -S --noconfirm linux-firmware",
            "zypper": "sudo zypper --non-interactive install -f linux-firmware || true",
        }.get(pm)
        if reinstall:
            plan.append((
                "Reinstall wireless firmware package",
                reinstall,
                "moderate",
                "Kernel logs show firmware load failures for Wi-Fi — reinstalling linux-firmware often fixes it.",
            ))
    return [row for row in plan if not is_dangerous(row[1])]


def _crisis_nvidia_collect() -> dict:
    return _crisis_collect([
        ("gpu",       "lspci -nn 2>/dev/null | grep -iE 'VGA|3D|Display' || true"),
        ("nvidia_smi","nvidia-smi 2>&1 | head -20 || true"),
        ("modules",   "lsmod 2>/dev/null | grep -iE 'nvidia|nouveau' || true"),
        ("driver_k",  "lspci -k 2>/dev/null | grep -A3 -iE 'VGA|3D|NVIDIA' || true"),
        ("ubuntu_drv","ubuntu-drivers devices 2>/dev/null | head -30 || true"),
        ("glx",       "glxinfo 2>/dev/null | grep -iE 'renderer|vendor' | head -5 || true"),
        ("secure",    "mokutil --sb-state 2>/dev/null || true"),
        # Half-configured nvidia-dkms (common on Zorin/Ubuntu after a kernel bump)
        # blocks every apt install/remove and leaves Electron apps on soft GL.
        ("dpkg_nv",   "dpkg -l 'nvidia-*' 2>/dev/null | head -40 || true"),
        ("dkms",      "dkms status 2>/dev/null | head -20 || true"),
        ("dkms_log",  "tail -n 50 /var/lib/dkms/nvidia/*/build/make.log 2>/dev/null || true"),
        ("nouveau_bl","modprobe -c 2>/dev/null | grep -E '^(blacklist|install|options)[[:space:]]+nouveau' || true; "
                      "grep -RhsE 'blacklist[[:space:]]+nouveau' /etc/modprobe.d /usr/lib/modprobe.d "
                      "/lib/modprobe.d 2>/dev/null || true"),
        ("dpkg_audit","dpkg --audit 2>/dev/null | head -20 || true"),
        ("uname",     "uname -r"),
        ("headers",   "dpkg -l \"linux-headers-$(uname -r)\" 2>/dev/null | tail -1 || true"),
    ])


def _broken_nvidia_apt_pkgs(results: dict) -> list:
    """Package names that are half-configured / broken and block apt (nvidia*)."""
    found, seen = [], set()

    def _add(name: str):
        n = (name or "").strip().rstrip("*")
        if not n or not re.fullmatch(r"nvidia[\w.+-]*", n, re.I):
            return
        if n not in seen:
            seen.add(n)
            found.append(n)

    for ln in (results.get("dpkg_nv") or "").splitlines():
        # dpkg -l: status(2) name … — second status char not 'i'/'n' = broken/half
        m = re.match(r"^([a-zA-Z]{2})\s+(nvidia[\w.+-]*)\b", ln.strip())
        if m and m.group(1)[1].lower() not in ("i", "n"):
            _add(m.group(2))
    for ln in (results.get("dpkg_audit") or "").splitlines():
        for m in re.finditer(r"\b(nvidia[\w.+-]*)\b", ln, re.I):
            _add(m.group(1))
    return found[:12]


def _gl_is_software(results: dict) -> bool:
    glx = (results.get("glx") or "").lower()
    return any(s in glx for s in ("llvmpipe", "softpipe", "swrast", "software rasterizer"))


def _nvidia_driver_series_from_text(text: str) -> list:
    """Numeric driver branches mentioned (470, 535, …)."""
    return sorted({int(n) for n in re.findall(r"nvidia-driver-(\d+)", text or "")})


def _nvidia_legacy_max470(results: dict) -> bool:
    """True when this GPU's proprietary path tops out at the 470 branch.

    GeForce GT 710 (GK208 / Kepler) is the common case on Zorin/Ubuntu: Additional
    Drivers correctly recommends nvidia-driver-470. Newer branches (535/550) do
    not support that GPU — never \"upgrade\" them away from 470.
    """
    blob = " ".join([
        results.get("gpu") or "",
        results.get("driver_k") or "",
        results.get("ubuntu_drv") or "",
        results.get("dpkg_nv") or "",
    ]).lower()
    if re.search(r"gt\s*710|gk208|kepler", blob):
        return True
    series = _nvidia_driver_series_from_text(results.get("ubuntu_drv") or "")
    if series and max(series) <= 470:
        return True
    # Installed/selected 470 with no newer recommendation listed.
    if "nvidia-driver-470" in blob:
        ud = _nvidia_driver_series_from_text(results.get("ubuntu_drv") or "")
        if not ud or max(ud) <= 470:
            return True
    return False


def _nvidia_dkms_build_failed(results: dict) -> bool:
    """True when nvidia DKMS failed to compile for this kernel."""
    blob = " ".join([
        results.get("dkms") or "",
        results.get("dkms_log") or "",
        results.get("dpkg_audit") or "",
        results.get("dpkg_nv") or "",
    ]).lower()
    needles = (
        "error!", "bad return", "build failed", "failed for",
        "half configured", "not configured", "make.log",
        "cannot find", "no such file",
    )
    return any(n in blob for n in needles)


def _nouveau_is_blacklisted(results: dict) -> bool:
    return "blacklist nouveau" in (results.get("nouveau_bl") or "").lower()


def _crisis_nvidia_plan_purge_nouveau(results: dict) -> list:
    broken = _broken_nvidia_apt_pkgs(results)
    purge_names = list(broken)
    for p in (
        "nvidia-driver-470",
        "nvidia-dkms-470",
        "nvidia-kernel-common-470",
    ):
        if p not in purge_names:
            purge_names.append(p)
    pkgs = " ".join(shlex.quote(p) for p in purge_names)
    return [
        (
            "Remove broken NVIDIA 470 so Nouveau can drive the GPU",
            f"sudo apt-get purge -y {pkgs}; "
            f"sudo dpkg --configure -a || true; "
            f"sudo apt-get -y -f install || true",
            "moderate",
            "GT 710 / Kepler: proprietary 470 failed to build for this kernel "
            "(common on Zorin 7.x). Purging the half-broken 470 stack unblocks "
            "apt and lets open-source Nouveau take over. Do NOT install 535/550.",
        ),
        (
            "Clear Nouveau blacklist left by proprietary NVIDIA",
            "sudo rm -f /etc/modprobe.d/nvidia-installer-disable-nouveau.conf "
            "/etc/modprobe.d/blacklist-nvidia-nouveau.conf "
            "/etc/modprobe.d/nvidia-graphics-drivers.conf 2>/dev/null || true; "
            "for f in /etc/modprobe.d/*.conf /usr/lib/modprobe.d/*.conf; do "
            "[ -f \"$f\" ] || continue; "
            "sudo sed -i '/blacklist[[:space:]]\\+nouveau/d' \"$f\" 2>/dev/null || true; "
            "done; "
            "modprobe -c 2>/dev/null | grep -E '^(blacklist|install)[[:space:]]+nouveau' || "
            "echo 'Nouveau not blacklisted'",
            "moderate",
            "nvidia-driver packages often leave 'blacklist nouveau'. Until that "
            "line is gone, the open driver cannot load after reboot.",
        ),
        (
            "Reinstall Mesa Nouveau stack and refresh initramfs",
            "sudo apt-get install -y --reinstall libgl1-mesa-dri libglx-mesa0 "
            "xserver-xorg-video-nouveau mesa-utils && "
            "sudo update-initramfs -u && sudo update-grub || true",
            "moderate",
            "Restores the open GL stack, then rebuilds boot images so the next "
            "boot loads Nouveau instead of a missing proprietary module.",
        ),
        (
            "Reboot required — then verify Nouveau acceleration",
            "echo 'Reboot now (sudo reboot). After login TuxGenie will auto-verify. "
            "Expect: Kernel driver nouveau, Accelerated yes, not llvmpipe. "
            "Do not install nvidia-driver-535/550 on GT 710.'",
            "safe",
            "Hardware acceleration returns only after reboot with Nouveau loaded.",
        ),
    ]


def _crisis_nvidia_build_plan(results: dict, bctx: dict) -> list:
    """Strategy-graph plan builder (Wave 2). Never infinite-reinstall 470."""
    plan = []
    gpu = (results.get("gpu") or "") + (results.get("driver_k") or "")
    if not re.search(r"nvidia", gpu, re.I):
        return []
    smi = results.get("nvidia_smi") or ""
    mods = (results.get("modules") or "").lower()
    pm = (bctx.get("pkg_mgr") or "apt").strip()
    soft = _gl_is_software(results)
    broken = _broken_nvidia_apt_pkgs(results) if pm == "apt" else []
    legacy470 = _nvidia_legacy_max470(results) if pm == "apt" else False
    nouveau_bl = _nouveau_is_blacklisted(results)

    if (
        legacy470
        and "nouveau" in mods
        and "nvidia" not in mods
        and not soft
        and not broken
        and not nouveau_bl
    ):
        return []
    nvidia_ok = (
        "NVIDIA-SMI" in smi
        and "failed" not in smi.lower()
        and "not found" not in smi.lower()
        and not soft
        and not broken
    )
    if nvidia_ok:
        return []

    if pm == "apt" and legacy470:
        strat = _nvidia_pick_strategy(results)
        results["_strategy"] = strat
        if strat == "purge_nouveau":
            plan.extend(_crisis_nvidia_plan_purge_nouveau(results))
        elif strat == "rebuild_dkms":
            kver = (results.get("uname") or "").strip() or "$(uname -r)"
            hdr_ok = "ii" in ((results.get("headers") or "")[:3])
            if not hdr_ok:
                plan.append((
                    "Install kernel headers so NVIDIA 470 DKMS can build",
                    f"sudo apt-get update -q && sudo apt-get install -y "
                    f"linux-headers-{kver} build-essential dkms",
                    "moderate",
                    "nvidia-dkms-470 must compile against this kernel.",
                ))
            plan.append((
                "Install NVIDIA 470 for this legacy GPU",
                "sudo apt-get update -q && "
                "sudo apt-get install -y nvidia-dkms-470 nvidia-driver-470 && "
                "sudo dkms autoinstall || true",
                "moderate",
                "Last proprietary driver for GT 710 / Kepler. If DKMS fails, "
                "the next strategy is Nouveau — never 535/550.",
            ))
        elif strat == "older_kernel":
            plan.append((
                "Boot an older kernel (470 may build there)",
                "echo 'From GRUB: Advanced options → previous kernel. "
                "nvidia-dkms-470 often fails on Zorin 7.0.x; an older kernel "
                "or Nouveau are the safe options. Do NOT install 535/550.'",
                "safe",
                "Circuit breaker: Nouveau already tried; next lever is kernel.",
            ))
        else:
            plan.append((
                "NVIDIA strategies exhausted — need AI / manual",
                "echo 'Built-in NVIDIA strategies were already tried on this PC. "
                "Describe what you see after reboot (glxinfo -B) for AI help.'",
                "safe",
                "All ranked strategies recently failed — escalate with fresh scan.",
            ))
    elif pm == "apt":
        strat = _nvidia_pick_strategy(results)
        results["_strategy"] = strat
        if (strat == "clear_broken" or broken) and broken:
            pkgs = " ".join(shlex.quote(p) for p in broken)
            plan.append((
                "Clear broken NVIDIA packages blocking apt",
                f"sudo apt-get -y remove --purge {pkgs} || "
                f"sudo dpkg --remove --force-remove-reinstreq {pkgs}; "
                f"sudo apt-get -y -f install || true",
                "moderate",
                "Half-configured nvidia packages block apt and leave soft GL.",
            ))
        if "driver" in (results.get("ubuntu_drv") or "").lower():
            plan.append((
                "Install Ubuntu's recommended NVIDIA driver",
                "sudo ubuntu-drivers autoinstall",
                "moderate",
                "Ubuntu detected a recommended proprietary NVIDIA driver. Reboot after.",
            ))
        else:
            plan.append((
                "Install NVIDIA driver stack (Ubuntu packages)",
                "sudo apt-get update -q && sudo apt-get install -y nvidia-driver-535 || "
                "sudo apt-get install -y nvidia-driver-550 || sudo ubuntu-drivers autoinstall",
                "moderate",
                "Installs a common proprietary NVIDIA driver. Reboot after it finishes.",
            ))
    elif pm == "dnf":
        plan.append((
            "Install NVIDIA drivers via akmod (Fedora)",
            "sudo dnf install -y akmod-nvidia xorg-x11-drv-nvidia-cuda || "
            "sudo dnf install -y akmod-nvidia",
            "moderate",
            "Fedora NVIDIA drivers (RPM Fusion may be required). Reboot after install.",
        ))
    elif pm == "pacman":
        plan.append((
            "Install NVIDIA drivers (Arch)",
            "sudo pacman -S --noconfirm nvidia nvidia-utils || "
            "sudo pacman -S --noconfirm nvidia-dkms nvidia-utils",
            "moderate",
            "Installs Arch NVIDIA packages. Reboot after install.",
        ))
    fw = {
        "apt": "sudo apt-get install -y --reinstall linux-firmware",
        "dnf": "sudo dnf reinstall -y linux-firmware || true",
        "pacman": "sudo pacman -S --noconfirm linux-firmware",
    }.get(pm)
    if fw and not plan:
        plan.append(("Reinstall linux-firmware", fw, "moderate",
                     "No clear driver package path; refreshing firmware is a safe first step."))
    if not plan:
        sb = (results.get("secure") or "").strip() or "Secure Boot state unknown"
        plan.append((
            "Show Secure Boot / next steps for NVIDIA",
            "mokutil --sb-state 2>/dev/null || true; "
            "echo 'Install your distro NVIDIA packages, then reboot. "
            "If Secure Boot is enabled, enroll the MOK key when prompted.'",
            "safe",
            f"NVIDIA GPU detected but no auto-install path for this package manager. "
            f"Secure Boot: {sb[:80]}",
        ))
    return [row for row in plan if not is_dangerous(row[1]) and row[1].strip() != "true"]


def _sound_cards_absent(results: dict) -> bool:
    """True when /proc/asound/cards was probed and shows no card.

    A missing `cards` key means the caller didn't probe — don't treat that
    as 'no hardware' (older playbook results omit it).
    """
    if "cards" not in (results or {}):
        return False
    cards = (results.get("cards") or "").strip().lower()
    if not cards or cards in ("(no output)", "(error)"):
        return True
    return "no soundcards" in cards


def _crisis_audio_collect() -> dict:
    return _crisis_collect([
        ("pipewire",  "systemctl --user is-active pipewire pipewire-pulse wireplumber 2>/dev/null || true"),
        ("pulse",     "systemctl --user is-active pulseaudio 2>/dev/null || true"),
        ("pactl_sink","pactl list short sinks 2>/dev/null || true"),
        ("pactl_src", "pactl list short sources 2>/dev/null || true"),
        ("pactl_info","pactl info 2>/dev/null | head -20 || true"),
        ("wpctl",     "wpctl status 2>/dev/null | head -40 || true"),
        ("cards",     "cat /proc/asound/cards 2>/dev/null || true"),
        ("mute",      "pactl get-sink-mute @DEFAULT_SINK@ 2>/dev/null; "
                      "pactl get-sink-volume @DEFAULT_SINK@ 2>/dev/null; "
                      "wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null || true"),
        ("groups",    "groups 2>/dev/null || true"),
    ])


def _crisis_audio_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    if _sound_cards_absent(results):
        return []
    wp = (results.get("wpctl") or "")
    sinks = results.get("pactl_sink") or ""
    # PipeWire-only desktops often have wpctl and no pactl.
    use_wp = (not sinks.strip() or sinks.strip() == "(no output)") and bool(wp.strip()) and wp.strip() not in (
        "(no output)", "(error)")
    mute = (results.get("mute") or "").lower()
    if "yes" in mute or "muted: yes" in mute or "[muted]" in mute:
        if use_wp:
            unmute_cmd = ("wpctl set-mute @DEFAULT_AUDIO_SINK@ 0; "
                          "wpctl set-volume @DEFAULT_AUDIO_SINK@ 70%")
        else:
            unmute_cmd = ("pactl set-sink-mute @DEFAULT_SINK@ 0; "
                          "pactl set-sink-volume @DEFAULT_SINK@ 70%")
        plan.append((
            "Unmute default audio output",
            unmute_cmd,
            "safe",
            "The default sink is muted or very quiet.",
        ))
    dummy = "dummy" in (sinks + "\n" + wp).lower()
    visible = sinks.strip() not in ("", "(no output)", "(error)") or (
        use_wp and "dummy" not in wp.lower())
    if not visible:
        plan.append((
            "Restart PipeWire audio stack (user session)",
            "systemctl --user restart pipewire pipewire-pulse wireplumber 2>/dev/null || "
            "systemctl --user restart pulseaudio 2>/dev/null || pulseaudio -k 2>/dev/null || true",
            "safe",
            "A sound card is present but no real sink is visible.",
        ))
    else:
        pw = (results.get("pipewire") or "")
        if "inactive" in pw or "failed" in pw:
            plan.append((
                "Start PipeWire services",
                "systemctl --user enable --now pipewire pipewire-pulse wireplumber 2>/dev/null || true",
                "safe",
                "PipeWire is not fully active for your user session.",
            ))
    if dummy:
        plan.append((
            "Dummy Output — restart PipeWire so the real card can attach",
            "systemctl --user restart pipewire pipewire-pulse wireplumber 2>/dev/null || true",
            "safe",
            "The only sink is a Dummy Output. The sound card exists; PipeWire isn't using it.",
        ))
    info = results.get("pactl_info") or ""
    default_m = re.search(r"Default Sink:\s*(\S+)", info)
    default_sink = (default_m.group(1) if default_m else "").lower()
    analog = None
    for line in (results.get("pactl_sink") or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.search(r"analog", parts[1], re.I):
            name = parts[1]
            if re.match(r"^[\w.+:-]+$", name):
                analog = name
                break
    if analog and default_sink and "hdmi" in default_sink:
        plan.append((
            "Switch default speakers from HDMI to analog",
            f"pactl set-default-sink {analog}",
            "safe",
            "Sound is going to HDMI (TV/monitor) instead of the analog jack.",
        ))
    groups = results.get("groups") or ""
    if "audio" not in groups.split() and "pipewire" not in groups:
        user = (bctx or {}).get("user") or os.environ.get("USER", "")
        if user and re.match(r"^[\w.-]+$", user):
            plan.append((
                f"Add user '{user}' to the audio group",
                f"sudo usermod -aG audio {user}",
                "moderate",
                "Your user is not in the audio group — log out/in after applying.",
            ))
    return [row for row in plan if not is_dangerous(row[1])]


def _crisis_bad_update_collect() -> dict:
    return _crisis_collect([
        ("uname",     "uname -r"),
        ("kernels",   "ls -1 /boot/vmlinuz-* 2>/dev/null | sed 's|.*/vmlinuz-||' | sort -V || true"),
        ("failed",    "systemctl --failed --no-pager 2>/dev/null | head -15 || true"),
        ("dpkg_broke","dpkg -l 2>/dev/null | grep -E '^..[^i]' | head -15 || true"),
        ("last_apt",  "grep -hE 'Upgrade:|Install:|Error:' /var/log/apt/history.log 2>/dev/null | tail -20 || true"),
        ("grub",      "grep -E '^GRUB_DEFAULT|^GRUB_TIMEOUT' /etc/default/grub 2>/dev/null || true"),
        ("firmware",  "dmesg 2>/dev/null | grep -iE 'firmware.*(fail|error|not found)' | tail -10 || true"),
        ("boot_fail", "journalctl -b -p err --no-pager 2>/dev/null | head -25 || true"),
    ])


def _crisis_bad_update_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    pm = (bctx.get("pkg_mgr") or "apt").strip()
    if pm == "apt":
        plan.append((
            "Fix interrupted / broken package installs",
            "sudo dpkg --configure -a; sudo apt-get -f install -y",
            "moderate",
            "Clears half-installed packages that often break the system after a failed upgrade.",
        ))
    elif pm == "dnf":
        plan.append((
            "Repair package database (dnf)",
            "sudo dnf check; sudo dnf distro-sync -y --setopt=deltarpm=false || true",
            "moderate",
            "Reconciles packages after a messy Fedora/RHEL update.",
        ))
    failed = results.get("failed") or ""
    if "0 loaded units listed" not in failed.lower() and ".service" in failed:
        plan.append((
            "Clear failed systemd unit flags",
            "sudo systemctl reset-failed",
            "safe",
            "Failed units clutter boot status after a bad update.",
        ))
    if results.get("firmware") and "fail" in (results.get("firmware") or "").lower():
        fw = {
            "apt": "sudo apt-get install -y --reinstall linux-firmware",
            "dnf": "sudo dnf reinstall -y linux-firmware || true",
            "pacman": "sudo pacman -S --noconfirm linux-firmware",
        }.get(pm)
        if fw:
            plan.append(("Reinstall linux-firmware", fw, "moderate",
                         "Kernel logs show firmware failures after the update."))
    kernels = [k.strip() for k in (results.get("kernels") or "").splitlines() if k.strip()]
    current = (results.get("uname") or "").strip()
    if len(kernels) >= 2 and current:
        older = [k for k in kernels if k != current]
        if older:
            prev = older[-1]
            plan.append((
                f"Show how to boot previous kernel ({prev})",
                f"echo 'At the GRUB menu: Advanced options → select kernel {prev}. "
                f"Current kernel is {current}.'",
                "safe",
                "If this boot is broken, the previous kernel in GRUB is the safest recovery — "
                "no packages removed.",
            ))
    return [row for row in plan if not is_dangerous(row[1])]


def _crisis_dualboot_collect() -> dict:
    return _crisis_collect([
        ("os_release", "cat /etc/os-release 2>/dev/null | head -8 || true"),
        ("efi",        "ls /sys/firmware/efi 2>/dev/null && echo UEFI || echo BIOS"),
        ("os_prober",  "command -v os-prober >/dev/null && os-prober 2>/dev/null || echo 'os-prober missing or no other OS'"),
        ("grub_cfg",   "grep -E 'GRUB_DISABLE_OS_PROBER|GRUB_DEFAULT|windows|Windows' /etc/default/grub 2>/dev/null || true"),
        ("efi_ents",   "efibootmgr -v 2>/dev/null | head -20 || true"),
        ("rtc",        "timedatectl 2>/dev/null | head -15 || true"),
        ("nvme",       "lsblk -f 2>/dev/null | head -30 || true"),
    ])


def _crisis_dualboot_build_plan(results: dict, bctx: dict) -> list:
    plan = []
    pm = (bctx.get("pkg_mgr") or "apt").strip()
    grub = results.get("grub_cfg") or ""
    prober = results.get("os_prober") or ""
    if "os-prober missing" in prober or not prober.strip():
        install_p = {
            "apt": "sudo apt-get install -y os-prober",
            "dnf": "sudo dnf install -y os-prober",
            "pacman": "sudo pacman -S --noconfirm os-prober",
            "zypper": "sudo zypper --non-interactive install os-prober",
        }.get(pm)
        if install_p:
            plan.append(("Install os-prober (detect Windows)", install_p, "safe",
                         "Needed so GRUB can see a Windows install."))
    if "GRUB_DISABLE_OS_PROBER=true" in grub:
        plan.append((
            "Enable os-prober in GRUB config",
            "sudo sed -i 's/^GRUB_DISABLE_OS_PROBER=true/GRUB_DISABLE_OS_PROBER=false/' /etc/default/grub",
            "moderate",
            "Ubuntu often disables os-prober; enabling it lets Windows reappear in the boot menu.",
        ))
    # Update grub after prober changes
    if pm == "apt":
        plan.append((
            "Refresh GRUB boot menu",
            "sudo update-grub",
            "moderate",
            "Regenerates grub.cfg so newly detected Windows entries show up.",
        ))
    elif pm in ("dnf", "yum"):
        plan.append((
            "Refresh GRUB boot menu",
            "sudo grub2-mkconfig -o /boot/grub2/grub.cfg 2>/dev/null || "
            "sudo grub2-mkconfig -o /boot/efi/EFI/fedora/grub.cfg",
            "moderate",
            "Regenerates the Fedora/RHEL GRUB config.",
        ))
    elif pm == "pacman":
        plan.append((
            "Refresh GRUB boot menu",
            "sudo grub-mkconfig -o /boot/grub/grub.cfg",
            "moderate",
            "Regenerates Arch GRUB config.",
        ))
    rtc = (results.get("rtc") or "").lower()
    if "rtc in local tz: yes" not in rtc and ("dual" in (results.get("os_prober") or "").lower()
            or "windows" in (results.get("os_prober") or "").lower()
            or "windows" in (results.get("efi_ents") or "").lower()):
        plan.append((
            "Fix dual-boot clock skew (use local RTC)",
            "sudo timedatectl set-local-rtc 1 --adjust-system-clock",
            "moderate",
            "Windows expects local time in the hardware clock; this stops Linux/Windows "
            "from shifting the clock on every reboot. (Set back to 0 if you leave Windows.)",
        ))
    return [row for row in plan if not is_dangerous(row[1])]


def _run_crisis_playbook(kind, backend, bctx, slog):
    """Closed-loop crisis runner (Waves 1–5).

    pending_verify → scan → outcome gate → strategy rounds with re-probe →
    user ask → fresh-scan AI handoff. Never freeze one plan forever.
    """
    catalog = {
        "wifi": (
            "Network Doctor — Wi-Fi / Internet crisis",
            _crisis_wifi_collect,
            _crisis_wifi_build_plan,
            "Focus on Wi-Fi/network connectivity. Layer by layer: radio → link → "
            "NetworkManager → gateway → DNS → internet. Prefer reversible fixes.",
        ),
        "nvidia": (
            "Driver Check — NVIDIA / GPU crisis",
            _crisis_nvidia_collect,
            _crisis_nvidia_build_plan,
            "Focus on NVIDIA/GPU drivers. Prefer distro-recommended packages. "
            "Warn that a reboot is required after driver install. "
            "Do not reinstall a DKMS series that already failed on this kernel.",
        ),
        "audio": (
            "Sound Doctor — Audio crisis",
            _crisis_audio_collect,
            _crisis_audio_build_plan,
            "Focus on PipeWire/PulseAudio/ALSA. Check mute, sinks, user groups, "
            "and Flatpak portal issues if relevant.",
        ),
        "bad_update": (
            "Boot / Update Rescue — broken after update",
            _crisis_bad_update_collect,
            _crisis_bad_update_build_plan,
            "Focus on recovery after a bad update/kernel: fix packages, firmware, "
            "failed units, and how to boot the previous kernel from GRUB. "
            "Do NOT remove the running kernel.",
        ),
        "dualboot": (
            "Dual-Boot Helper — Windows / GRUB / clock",
            _crisis_dualboot_collect,
            _crisis_dualboot_build_plan,
            "Focus on dual-boot: os-prober, GRUB Windows entry, EFI, and RTC clock skew.",
        ),
    }
    title, collect, build, ai_focus = catalog[kind]
    hdr(title)

    # Wave 4 — verify after reboot before offering another install.
    try:
        pv = _crisis_check_pending_verify(kind)
        if pv:
            if "Verified" in pv:
                ok(pv)
                if kind == "nvidia":
                    _drivers_soft_gl_followup()
                return
            warn(pv)
    except Exception:
        pass

    print(f"\n  {CYAN}{BOLD}Step 1  Scanning…{R}  {DIM}(~5 seconds, no AI){R}\n")
    results = collect()
    ok("Crisis scan complete")
    for key in list(results.keys())[:6]:
        val = (results.get(key) or "").strip()
        if val and val not in ("(no output)", "(error)"):
            print(f"  {DIM}{key}:{R} {val.splitlines()[0][:100]}")

    # Wave 1 — already healthy?
    try:
        if _crisis_outcome_ok(kind, results):
            ok("Looks healthy already — nothing to fix.")
            _strategy_clear_pending(kind)
            return
    except Exception:
        pass

    applied = 0
    aborted = False
    early_fixed = False
    strategies_tried = []
    plan = []
    max_rounds = 3

    for round_i in range(max_rounds):
        plan = build(results, bctx or {})
        if not plan:
            if round_i == 0:
                info("No safe automatic fixes looked necessary from this scan.")
            break
        strat = (results.get("_strategy") or "").strip()
        if not strat and kind == "nvidia":
            try:
                strat = _nvidia_pick_strategy(results)
            except Exception:
                strat = "plan"
        if not strat:
            strat = f"round{round_i + 1}"
        if strat in strategies_tried and strat not in ("exhausted", "plan"):
            info(f"Strategy {strat} already tried this session — stopping rounds.")
            break
        strategies_tried.append(strat)
        print(f"\n  {CYAN}{BOLD}Step 2  Safe fixes{R}  "
              f"{DIM}(round {round_i + 1}/{max_rounds} · strategy: {strat} · "
              f"{len(plan)} step(s)){R}\n")
        got, aborted, early_fixed = _apply_approved_plan(
            plan, slog, source=f"crisis-{kind}",
            outcome_check=lambda k=kind: _crisis_outcome_ok(k),
        )
        applied += got
        if aborted:
            break
        # Re-probe after the round (Wave 3).
        try:
            results = collect()
        except Exception:
            pass
        ok_now = False
        try:
            ok_now = bool(early_fixed or _crisis_outcome_ok(kind, results))
        except Exception:
            ok_now = bool(early_fixed)
        if ok_now:
            _strategy_record(kind, strat, ok=True, note="cleared_in_session")
            _strategy_clear_pending(kind)
            break
        if got and _strategy_needs_reboot(strat):
            # Do not mark failed yet — pending_verify decides after reboot.
            _strategy_set_pending(kind, strat, expect="hw_gl" if kind == "nvidia" else "ok")
            info("Reboot required — TuxGenie will verify on next start.")
            break
        if got and not ok_now:
            # Commands ran but symptom remains (no reboot pending) — flip next round.
            _strategy_record(kind, strat, ok=False, note="still_broken_after_apply")
        elif not got:
            break

    if applied:
        print(f"\n  {GREEN}{BOLD}✓ Applied {applied} fix(es).{R}  "
              f"{DIM}Reboot if drivers/GRUB/firmware were changed.{R}")

    outcome = "skip"
    if (applied or early_fixed) and not aborted:
        labels = {
            "wifi": "Wi-Fi / internet",
            "nvidia": "GPU / drivers",
            "audio": "sound",
            "bad_update": "boot / updates",
            "dualboot": "dual-boot",
        }
        outcome = _ask_did_it_work(labels.get(kind, "the problem"))
        if outcome == "yes":
            ok("Glad it's fixed. You can re-run this from the menu anytime.")
            try:
                strat = (strategies_tried[-1] if strategies_tried else "playbook")
                _mem_record_fix(
                    f"{kind} crisis",
                    [f"strategy:{strat}"] + [
                        (s.get("command") or "")[:120]
                        for s in (slog or [])[-5:]
                        if (s.get("source") or "").startswith(f"crisis-{kind}")
                    ],
                )
                _strategy_record(kind, strat, ok=True, note="user_confirmed")
                _strategy_clear_pending(kind)
            except Exception:
                pass
            if kind == "nvidia":
                _drivers_soft_gl_followup()
            return

    # Wave 5 — fresh scan + tried strategies for AI.
    prompt = _crisis_fresh_ai_prompt(
        kind, collect, build, bctx or {}, ai_focus, applied, strategies_tried)
    needed = False
    if not aborted:
        if outcome == "no":
            needed = True
        else:
            try:
                needed = bool(_leftover_crisis(kind, results, applied, plan))
            except Exception:
                needed = False
    _offer_optional_ai(
        backend, bctx or {}, slog, prompt,
        needed=needed,
        done_msg="Done. You can re-run this from the menu anytime.",
        aborted=aborted,
    )
    if needed and not aborted:
        try:
            _offer_insight_after_failure(
                f"crisis_{kind}",
                f"{kind} crisis leftover after playbook",
                fields={
                    "crisis": kind,
                    "strategies": "→".join(strategies_tried)[:120] or "none",
                    "applied": str(applied),
                    "outcome": outcome,
                    "fix_class": (
                        "user_said_no" if outcome == "no" else "crisis_leftover"),
                },
                detail=_sanitize_tb(
                    f"strategies={strategies_tried}\napplied={applied}\n"
                    f"outcome={outcome}")[:800],
            )
        except Exception:
            pass
    if kind == "nvidia":
        _drivers_soft_gl_followup()


# ── Slow-PC / Performance Boost helpers (Phase 4) ─────────────────────────────
# Natural-language "my PC is slow" must NOT burn AI tokens first. Scan locally,
# apply safe reversible fixes with approval, then optionally offer AI deep-dive.

_SLOW_PC_RE = re.compile(
    r"(?is)^\s*(?:"
    r"(?:my\s+)?(?:pc|computer|laptop|system|machine)\s+(?:is\s+)?(?:very\s+|really\s+|so\s+)?(?:slow|sluggish|laggy|lagging)"
    r"|why\s+(?:is\s+)?(?:(?:my\s+)?(?:pc|computer|laptop|system)|it)\s+(?:so\s+|very\s+)?slow"
    r"|why\s+is\s+it\s+slow"
    r"|(?:make\s+(?:my\s+)?(?:pc|computer|laptop|system|it)\s+faster)"
    r"|(?:speed\s+up\s+(?:my\s+)?(?:pc|computer|laptop|system|this\s+(?:pc|computer|machine))?)"
    r"|(?:performance\s+(?:boost|fix|issue|problem))"
    r"|(?:system\s+is\s+(?:slow|sluggish|lagging))"
    r"|it'?s\s+(?:so\s+|very\s+)?(?:slow|sluggish|laggy)"
    r")\s*[.!?]?\s*$"
)


def _looks_like_slow_pc(text: str) -> bool:
    """True when the user is asking to speed up a slow machine in plain English."""
    return bool(_SLOW_PC_RE.match((text or "").strip()))


def _parse_size_to_mb(text: str):
    """Best-effort parse of sizes like '256.0M', '1.2G', '512K' → megabytes, or None."""
    if not text:
        return None
    m = re.search(r"([\d.]+)\s*([KMGT])i?B?\b", text, re.I)
    if not m:
        return None
    try:
        n = float(m.group(1))
    except ValueError:
        return None
    unit = m.group(2).upper()
    mult = {"K": 1 / 1024, "M": 1, "G": 1024, "T": 1024 * 1024}.get(unit, 1)
    return n * mult


def _mem_total_gib(results: dict):
    """Installed RAM in GiB from meminfo or `free -h`, or None if unknown."""
    meminfo = (results or {}).get("meminfo") or ""
    m = re.search(r"MemTotal:\s+(\d+)\s*kB", meminfo, re.I)
    if m:
        return int(m.group(1)) / 1024 / 1024
    mem_row = next((ln for ln in ((results or {}).get("memory") or "").splitlines()
                    if ln.startswith("Mem:")), "")
    parts = mem_row.split()
    if len(parts) >= 2:
        mb = _parse_size_to_mb(parts[1])
        if mb:
            return mb / 1024
    return None


def _slow_pc_collect() -> dict:
    """Parallel local diagnostics — no AI. Same probe set the Performance Boost uses."""
    probes = [
        ("memory",      "free -h"),
        ("meminfo",     "grep -E 'MemTotal|MemFree|MemAvailable|SwapTotal|SwapFree|Buffers:|^Cached:' /proc/meminfo"),
        ("top_mem",     "ps aux --sort=-%mem --no-headers | head -12"),
        ("top_cpu",     "ps aux --sort=-%cpu --no-headers | head -8"),
        ("load",        "uptime"),
        ("swappiness",  "sysctl vm.swappiness"),
        ("cpu_gov",     "cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor 2>/dev/null | sort | uniq -c || echo 'no cpufreq'"),
        ("on_ac",       "cat /sys/class/power_supply/AC*/online 2>/dev/null | head -1 || echo 'desktop'"),
        ("boot_time",   "systemd-analyze 2>/dev/null | head -2"),
        ("boot_blame",  "systemd-analyze blame 2>/dev/null | head -15"),
        ("disk",        "df -h | grep -v 'tmpfs\\|udev\\|loop'"),
        ("failed_svc",  "systemctl list-units --state=failed --no-pager 2>/dev/null | head -10"),
        ("pkg_cache",   "du -sh /var/cache/apt/archives/ 2>/dev/null || du -sh /var/cache/dnf/ 2>/dev/null || du -sh /var/cache/pacman/pkg/ 2>/dev/null || true"),
        ("journal",     "journalctl --disk-usage 2>/dev/null"),
        ("zram",        "swapon --show 2>/dev/null"),
    ]
    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(run_cmd_live, cmd, None, 8): key for key, cmd in probes}
        for fut in as_completed(futures):
            key = futures[fut]
            try:
                _, stdout, stderr = fut.result()
                results[key] = (stdout.strip() or stderr.strip() or "(no output)")
            except Exception:
                results[key] = "(error)"
    return results


def _slow_pc_show_baseline(results: dict) -> None:
    mem_line = results.get("memory", "").splitlines()
    mem_row  = next((l for l in mem_line if l.startswith("Mem:")), "")
    swap_row = next((l for l in mem_line if l.startswith("Swap:")), "")
    load     = results.get("load", "").split("load average:")[-1].strip() if "load average:" in results.get("load", "") else ""
    swap_val = results.get("swappiness", "").split("=")[-1].strip()
    boot_line = next((l for l in results.get("boot_time", "").splitlines()
                      if "graphical" in l or "reached" in l or "Startup finished" in l), "")
    print(f"\n  {BOLD}Baseline:{R}")
    if mem_row:   print(f"  {DIM}RAM  {R}  {' '.join(mem_row.split()[1:6])}")
    if swap_row:  print(f"  {DIM}Swap {R}  {' '.join(swap_row.split()[1:5])}")
    if load:      print(f"  {DIM}Load {R}  {load}")
    if swap_val:  print(f"  {DIM}Swappiness {R}  {swap_val}")
    if boot_line: print(f"  {DIM}Boot {R}  {boot_line.strip()}")


def _slow_pc_build_plan(results: dict, bctx: dict) -> list:
    """Return deterministic safe fixes: [(description, command, risk, reason), ...].
    Only reversible, well-known speed tweaks — never speculative AI guesses."""
    plan = []
    pm = (bctx.get("pkg_mgr") or "apt").strip()

    # Swappiness: default 60 is too aggressive on desktops with enough RAM.
    try:
        sw = int(re.search(r"(\d+)", results.get("swappiness", "") or "0").group(1))
    except Exception:
        sw = 0
    swap_row = next((l for l in results.get("memory", "").splitlines() if l.startswith("Swap:")), "")
    # free -h: Swap: total used free — used token index 2
    swap_used = False
    if swap_row:
        parts = swap_row.split()
        if len(parts) >= 3 and parts[2] not in ("0", "0B", "0K", "0M"):
            swap_used = parts[2] != "0B"
    ram_gib = _mem_total_gib(results)
    # Under 8 GB (Mint XFCE thin clients, 6 GB desktops) a swappiness of 10
    # waits too long to use swap and the desktop freezes. Compressed zram is
    # the better lever. Machines with plenty of RAM still get swappiness 10.
    low_ram = ram_gib is not None and ram_gib < 8
    zram_on = "zram" in (results.get("zram") or "").lower()
    if low_ram and swap_used and not zram_on and pm == "apt":
        plan.append((
            "Add compressed RAM swap (zram) for this small PC",
            "sudo apt-get install -y zram-tools",
            "moderate",
            f"About {ram_gib:.0f} GB of RAM and the disk swap is already in use. "
            "zram compresses memory so a Mint XFCE / thin-client machine stays "
            "responsive. Swappiness is left as it is — dropping it to 10 on a "
            "small PC makes freezes more likely.",
        ))
    elif sw > 20 and not low_ram:
        plan.append((
            "Lower swappiness to 10 (use RAM before disk swap)",
            "echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-tuxgenie-swappiness.conf "
            ">/dev/null && sudo sysctl -p /etc/sysctl.d/99-tuxgenie-swappiness.conf",
            "safe",
            f"Swappiness is {sw} (Linux default). Lowering it makes the PC feel snappier "
            f"by preferring RAM over slow disk swap." + (" Swap is already in use." if swap_used else ""),
        ))

    # Journal vacuum if large
    j_mb = _parse_size_to_mb(results.get("journal", ""))
    if j_mb is not None and j_mb > 200:
        plan.append((
            "Trim old system logs (keep last 7 days)",
            "sudo journalctl --vacuum-time=7d",
            "safe",
            f"System logs are using about {j_mb:.0f} MB. Trimming old logs frees disk space safely.",
        ))

    # Package cache cleanup — distro-aware. Keep `clean` (no packages removed)
    # separate from `autoremove` (does remove unused packages).
    c_mb = _parse_size_to_mb(results.get("pkg_cache", ""))
    if c_mb is not None and c_mb > 200:
        clean = {
            "apt":    "sudo apt-get clean",
            "dnf":    "sudo dnf clean all",
            "yum":    "sudo yum clean all",
            "zypper": "sudo zypper clean --all",
            "pacman": "sudo pacman -Sc --noconfirm",
            "apk":    "sudo apk cache clean",
        }.get(pm)
        if clean:
            plan.append((
                "Clear old package download cache",
                clean,
                "safe",
                f"Package cache is about {c_mb:.0f} MB. Clearing downloads frees disk "
                f"without removing installed apps.",
            ))
        if pm == "apt":
            plan.append((
                "Remove packages nothing needs any more",
                "sudo apt-get autoremove -y",
                "moderate",
                "Lists and removes unused dependency packages (not your apps). "
                "Review the apt summary before confirming.",
            ))

    # NetworkManager-wait-online often adds seconds to boot
    blame = results.get("boot_blame", "") or ""
    if re.search(r"NetworkManager-wait-online\.service", blame, re.I):
        # blame lines look like: "  4.123s NetworkManager-wait-online.service"
        m = re.search(r"([\d.]+)s\s+NetworkManager-wait-online\.service", blame, re.I)
        secs = float(m.group(1)) if m else 0
        if secs >= 2.0 or m is None:
            plan.append((
                "Disable NetworkManager-wait-online (speeds up boot)",
                "sudo systemctl disable --now NetworkManager-wait-online.service",
                "moderate",
                "This service often waits several seconds at boot for a network that is already fine. "
                "Disabling it is a common safe speed-up; networking still works.",
            ))

    # CPU governor: on AC / desktop, prefer performance when stuck on powersave
    gov = (results.get("cpu_gov", "") or "").lower()
    on_ac = (results.get("on_ac", "") or "").strip()
    plugged = on_ac in ("1", "desktop", "") or "desktop" in on_ac
    if plugged and "powersave" in gov and "performance" not in gov:
        plan.append((
            "Set CPU governor to performance (plugged in / desktop)",
            "echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor >/dev/null",
            "moderate",
            "CPU is in powersave mode while on AC/desktop power. Performance mode uses full speed.",
        ))

    # Failed services — clear the red "failed" flags (safe; does not remove apps)
    failed = results.get("failed_svc", "") or ""
    has_failed_unit = bool(re.search(
        r"^\s*●?\s*[\w@.-]+\.service\b", failed, re.M | re.I))
    if has_failed_unit and "0 loaded units listed" not in failed:
        plan.append((
            "Clear failed-service flags (cosmetic + re-check)",
            "sudo systemctl reset-failed",
            "safe",
            "Some services are marked failed. Resetting the flags is safe and helps the health view; "
            "it does not delete your apps.",
        ))

    # Filter anything the danger gate would block
    return [row for row in plan if not is_dangerous(row[1])]


def feat_performance(backend, bctx, slog):
    """
    Slow-PC / Performance Boost — Phase 4 one-tap repair.

    1) Scan the system with no AI (~5s)
    2) Apply safe, reversible speed fixes deterministically (with approval)
    3) AI takes over automatically if a leftover problem is still there
    """
    hdr("Performance Boost — Speed up a slow PC")
    print(f"\n  {CYAN}{BOLD}Step 1/2  Scanning your system…{R}  {DIM}(~5 seconds, no AI){R}\n")

    results = _slow_pc_collect()
    ok("System scan complete")
    _slow_pc_show_baseline(results)

    plan = _slow_pc_build_plan(results, bctx or {})
    applied = 0
    aborted = False
    if not plan:
        info("No safe automatic speed tweaks looked necessary from this scan.")
    else:
        print(f"\n  {CYAN}{BOLD}Step 2/2  Safe speed fixes ready{R}  "
              f"{DIM}({len(plan)} — each shown before it runs){R}\n")
        applied, aborted, _early = _apply_approved_plan(plan, slog, source="slow-pc")

    if applied:
        print(f"\n  {GREEN}{BOLD}✓ Applied {applied} speed fix(es).{R}  "
              f"{DIM}Safe/reversible. A reboot can help some take full effect.{R}")

    data_block = "\n\n".join(f"[{k}]\n{v}" for k, v in results.items())
    perf_prompt = f"""Make my Linux system as fast as possible.

Here is a COMPLETE live diagnostic scan collected right now:

{data_block}

{applied} safe automatic fix(es) were already applied by TuxGenie before this AI pass.
Focus on remaining bottlenecks that still need attention.

Analyse every section above. Identify ALL remaining bottlenecks. Apply every safe, reversible fix still needed.

FIXES TO CONSIDER (only those actually still needed based on the data):
- vm.swappiness → 10 if currently >20 AND swap is being used (persist via /etc/sysctl.d/)
- Add zram compressed swap if: swap is heavily used AND no zram exists already
- CPU governor → performance if currently powersave/ondemand AND on_ac=1 (desktop/plugged in)
- Disable NetworkManager-wait-online.service if it's in boot blame taking >3s
- Disable other slow boot services (only non-critical ones — NOT ssh, ufw, cron, NetworkManager itself)
- Package-manager clean/autoremove if caches are large
- journalctl --vacuum-time=7d if journal size is >200MB

DO NOT suggest: upgrading RAM, replacing apps, reinstalling the OS.
Set needs_synthesis: true so a full before/after summary is generated."""

    needed = False
    if not aborted:
        try:
            needed = bool(_leftover_slow_pc(results, applied, plan))
        except Exception:
            needed = False
    _offer_optional_ai(
        backend, bctx or {}, slog, perf_prompt,
        needed=needed,
        done_msg="Done. Type \"my PC is slow\" anytime — or press 18 for Performance Boost.",
        aborted=aborted,
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 8b — QUICK APP CATALOG (1-30 shortcuts)
# ═══════════════════════════════════════════════════════════════════════════════

# Each entry: (id, name, category, install prompt, short description).
# The prompt is fed to the agentic engine — Claude figures out apt vs snap vs
# flatpak vs vendor repo based on the user's distro & system context.
# Keep prompts short and unambiguous; let the model resolve the install method.
APP_CATALOG = [
    # ── Browsers ─────────────────────────────────────────────────────────────
    {"id": 1,  "name": "Brave Browser",       "cat": "Browsers",       "prompt": "Install Brave Browser",                                                                                                         "desc": "Privacy-focused Chromium browser"},
    {"id": 2,  "name": "Google Chrome",       "cat": "Browsers",       "prompt": "Install Google Chrome (stable)",                                                                                                "desc": "Google's web browser"},
    {"id": 3,  "name": "Mozilla Firefox",     "cat": "Browsers",       "prompt": "Install the latest Mozilla Firefox",                                                                                            "desc": "Open-source web browser"},
    {"id": 4,  "name": "Vivaldi",             "cat": "Browsers",       "prompt": "Install Vivaldi browser",                                                                                                       "desc": "Highly customisable Chromium browser"},
    {"id": 5,  "name": "Ulaa Browser",        "cat": "Browsers",       "prompt": "Install Ulaa Browser using the official installer: wget -O /tmp/install-ulaa-browser.sh 'https://ulaa.com/release/linux/stable/install-ulaa-browser.sh?isDownload=true' && bash /tmp/install-ulaa-browser.sh", "desc": "Privacy-first Indian browser by Zoho"},
    # ── Communication ────────────────────────────────────────────────────────
    {"id": 6,  "name": "Slack",               "cat": "Communication",  "prompt": "Install the Slack desktop app",                                                                                                 "desc": "Team chat and collaboration"},
    {"id": 7,  "name": "Discord",             "cat": "Communication",  "prompt": "Install Discord desktop",                                                                                                       "desc": "Voice and text chat"},
    {"id": 8,  "name": "Telegram Desktop",    "cat": "Communication",  "prompt": "Install Telegram Desktop",                                                                                                      "desc": "Fast encrypted messenger"},
    {"id": 9,  "name": "Signal Desktop",      "cat": "Communication",  "prompt": "Install Signal Desktop from the official Signal apt repository (signal.org) on Debian/Ubuntu, or flatpak from Flathub otherwise", "desc": "Private, end-to-end encrypted messaging"},
    {"id": 10, "name": "Zoom",                "cat": "Communication",  "prompt": "Install Zoom video conferencing",                                                                                               "desc": "Video meetings"},
    {"id": 11, "name": "Microsoft Teams",     "cat": "Communication",  "prompt": "Install Microsoft Teams for Linux",                                                                                             "desc": "Microsoft's team chat"},
    {"id": 12, "name": "Rambox",              "cat": "Communication",  "prompt": "Rambox Community Edition is abandoned (last release 2022). Do not install it. Install Ferdium instead (flatpak org.ferdium.Ferdium), the maintained multi-service messenger.", "desc": "Abandoned since 2022 — installs Ferdium instead"},
    {"id": 13, "name": "Arattai",             "cat": "Communication",  "prompt": "Install Arattai (Zoho's messenger) — download the latest amd64 .deb from https://downloads.zohocdn.com/arattai-desktop/linux/ (arattai_*_amd64.deb) and install with apt/dpkg. If the .deb is missing, open https://web.arattai.in.", "desc": "Zoho's messenger (desktop + web)"},
    # ── Office & Notes ───────────────────────────────────────────────────────
    {"id": 14, "name": "LibreOffice",         "cat": "Office & Notes", "prompt": "Install the latest LibreOffice (full suite)",                                                                                   "desc": "Free office suite (Writer, Calc, Impress)"},
    {"id": 15, "name": "OnlyOffice",          "cat": "Office & Notes", "prompt": "Install OnlyOffice Desktop Editors",                                                                                            "desc": "Best MS Office format compatibility"},
    {"id": 16, "name": "WPS Office",          "cat": "Office & Notes", "prompt": "Install WPS Office",                                                                                                            "desc": "Strong .docx/.xlsx compatibility"},
    {"id": 17, "name": "Thunderbird",         "cat": "Office & Notes", "prompt": "Install Mozilla Thunderbird email client via apt on Debian/Ubuntu, dnf on Fedora, or flatpak from Flathub",                     "desc": "Full-featured email client"},
    {"id": 18, "name": "Obsidian",            "cat": "Office & Notes", "prompt": "Install Obsidian notes app — download the latest .deb from https://obsidian.md or use flatpak from Flathub",                   "desc": "Markdown notes / second brain"},
    {"id": 19, "name": "Joplin",              "cat": "Office & Notes", "prompt": "Install Joplin encrypted note-taking app using the official installer script from joplinapp.org",                               "desc": "Encrypted, cross-device note-taking"},
    {"id": 64, "name": "Zoho Mail",           "cat": "Office & Notes", "prompt": "Install Zoho Mail on Linux. Zoho does not ship an official native Linux desktop app, so install it as a PWA / web app: detect the user's installed browser (prefer Brave or Chrome, then Vivaldi/Ulaa, then Firefox), use Chromium-based --app=https://mail.zoho.com to create a standalone window, and write a /usr/share/applications/zoho-mail.desktop launcher with the Zoho Mail icon (download from https://www.zoho.com/mail/img/favicon.ico if no icon is bundled) so it appears in the application menu. Skip cleanly if no supported browser is installed.", "desc": "Zoho's professional email — installed as a PWA"},
    # ── Media ────────────────────────────────────────────────────────────────
    {"id": 20, "name": "VLC Media Player",    "cat": "Media",          "prompt": "Install VLC media player",                                                                                                      "desc": "Plays virtually any video/audio format"},
    {"id": 21, "name": "MPV",                 "cat": "Media",          "prompt": "Install MPV media player",                                                                                                      "desc": "Lightweight scriptable video player"},
    {"id": 22, "name": "Spotify",             "cat": "Media",          "prompt": "Install the Spotify desktop client",                                                                                            "desc": "Music streaming"},
    {"id": 23, "name": "Stremio",             "cat": "Media",          "prompt": "Install Stremio streaming hub — use flatpak from Flathub or download from https://www.stremio.com/downloads",                   "desc": "All-in-one streaming hub"},
    # ── Audio / Video Creation ───────────────────────────────────────────────
    {"id": 24, "name": "OBS Studio",          "cat": "AV Creation",    "prompt": "Install OBS Studio",                                                                                                            "desc": "Screen recording and live streaming"},
    {"id": 25, "name": "Kdenlive",            "cat": "AV Creation",    "prompt": "Install Kdenlive video editor via apt on Debian/Ubuntu, dnf on Fedora, or flatpak from Flathub",                               "desc": "Non-linear video editor"},
    {"id": 26, "name": "HandBrake",           "cat": "AV Creation",    "prompt": "Install HandBrake video transcoder via flatpak from Flathub or the official PPA on Ubuntu",                                    "desc": "Open-source video transcoder"},
    {"id": 27, "name": "Audacity",            "cat": "AV Creation",    "prompt": "Install Audacity",                                                                                                              "desc": "Audio editor and recorder"},
    # ── Graphics ────────────────────────────────────────────────────────────
    {"id": 28, "name": "GIMP",                "cat": "Graphics",       "prompt": "Install GIMP",                                                                                                                  "desc": "Image editor (Photoshop alternative)"},
    {"id": 29, "name": "Inkscape",            "cat": "Graphics",       "prompt": "Install Inkscape vector graphics editor via apt on Debian/Ubuntu or flatpak from Flathub",                                     "desc": "Vector graphics editor (Illustrator alternative)"},
    {"id": 30, "name": "Krita",               "cat": "Graphics",       "prompt": "Install Krita digital painting app via apt, snap, or flatpak from Flathub",                                                    "desc": "Professional digital painting"},
    {"id": 31, "name": "Darktable",           "cat": "Graphics",       "prompt": "Install Darktable RAW photo workflow software via apt on Debian/Ubuntu or flatpak from Flathub",                               "desc": "RAW photo editor (Lightroom alternative)"},
    {"id": 32, "name": "Blender",             "cat": "Graphics",       "prompt": "Install Blender 3D modelling software via snap (snap install blender --classic) or flatpak from Flathub",                     "desc": "3D modelling, animation, rendering"},
    # ── Remote Access ────────────────────────────────────────────────────────
    {"id": 33, "name": "AnyDesk",             "cat": "Remote Access",  "prompt": "Install AnyDesk remote desktop client",                                                                                         "desc": "Fast remote desktop access"},
    {"id": 34, "name": "TeamViewer",          "cat": "Remote Access",  "prompt": "Install TeamViewer remote desktop — download the official amd64 .deb from https://download.teamviewer.com/download/linux/teamviewer_amd64.deb and install with apt/dpkg. (Not on Flathub.)", "desc": "Remote desktop and support"},
    {"id": 35, "name": "RustDesk",            "cat": "Remote Access",  "prompt": "Install RustDesk",                                                                                                              "desc": "Open-source, self-hostable remote desktop"},
    # ── Developer Tools ──────────────────────────────────────────────────────
    {"id": 36, "name": "Visual Studio Code",  "cat": "Developer",      "prompt": "Install Visual Studio Code (VS Code)",                                                                                          "desc": "Microsoft's code editor"},
    {"id": 37, "name": "Sublime Text",        "cat": "Developer",      "prompt": "Install Sublime Text",                                                                                                          "desc": "Fast, minimal code editor"},
    {"id": 38, "name": "Git",                 "cat": "Developer",      "prompt": "Install Git version control via the system package manager and configure global user.name / user.email",                        "desc": "Version control system"},
    {"id": 39, "name": "Docker",              "cat": "Developer",      "prompt": "Install Docker Engine and the docker-compose plugin",                                                                           "desc": "Containers for development"},
    {"id": 40, "name": "Node.js (LTS)",       "cat": "Developer",      "prompt": "Install Node.js LTS via the official NodeSource repo",                                                                          "desc": "JavaScript runtime"},
    {"id": 41, "name": "DBeaver",             "cat": "Developer",      "prompt": "Install DBeaver Community Edition universal database GUI — download the .deb from dbeaver.io or use flatpak from Flathub",     "desc": "Universal database GUI"},
    {"id": 42, "name": "Bruno",               "cat": "Developer",      "prompt": "Install Bruno open-source API client from usebruno.com — download the .deb or use flatpak from Flathub",                       "desc": "Open-source API testing (Postman alternative)"},
    {"id": 43, "name": "Postman",             "cat": "Developer",      "prompt": "Install Postman API client",                                                                                                    "desc": "HTTP API testing tool"},
    {"id": 44, "name": "Kitty Terminal",      "cat": "Developer",      "prompt": "Install Kitty GPU-accelerated terminal using the official installer: curl -L https://sw.kovidgoyal.net/kitty/installer.sh | sh /dev/stdin", "desc": "Fast, GPU-accelerated terminal emulator"},
    {"id": 45, "name": "Lazygit",             "cat": "Developer",      "prompt": "Install Lazygit. Use apt only when `apt-cache policy lazygit` shows a real candidate; otherwise download the Linux tarball from https://github.com/jesseduffield/lazygit/releases into /usr/local/bin. Ubuntu 24.04 noble has no lazygit package.", "desc": "Terminal UI for Git"},
    # ── System Tools ─────────────────────────────────────────────────────────
    {"id": 46, "name": "Timeshift",           "cat": "System Tools",   "prompt": "Install Timeshift system snapshot tool via apt (sudo apt install timeshift) on Debian/Ubuntu or dnf on Fedora",                "desc": "System snapshots & restore (like Time Machine)"},
    {"id": 47, "name": "Stacer",              "cat": "System Tools",   "prompt": "Install Stacer system optimizer — download the latest .deb from https://github.com/oguzhaninan/Stacer/releases and install it", "desc": "System optimizer, cleaner, and monitor"},
    {"id": 48, "name": "GParted",             "cat": "System Tools",   "prompt": "Install GParted partition manager via apt (sudo apt install gparted) on Debian/Ubuntu",                                         "desc": "Graphical partition editor"},
    {"id": 49, "name": "BleachBit",           "cat": "System Tools",   "prompt": "Install BleachBit system cleaner via apt (sudo apt install bleachbit) on Debian/Ubuntu or download from bleachbit.org",         "desc": "Free disk space & protect privacy"},
    {"id": 50, "name": "Synaptic",            "cat": "System Tools",   "prompt": "Install Synaptic package manager GUI via apt (sudo apt install synaptic) on Debian/Ubuntu",                                     "desc": "GUI frontend for apt"},
    # ── Files & Sync ─────────────────────────────────────────────────────────
    {"id": 51, "name": "FileZilla",           "cat": "Files & Sync",   "prompt": "Install FileZilla FTP/SFTP client via apt (sudo apt install filezilla) on Debian/Ubuntu or the system package manager",         "desc": "FTP / SFTP / FTPS client"},
    {"id": 52, "name": "Rclone",              "cat": "Files & Sync",   "prompt": "Install Rclone cloud sync tool using the official installer: curl https://rclone.org/install.sh | sudo bash",                   "desc": "Sync files to any cloud (Drive, S3, Dropbox…)"},
    {"id": 53, "name": "Nextcloud Client",    "cat": "Files & Sync",   "prompt": "Install Nextcloud desktop sync client via apt (sudo apt install nextcloud-desktop) or flatpak from Flathub",                    "desc": "Self-hosted cloud storage sync"},
    {"id": 54, "name": "qBittorrent",         "cat": "Files & Sync",   "prompt": "Install qBittorrent via apt (sudo apt install qbittorrent) on Debian/Ubuntu",                                                   "desc": "Open-source BitTorrent client"},
    {"id": 55, "name": "KeePassXC",           "cat": "Files & Sync",   "prompt": "Install KeePassXC password manager via apt (sudo apt install keepassxc) or flatpak from Flathub",                              "desc": "Offline password manager"},
    # ── Utilities ────────────────────────────────────────────────────────────
    {"id": 56, "name": "Flameshot",           "cat": "Utilities",      "prompt": "Install Flameshot screenshot tool via apt (sudo apt install flameshot) on Debian/Ubuntu",                                       "desc": "Screenshot tool with annotation"},
    {"id": 57, "name": "CopyQ",               "cat": "Utilities",      "prompt": "Install CopyQ clipboard manager via apt (sudo apt install copyq) on Debian/Ubuntu or flatpak from Flathub",                    "desc": "Advanced clipboard manager with history"},
    {"id": 58, "name": "Ventoy",              "cat": "Utilities",      "prompt": "Install Ventoy multi-ISO bootable USB creator — download the latest release from https://github.com/ventoy/Ventoy/releases, extract and run the install script", "desc": "Create multi-boot USB drives"},
    {"id": 59, "name": "Calibre",             "cat": "Utilities",      "prompt": "Install Calibre ebook management software using the official installer: wget -nv -O- https://download.calibre-ebook.com/linux-installer.sh | sudo sh /dev/stdin", "desc": "Ebook library manager and converter"},
    {"id": 60, "name": "Steam",               "cat": "Utilities",      "prompt": "Install the Steam game client",                                                                                                 "desc": "Gaming platform with Proton (play Windows games)"},
    {"id": 61, "name": "btop / htop",         "cat": "Utilities",      "prompt": "Install btop and htop system monitors",                                                                                         "desc": "Beautiful real-time system monitors"},
    {"id": 62, "name": "neofetch",            "cat": "Utilities",      "prompt": "Install neofetch",                                                                                                              "desc": "System info banner on terminal launch"},
    {"id": 63, "name": "Dev Essentials Pack", "cat": "Utilities",      "prompt": "Install build-essential, curl, wget, git, unzip, htop, tree",                                                                  "desc": "Essential dev tools in one shot"},

    # ═══ Expanded catalog — verified install methods (2026) ═══════════════════
    # ── More Browsers ─────────────────────────────────────────────────────────
    {"id": 65, "name": "LibreWolf",           "cat": "Browsers",       "prompt": "Install LibreWolf, a privacy-hardened Firefox fork, via flatpak from Flathub (io.gitlab.librewolf-community). On Debian/Ubuntu the official extrepo/apt repo also works.", "desc": "Privacy-hardened Firefox fork"},
    {"id": 66, "name": "Zen Browser",         "cat": "Browsers",       "prompt": "Install Zen Browser, a calm Arc-style Firefox-based browser, via flatpak from Flathub: app.zen_browser.zen. Fall back to the official tarball from https://zen-browser.app.", "desc": "Beautiful Arc-style Firefox browser"},
    {"id": 67, "name": "Tor Browser",         "cat": "Browsers",       "prompt": "Install Tor Browser for anonymous browsing via flatpak from Flathub (org.torproject.torbrowser-launcher), or the distro's torbrowser-launcher package.", "desc": "Anonymous browsing over Tor"},
    {"id": 68, "name": "Microsoft Edge",      "cat": "Browsers",       "prompt": "Install Microsoft Edge (proprietary Chromium browser) from Microsoft's official repo at https://packages.microsoft.com/repos/edge — add the signing key and apt source, then install microsoft-edge-stable. Debian/Ubuntu only.", "desc": "Microsoft's Chromium browser (proprietary)"},
    # ── More Communication ─────────────────────────────────────────────────────
    {"id": 69, "name": "Element",             "cat": "Communication",  "prompt": "Install Element, a secure Matrix chat client, via flatpak from Flathub: im.riot.Riot. On Debian/Ubuntu the official element.io apt repo also works.", "desc": "Secure Matrix team chat"},
    {"id": 70, "name": "Ferdium",             "cat": "Communication",  "prompt": "Install Ferdium, an all-in-one hub that combines many messaging services, via flatpak from Flathub: org.ferdium.Ferdium.", "desc": "All-in-one messaging hub"},
    # ── More Office & Notes ─────────────────────────────────────────────────────
    {"id": 71, "name": "Logseq",              "cat": "Office & Notes", "prompt": "Install Logseq, a privacy-first outliner and knowledge base, via flatpak from Flathub: com.logseq.Logseq.", "desc": "Privacy-first outliner / knowledge base"},
    {"id": 72, "name": "Zotero",              "cat": "Office & Notes", "prompt": "Install Zotero reference and citation manager via flatpak from Flathub: org.zotero.Zotero.", "desc": "Reference & citation manager"},
    {"id": 73, "name": "Standard Notes",      "cat": "Office & Notes", "prompt": "Install Standard Notes, an encrypted note-taking app, via flatpak from Flathub: org.standardnotes.standardnotes.", "desc": "Encrypted, cross-device notes"},
    {"id": 74, "name": "Xournal++",           "cat": "Office & Notes", "prompt": "Install Xournal++ for handwritten notes and PDF annotation via apt (xournalpp) on Debian/Ubuntu, or flatpak from Flathub: com.github.xournalpp.xournalpp.", "desc": "Handwrite notes & annotate PDFs"},
    # ── More Media ──────────────────────────────────────────────────────────────
    {"id": 75, "name": "Jellyfin Media Player","cat": "Media",         "prompt": "Install Jellyfin Media Player, the desktop client for the open-source Jellyfin media server, via flatpak from Flathub: com.github.iwalton3.jellyfin-media-player.", "desc": "Desktop client for Jellyfin"},
    {"id": 76, "name": "Strawberry",          "cat": "Media",          "prompt": "Install Strawberry music player via apt (strawberry) on Debian/Ubuntu or flatpak from Flathub: org.strawberrymusicplayer.strawberry.", "desc": "Music player for audio collectors"},
    # ── More AV Creation ────────────────────────────────────────────────────────
    {"id": 77, "name": "Shotcut",             "cat": "AV Creation",    "prompt": "Install Shotcut, a cross-platform video editor, via flatpak from Flathub: org.shotcut.Shotcut.", "desc": "Free cross-platform video editor"},
    # ── More Graphics ───────────────────────────────────────────────────────────
    {"id": 78, "name": "Pinta",               "cat": "Graphics",       "prompt": "Install Pinta, a simple Paint.NET-style image editor, via flatpak from Flathub: com.github.PintaProject.Pinta.", "desc": "Simple image editor (Paint.NET-like)"},
    {"id": 79, "name": "digiKam",             "cat": "Graphics",       "prompt": "Install digiKam professional photo management via flatpak from Flathub: org.kde.digikam.", "desc": "Pro photo management suite"},
    {"id": 80, "name": "RawTherapee",         "cat": "Graphics",       "prompt": "Install RawTherapee RAW photo developer via flatpak from Flathub: com.rawtherapee.RawTherapee.", "desc": "RAW photo developer (Lightroom alt)"},
    {"id": 81, "name": "Scribus",             "cat": "Graphics",       "prompt": "Install Scribus open-source desktop publishing via apt (scribus) or flatpak from Flathub: net.scribus.Scribus.", "desc": "Desktop publishing (InDesign alt)"},
    {"id": 82, "name": "Upscayl",             "cat": "Graphics",       "prompt": "Install Upscayl, an AI image upscaler, via flatpak from Flathub: org.upscayl.Upscayl, or the AppImage from https://github.com/upscayl/upscayl/releases.", "desc": "AI image upscaler"},
    # ── More Developer Tools ────────────────────────────────────────────────────
    {"id": 83, "name": "Neovim",              "cat": "Developer",      "prompt": "Install Neovim. For the latest version prefer flatpak (io.neovim.nvim) or the official GitHub release; apt (neovim) works but may be older.", "desc": "Hyperextensible Vim-based editor"},
    {"id": 84, "name": "GitHub CLI (gh)",     "cat": "Developer",      "prompt": "Install the GitHub CLI (gh) from GitHub's official apt repo at https://cli.github.com/packages — add the signing key and apt source, then install gh. On Fedora use dnf, on Arch use pacman.", "desc": "GitHub from the command line"},
    {"id": 85, "name": "Insomnia",            "cat": "Developer",      "prompt": "Install Insomnia API client via flatpak from Flathub: rest.insomnia.Insomnia.", "desc": "REST/GraphQL API client (Postman alt)"},
    {"id": 86, "name": "Meld",                "cat": "Developer",      "prompt": "Install Meld visual diff and merge tool via apt (meld) or flatpak from Flathub: org.gnome.meld.", "desc": "Visual diff & merge tool"},
    {"id": 87, "name": "Zellij",              "cat": "Developer",      "prompt": "Install Zellij, a modern terminal workspace/multiplexer, using the official install script: bash <(curl -L https://zellij.dev/launch), or the prebuilt binary from https://github.com/zellij-org/zellij/releases placed in /usr/local/bin.", "desc": "Modern terminal workspace"},
    {"id": 88, "name": "Tabby Terminal",      "cat": "Developer",      "prompt": "Install Tabby, the open-source terminal & SSH client by Eugeny (NOT TabbyML). Download the latest amd64 .deb from https://github.com/Eugeny/tabby/releases and install it with apt/dpkg. (Not on Flathub.)", "desc": "Modern terminal & SSH client"},
    {"id": 89, "name": "JetBrains Toolbox",   "cat": "Developer",      "prompt": "Install JetBrains Toolbox (proprietary freeware manager for IntelliJ, PyCharm, etc.) — download the official tarball from https://www.jetbrains.com/toolbox-app/, extract it, and run the jetbrains-toolbox binary.", "desc": "Manager for JetBrains IDEs"},
    {"id": 90, "name": "Podman",              "cat": "Developer",      "prompt": "Install Podman, the daemonless container engine, via apt (podman) on Debian/Ubuntu or the system package manager.", "desc": "Daemonless container engine"},
    {"id": 91, "name": "Modern CLI Pack",     "cat": "Developer",      "prompt": "Install a bundle of fast modern CLI tools via the package manager: ripgrep, fd-find, bat, eza, fzf, zoxide. Note: on Debian/Ubuntu bat runs as 'batcat' and fd-find as 'fdfind'; if eza isn't in the repo, add its official repo or fetch the GitHub binary.", "desc": "ripgrep · fd · bat · eza · fzf · zoxide"},
    # ── More System Tools ───────────────────────────────────────────────────────
    {"id": 92, "name": "Flatpak + Flathub",   "cat": "System Tools",   "prompt": "Install Flatpak and enable the Flathub app store: install the flatpak package, then run flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo. Tell the user to re-login so Flathub apps appear.", "desc": "Enable the universal Flathub app store"},
    {"id": 93, "name": "GNOME Tweaks",        "cat": "System Tools",   "prompt": "Install GNOME Tweaks for advanced desktop settings via apt (gnome-tweaks) on GNOME-based systems.", "desc": "Advanced GNOME settings"},
    {"id": 94, "name": "Cockpit",             "cat": "System Tools",   "prompt": "Install Cockpit, a web-based server admin dashboard, via apt (cockpit). Afterwards tell the user to open https://localhost:9090.", "desc": "Web-based server admin dashboard"},
    {"id": 95, "name": "Fastfetch",           "cat": "System Tools",   "prompt": "Install Fastfetch. If apt has a candidate, use it. Ubuntu 24.04 noble often does not — then install the official .deb from https://github.com/fastfetch-cli/fastfetch/releases (not a Debian-only package name).", "desc": "Fast system-info banner"},
    # ── More Files & Sync ───────────────────────────────────────────────────────
    {"id": 96, "name": "Syncthing",           "cat": "Files & Sync",   "prompt": "Install Syncthing continuous file sync from the official apt repo at https://apt.syncthing.net — add the key and source, then install syncthing and enable the user service.", "desc": "Continuous peer-to-peer file sync"},
    {"id": 97, "name": "LocalSend",           "cat": "Files & Sync",   "prompt": "Install LocalSend (AirDrop-style local file sharing) via flatpak from Flathub: org.localsend.localsend_app.", "desc": "AirDrop-style local file sharing"},
    {"id": 98, "name": "Cryptomator",         "cat": "Files & Sync",   "prompt": "Install Cryptomator for encrypted cloud vaults via flatpak from Flathub: org.cryptomator.Cryptomator.", "desc": "Encrypt files before cloud upload"},
    {"id": 99, "name": "Bitwarden",           "cat": "Files & Sync",   "prompt": "Install the Bitwarden desktop password manager via flatpak from Flathub: com.bitwarden.desktop.", "desc": "Open-source password manager"},
    {"id": 100,"name": "Déjà Dup Backups",    "cat": "Files & Sync",   "prompt": "Install Déjà Dup, a simple encrypted backup tool, via apt (deja-dup) or flatpak from Flathub: org.gnome.DejaDup.", "desc": "Simple, encrypted backups"},
    # ── More Utilities ──────────────────────────────────────────────────────────
    {"id": 101,"name": "balenaEtcher",        "cat": "Utilities",      "prompt": "Install balenaEtcher to flash OS images to USB/SD cards — download the latest .deb (or AppImage) from https://github.com/balena-io/etcher/releases and install it.", "desc": "Flash OS images to USB / SD"},
    {"id": 102,"name": "Kooha",               "cat": "Utilities",      "prompt": "Install Kooha, a simple Wayland-friendly screen recorder, via flatpak from Flathub: io.github.seadve.Kooha.", "desc": "Simple screen recorder"},
    {"id": 103,"name": "Czkawka",             "cat": "Utilities",      "prompt": "Install Czkawka duplicate-file and clutter finder via flatpak from Flathub: com.github.qarmin.czkawka.", "desc": "Find duplicate files & free space"},
    {"id": 104,"name": "OnionShare",          "cat": "Utilities",      "prompt": "Install OnionShare to share files anonymously over Tor via flatpak from Flathub: org.onionshare.OnionShare, or apt (onionshare).", "desc": "Share files anonymously over Tor"},
    # ── Gaming ──────────────────────────────────────────────────────────────────
    {"id": 105,"name": "Lutris",              "cat": "Gaming",         "prompt": "Install Lutris, the open gaming platform/launcher, via flatpak from Flathub (net.lutris.Lutris) or apt (lutris).", "desc": "Open gaming platform / launcher"},
    {"id": 106,"name": "Heroic Games Launcher","cat": "Gaming",        "prompt": "Install Heroic Games Launcher (Epic, GOG, Amazon games) via flatpak from Flathub: com.heroicgameslauncher.hgl.", "desc": "Epic / GOG / Amazon games launcher"},
    {"id": 107,"name": "Bottles",             "cat": "Gaming",         "prompt": "Install Bottles to run Windows software and games via Wine, via flatpak from Flathub (the only officially supported method): com.usebottles.bottles.", "desc": "Run Windows apps/games via Wine"},
    {"id": 108,"name": "ProtonUp-Qt",         "cat": "Gaming",         "prompt": "Install ProtonUp-Qt to install and manage Proton-GE / Wine-GE compatibility tools via flatpak from Flathub: net.davidotek.pupgui2.", "desc": "Manage Proton-GE for Steam/Lutris"},
    # ── Security ────────────────────────────────────────────────────────────────
    {"id": 109,"name": "Gufw Firewall",       "cat": "Security",       "prompt": "Install Gufw, a graphical firewall (UFW) frontend, via apt (gufw). Tell the user to enable the firewall inside the app.", "desc": "Easy graphical firewall"},
    {"id": 110,"name": "ClamAV + ClamTk",     "cat": "Security",       "prompt": "Install the ClamAV antivirus engine and the ClamTk GUI via apt (clamav clamtk), then update the virus database with freshclam.", "desc": "Open-source antivirus + GUI"},
    {"id": 111,"name": "Wireshark",           "cat": "Security",       "prompt": "Install Wireshark network protocol analyzer via apt (wireshark). If prompted, allow non-root packet capture.", "desc": "Network protocol analyzer"},
    # ── Games — Free & Open-Source (all installable via Flathub; verified IDs) ──
    {"id": 112,"name": "SuperTuxKart",        "cat": "Games — Free & Open-Source", "prompt": "Install SuperTuxKart, a 3D open-source kart racer, via flatpak from Flathub: net.supertuxkart.SuperTuxKart (or apt: supertuxkart).", "desc": "3D kart racer (Mario Kart-like)"},
    {"id": 113,"name": "0 A.D.",              "cat": "Games — Free & Open-Source", "prompt": "Install 0 A.D., a free historical real-time strategy game, via flatpak from Flathub: com.play0ad.zeroad (or apt: 0ad).", "desc": "Historical RTS (Age of Empires-like)"},
    {"id": 114,"name": "Luanti (Minetest)",   "cat": "Games — Free & Open-Source", "prompt": "Install Luanti (formerly Minetest), a block-based voxel sandbox game platform, via flatpak from Flathub: org.luanti.luanti.", "desc": "Voxel sandbox (Minecraft-like)"},
    {"id": 115,"name": "Battle for Wesnoth",  "cat": "Games — Free & Open-Source", "prompt": "Install The Battle for Wesnoth, a turn-based fantasy strategy game, via flatpak from Flathub: org.wesnoth.Wesnoth (or apt: wesnoth).", "desc": "Turn-based fantasy strategy"},
    {"id": 116,"name": "Xonotic",             "cat": "Games — Free & Open-Source", "prompt": "Install Xonotic, a fast free arena first-person shooter, via flatpak from Flathub: org.xonotic.Xonotic.", "desc": "Fast arena FPS (Quake-like)"},
    {"id": 117,"name": "OpenTTD",             "cat": "Games — Free & Open-Source", "prompt": "Install OpenTTD, an open-source Transport Tycoon Deluxe, via flatpak from Flathub: org.openttd.OpenTTD (or apt: openttd).", "desc": "Transport business sim"},
    {"id": 118,"name": "Warzone 2100",        "cat": "Games — Free & Open-Source", "prompt": "Install Warzone 2100, a modernized classic 3D real-time strategy game, via flatpak from Flathub: net.wz2100.wz2100 (or apt: warzone2100).", "desc": "3D real-time strategy"},
    {"id": 119,"name": "Veloren",             "cat": "Games — Free & Open-Source", "prompt": "Install Veloren, an action-adventure voxel RPG, via flatpak from Flathub: net.veloren.veloren.", "desc": "Multiplayer voxel action-RPG"},
    {"id": 120,"name": "Mindustry",           "cat": "Games — Free & Open-Source", "prompt": "Install Mindustry, a sandbox tower-defense and factory builder, via flatpak from Flathub: com.github.Anuken.Mindustry.", "desc": "Tower-defense + factory builder"},
    {"id": 121,"name": "OpenRA",              "cat": "Games — Free & Open-Source", "prompt": "Install OpenRA, a modernized Command & Conquer-style RTS, via flatpak from Flathub: net.openra.OpenRA.", "desc": "Classic C&C-style RTS, rebuilt"},
    {"id": 122,"name": "Shattered Pixel Dungeon","cat": "Games — Free & Open-Source", "prompt": "Install Shattered Pixel Dungeon, a traditional roguelike dungeon crawler, via flatpak from Flathub: com.shatteredpixel.shatteredpixeldungeon.", "desc": "Roguelike dungeon crawler"},
    {"id": 123,"name": "SuperTux",            "cat": "Games — Free & Open-Source", "prompt": "Install SuperTux, a classic jump-and-run platformer starring Tux, via flatpak from Flathub: org.supertuxproject.SuperTux (or apt: supertux).", "desc": "2D platformer (Super Mario-like)"},
    {"id": 124,"name": "Endless Sky",         "cat": "Games — Free & Open-Source", "prompt": "Install Endless Sky, a space trading, exploration and combat game, via flatpak from Flathub: io.github.endless_sky.endless_sky (or apt: endless-sky).", "desc": "Space trading & combat"},
    {"id": 125,"name": "Hedgewars",           "cat": "Games — Free & Open-Source", "prompt": "Install Hedgewars, turn-based artillery combat, via flatpak from Flathub: org.hedgewars.Hedgewars (or apt: hedgewars).", "desc": "Turn-based artillery (Worms-like)"},
    {"id": 126,"name": "Widelands",           "cat": "Games — Free & Open-Source", "prompt": "Install Widelands, a Settlers-style economy strategy game, via flatpak from Flathub: org.widelands.Widelands (or apt: widelands).", "desc": "Settlers-style economy strategy"},
    {"id": 127,"name": "Freeciv",             "cat": "Games — Free & Open-Source", "prompt": "Install Freeciv, a Civilization-style turn-based 4X strategy game. Prefer apt (freeciv) on Debian/Ubuntu, or flatpak from Flathub using the GTK client: org.freeciv.gtk322.", "desc": "Civilization-style 4X strategy"},
    {"id": 128,"name": "Cataclysm: DDA",      "cat": "Games — Free & Open-Source", "prompt": "Install Cataclysm: Dark Days Ahead, a turn-based post-apocalyptic survival roguelike, via flatpak from Flathub: org.cataclysmdda.CataclysmDDA.", "desc": "Post-apocalyptic survival roguelike"},

    # ── Batch 2: popular apps added by user request (research-driven) ─────────
    {"id": 129,"name": "Opera",               "cat": "Browsers",       "prompt": "Install the Opera browser via its official apt repository (deb.opera.com/opera-stable), or the snap 'opera' as a fallback.", "desc": "Feature-rich Chromium browser with built-in VPN"},
    {"id": 130,"name": "Chromium",            "cat": "Browsers",       "prompt": "Install the open-source Chromium browser. On Ubuntu use 'snap install chromium'; on Debian use apt (chromium); or flatpak from Flathub: org.chromium.Chromium.", "desc": "The open-source base of Chrome"},

    {"id": 131,"name": "WhatsApp (ZapZap)",   "cat": "Communication",  "prompt": "WhatsApp has no official Linux app. Install ZapZap, a well-regarded unofficial WhatsApp desktop client, via flatpak from Flathub: com.rtosta.zapzap. Tell the user it's a community client wrapping WhatsApp Web.", "desc": "Unofficial WhatsApp desktop client"},
    {"id": 132,"name": "Session",             "cat": "Communication",  "prompt": "Install Session, the private, decentralised messenger, via flatpak from Flathub: network.loki.Session (or the official AppImage from getsession.org).", "desc": "Private, account-free messenger"},

    {"id": 133,"name": "Anki",                "cat": "Office & Notes", "prompt": "Install Anki, the spaced-repetition flashcard app, via flatpak from Flathub: net.ankiweb.Anki (or the official download from apps.ankiweb.net).", "desc": "Spaced-repetition flashcards (great for study)"},
    {"id": 134,"name": "AppFlowy",            "cat": "Office & Notes", "prompt": "Install AppFlowy, an open-source Notion alternative, via flatpak from Flathub: io.appflowy.AppFlowy (or the official .deb/AppImage from appflowy.io).", "desc": "Open-source Notion alternative"},
    {"id": 135,"name": "Foliate",             "cat": "Office & Notes", "prompt": "Install Foliate, a modern GTK e-book reader (EPUB, Kindle, PDF), via flatpak from Flathub: com.github.johnfactotum.Foliate (or apt: foliate).", "desc": "Clean e-book reader (EPUB, Kindle…)"},
    {"id": 136,"name": "Evolution",           "cat": "Office & Notes", "prompt": "Install GNOME Evolution, a full email + calendar + contacts client with Exchange support. Prefer apt (evolution, plus evolution-ews for Exchange) or flatpak from Flathub: org.gnome.Evolution.", "desc": "Email, calendar & contacts (Exchange-capable)"},

    {"id": 137,"name": "Kodi",                "cat": "Media",          "prompt": "Install Kodi, the home-theatre media center, via flatpak from Flathub: tv.kodi.Kodi (or apt: kodi).", "desc": "Home-theatre media center"},
    {"id": 138,"name": "Plex Media Server",   "cat": "Media",          "prompt": "Install Plex Media Server to stream a home media library. Add Plex's current official apt repository (https://repo.plex.tv/deb/ with PlexSign.v2.key — not the retired downloads.plex.tv/repo/deb) and install plexmediaserver, or download the .deb from plex.tv/media-server-downloads. Then tell the user to open http://localhost:32400/web to set it up.", "desc": "Stream your media library to any device"},
    {"id": 139,"name": "FreeTube",            "cat": "Media",          "prompt": "Install FreeTube, a private YouTube desktop client (no ads/tracking), via flatpak from Flathub: io.freetubeapp.FreeTube (or the official AppImage/.deb from freetubeapp.io).", "desc": "Private, ad-free YouTube client"},
    {"id": 140,"name": "Rhythmbox",           "cat": "Media",          "prompt": "Install Rhythmbox, the classic GNOME music player and library manager. Prefer apt (rhythmbox) or flatpak from Flathub: org.gnome.Rhythmbox3.", "desc": "Classic music player & library"},

    {"id": 141,"name": "DaVinci Resolve",     "cat": "AV Creation",    "prompt": "Install DaVinci Resolve (free edition), the professional video editor by Blackmagic. It is NOT in any repo: guide the user to download the free Linux build from https://www.blackmagicdesign.com/products/davinciresolve (a free registration form is required), then unzip and run the installer. On Debian/Ubuntu recommend the 'MakeResolveDeb' helper to repackage it cleanly, and mention it needs a fairly modern GPU. Be clear this is a guided manual install.", "desc": "Pro video editing/color (guided install)"},
    {"id": 142,"name": "OpenShot",            "cat": "AV Creation",    "prompt": "Install OpenShot, an easy open-source video editor, via flatpak from Flathub: org.openshot.OpenShot (or apt: openshot-qt).", "desc": "Easy open-source video editor"},
    {"id": 143,"name": "Ardour",              "cat": "AV Creation",    "prompt": "Install Ardour, a professional open-source digital audio workstation (DAW). Prefer apt (ardour) or flatpak from Flathub: org.ardour.Ardour.", "desc": "Professional audio workstation (DAW)"},
    {"id": 144,"name": "LMMS",                "cat": "AV Creation",    "prompt": "Install LMMS, a free music-production studio (beats, synths, sequencing), via flatpak from Flathub: io.lmms.LMMS (or apt: lmms).", "desc": "Free music-production studio"},

    {"id": 145,"name": "FreeCAD",             "cat": "Graphics",       "prompt": "Install FreeCAD, the open-source parametric 3D CAD modeler, via flatpak from Flathub: org.freecad.FreeCAD (or apt: freecad).", "desc": "Parametric 3D CAD modeler"},
    {"id": 146,"name": "KiCad",               "cat": "Graphics",       "prompt": "Install KiCad, the open-source electronics/PCB design suite, via flatpak from Flathub: org.kicad.KiCad (or apt: kicad).", "desc": "Electronics & PCB design (EDA)"},
    {"id": 147,"name": "drawio Desktop",      "cat": "Graphics",       "prompt": "Install draw.io Desktop (diagrams.net), for flowcharts and diagrams, via flatpak from Flathub: com.jgraph.drawio.desktop (or the .deb/AppImage from github.com/jgraph/drawio-desktop/releases).", "desc": "Diagrams & flowcharts (offline)"},
    {"id": 148,"name": "Pencil2D",            "cat": "Graphics",       "prompt": "Install Pencil2D, a simple 2D hand-drawn animation tool, via flatpak from Flathub: org.pencil2d.Pencil2D (or the official AppImage from pencil2d.org).", "desc": "Simple 2D animation"},

    {"id": 149,"name": "Remmina",             "cat": "Remote Access",  "prompt": "Install Remmina, the remote-desktop client (RDP/VNC/SSH/SPICE). Prefer apt (remmina plus remmina-plugin-rdp and remmina-plugin-vnc) or flatpak from Flathub: org.remmina.Remmina.", "desc": "Remote desktop client (RDP/VNC/SSH)"},
    {"id": 150,"name": "Moonlight",           "cat": "Remote Access",  "prompt": "Install Moonlight, for low-latency game/desktop streaming from a GameStream/Sunshine host, via flatpak from Flathub: com.moonlight_stream.Moonlight.", "desc": "Stream games/desktop from another PC"},

    {"id": 151,"name": "Android Studio",      "cat": "Developer",      "prompt": "Install Android Studio, Google's official Android IDE. Prefer 'snap install android-studio --classic'; otherwise download from developer.android.com/studio and extract to /opt, creating a launcher. Note it's a large download and needs a JDK (bundled).", "desc": "Google's official Android IDE"},
    {"id": 152,"name": "Alacritty",           "cat": "Developer",      "prompt": "Install Alacritty, the fast GPU-accelerated terminal. Prefer the distro package (apt/dnf/pacman: alacritty). There is no official Flathub package.", "desc": "Fast GPU-accelerated terminal"},
    {"id": 153,"name": "Beekeeper Studio",    "cat": "Developer",      "prompt": "Install Beekeeper Studio, a modern open-source SQL database GUI, via flatpak from Flathub: io.beekeeperstudio.Studio (or its official apt repo / AppImage from beekeeperstudio.io).", "desc": "Modern SQL database GUI"},
    {"id": 154,"name": "Zeal",                "cat": "Developer",      "prompt": "Install Zeal, an offline developer documentation browser (Dash-compatible docsets). Prefer apt (zeal) or flatpak from Flathub: org.zealdocs.Zeal.", "desc": "Offline developer documentation"},
    {"id": 155,"name": "GitKraken",           "cat": "Developer",      "prompt": "Install GitKraken, a graphical Git client. Prefer flatpak from Flathub: com.axosoft.GitKraken, or download the official .deb from gitkraken.com.", "desc": "Graphical Git client"},

    {"id": 156,"name": "Flatseal",            "cat": "System Tools",   "prompt": "Install Flatseal, the GUI to review and change Flatpak app permissions, via flatpak from Flathub: com.github.tchx84.Flatseal. (Ensure Flatpak + Flathub are set up first.)", "desc": "Manage Flatpak app permissions"},
    {"id": 157,"name": "Mission Center",      "cat": "System Tools",   "prompt": "Install Mission Center, a modern system monitor (CPU/GPU/RAM/disk/net, like Windows Task Manager), via flatpak from Flathub: io.missioncenter.MissionCenter.", "desc": "Modern system monitor / task manager"},
    {"id": 158,"name": "VirtualBox",          "cat": "System Tools",   "prompt": "Install Oracle VirtualBox to run other operating systems in a window. Prefer apt (virtualbox) on Debian/Ubuntu; for the newest version add Oracle's official apt repo from virtualbox.org. Mention the user should add themselves to the 'vboxusers' group.", "desc": "Run other OSes in a virtual machine"},
    {"id": 159,"name": "virt-manager",        "cat": "System Tools",   "prompt": "Install virt-manager with KVM/QEMU. On Ubuntu and Ubuntu-based distros (noble and later) the package is qemu-system-x86, not the empty virtual package qemu-kvm: apt install virt-manager qemu-system-x86 libvirt-daemon-system libvirt-clients bridge-utils. Elsewhere qemu-kvm is fine. Then add the user to the libvirt and kvm groups and enable libvirtd.", "desc": "KVM/QEMU virtual machine manager"},
    {"id": 160,"name": "Extension Manager",   "cat": "System Tools",   "prompt": "Install Extension Manager, to browse and install GNOME Shell extensions without a browser, via flatpak from Flathub: com.mattjakeman.ExtensionManager. (Best on GNOME desktops.)", "desc": "Install GNOME extensions easily"},
    {"id": 161,"name": "TLP",                 "cat": "System Tools",   "prompt": "Install TLP for automatic laptop battery/power optimisation: apt install tlp tlp-rdw, then enable and start tlp. Optionally install 'tlpui' for a graphical settings editor. Explain it improves battery life with sensible defaults out of the box.", "desc": "Automatic laptop battery optimisation"},

    {"id": 162,"name": "KDE Connect",         "cat": "Files & Sync",   "prompt": "Install KDE Connect to link a phone with this PC (share files, texts, clipboard, remote control). Prefer the distro package (apt/dnf/pacman: kdeconnect). On GNOME, mention the 'GSConnect' extension as the native-feeling alternative. Tell the user to install the KDE Connect app on their phone too.", "desc": "Phone ↔ PC: files, texts, clipboard"},
    {"id": 163,"name": "Transmission",        "cat": "Files & Sync",   "prompt": "Install Transmission, a simple, lightweight BitTorrent client. Prefer apt (transmission-gtk) or flatpak from Flathub: com.transmissionbt.Transmission.", "desc": "Simple, lightweight torrent client"},
    {"id": 164,"name": "Deluge",              "cat": "Files & Sync",   "prompt": "Install Deluge, a flexible BitTorrent client with plugins and a web UI. Prefer apt (deluge) or flatpak from Flathub: org.deluge_torrent.deluge.", "desc": "Flexible torrent client (plugins, web UI)"},
    {"id": 165,"name": "Pika Backup",         "cat": "Files & Sync",   "prompt": "Install Pika Backup, an easy GUI for encrypted, deduplicated backups (powered by BorgBackup), via flatpak from Flathub: org.gnome.World.PikaBackup.", "desc": "Easy encrypted backups (BorgBackup)"},
    {"id": 166,"name": "Proton Pass",         "cat": "Files & Sync",   "prompt": "Install Proton Pass, Proton's open-source password manager. Prefer flatpak from Flathub: me.proton.Pass, otherwise download the official .deb/.rpm from proton.me/pass/download.", "desc": "Open-source password manager (Proton)"},

    {"id": 167,"name": "Ulauncher",           "cat": "Utilities",      "prompt": "Install Ulauncher. Ubuntu 24.04 noble has no ulauncher package — use the official PPA ppa:agornostal/ulauncher or the GitHub .deb from https://github.com/Ulauncher/Ulauncher/releases. Enable it to start on login.", "desc": "Fast app & action launcher"},
    {"id": 168,"name": "Espanso",             "cat": "Utilities",      "prompt": "Install Espanso, a system-wide text expander. Download the official amd64 .deb from https://github.com/espanso/espanso/releases (espanso-debian-x11-amd64.deb on X11, or espanso-debian-wayland-amd64.deb on Wayland) and install with apt/dpkg. After install run 'espanso service register' and 'espanso start'.", "desc": "System-wide text expander"},
    {"id": 169,"name": "Variety",             "cat": "Utilities",      "prompt": "Install Variety, an automatic wallpaper changer/manager. Prefer apt (variety) on Debian/Ubuntu, or flatpak from Flathub if available.", "desc": "Automatic wallpaper changer"},
    {"id": 170,"name": "Gear Lever",          "cat": "Utilities",      "prompt": "Install Gear Lever, to manage and integrate AppImages (menu entries, updates), via flatpak from Flathub: it.mijorus.gearlever.", "desc": "Manage & integrate AppImages"},

    {"id": 171,"name": "RetroArch",           "cat": "Gaming",         "prompt": "Install RetroArch, the all-in-one retro-game emulator front-end, via flatpak from Flathub: org.libretro.RetroArch (or apt: retroarch). Remind the user to only use game files (ROMs) they legally own.", "desc": "All-in-one retro game emulator"},
    {"id": 172,"name": "Prism Launcher",      "cat": "Gaming",         "prompt": "Install Prism Launcher, the open-source Minecraft launcher for managing instances and mods, via flatpak from Flathub: org.prismlauncher.PrismLauncher.", "desc": "Open-source Minecraft launcher"},
    {"id": 173,"name": "Cartridges",          "cat": "Gaming",         "prompt": "Install Cartridges, a tidy GTK game library that gathers Steam, Heroic, Lutris and more in one place, via flatpak from Flathub: page.kramo.Cartridges.", "desc": "Unified game library"},

    {"id": 174,"name": "VeraCrypt",           "cat": "Security",       "prompt": "Install VeraCrypt. There is no veracrypt apt package on Ubuntu 24.04 noble. Download the official Ubuntu .deb from https://github.com/veracrypt/VeraCrypt/releases (Ubuntu-${VERSION_ID}-amd64.deb, using this distro's Ubuntu version) and install it with apt. Explain it can create encrypted file containers or encrypt whole drives.", "desc": "Disk & file encryption (encrypted volumes)"},
    {"id": 175,"name": "Proton VPN",          "cat": "Security",       "prompt": "Install the official Proton VPN app. Add Proton's official apt repository (download the protonvpn-stable-release .deb from protonvpn.com/download-linux), then apt update && apt install proton-vpn-gnome-desktop.", "desc": "Privacy-focused VPN (official app)"},
    {"id": 176,"name": "Mullvad VPN",         "cat": "Security",       "prompt": "Install the Mullvad VPN app via its official apt repository (mullvad.net/download/vpn/linux) or by downloading the official .deb from mullvad.net.", "desc": "Privacy-focused VPN (no-logs)"},
    {"id": 177,"name": "OpenSnitch",          "cat": "Security",       "prompt": "Install OpenSnitch, an application-level firewall that asks before programs connect out. Prefer apt (opensnitch) on newer Debian/Ubuntu, otherwise download the .deb (daemon + python3-opensnitch-ui) from github.com/evilsocket/opensnitch/releases. Enable the opensnitchd service and start the UI.", "desc": "Interactive application firewall"},
    {"id": 178,"name": "Zed",                 "cat": "Developer",      "prompt": "Install Zed, the fast, modern, collaborative code editor written in Rust. Run the official installer: curl -f https://zed.dev/install.sh | sh (it installs to ~/.local and adds a 'zed' launcher). A Flathub build (dev.zed.Zed) also exists if the user prefers Flatpak.", "desc": "Fast modern code editor (Rust)"},
    {"id": 179,"name": "Helix",               "cat": "Developer",      "prompt": "Install Helix, the post-modern modal terminal text editor (Kakoune/Vim-inspired, built-in LSP). On Debian use apt (helix); on Ubuntu the recommended method is snap: sudo snap install helix --classic (install snapd first if needed).", "desc": "Modal terminal editor with built-in LSP"},
    {"id": 180,"name": "Warp",                "cat": "Developer",      "prompt": "Install Warp, the modern Rust-based terminal with an AI assistant and block-based workflow. Download the x64 (or ARM64) .deb from warp.dev/download and install with sudo apt install ./<file>.deb — this also sets up Warp's apt repo for automatic updates.", "desc": "Modern AI terminal (blocks + AI assistant)"},
    {"id": 181,"name": "Ghostty",             "cat": "Developer",      "prompt": "Install Ghostty, the fast GPU-accelerated terminal emulator by Mitchell Hashimoto. It is not yet on Flathub; on Ubuntu use snap (sudo snap install ghostty --classic) or follow the official binary-install guide at ghostty.org/docs/install/binary for the current Debian/Ubuntu method.", "desc": "GPU-accelerated terminal emulator"},
    {"id": 182,"name": "Distrobox",           "cat": "Developer",      "prompt": "Install Distrobox, which runs any Linux distro's apps inside a container on your current system (great for AUR/dnf/apt packages anywhere). Install with apt (distrobox) — it needs podman (recommended) or docker on the host, so install podman too if it is missing.", "desc": "Run any distro's apps in a container"},
    {"id": 183,"name": "Fish Shell",          "cat": "Developer",      "prompt": "Install fish, the Friendly Interactive Shell with autosuggestions, syntax highlighting and sane defaults out of the box, via apt (fish). Explain how to make it the default with chsh -s $(which fish) but do NOT change the default shell without asking first.", "desc": "Friendly shell with autosuggestions"},
    {"id": 184,"name": "tmux",                "cat": "Developer",      "prompt": "Install tmux, the terminal multiplexer for splitting one terminal into panes/windows and keeping sessions alive after disconnect, via apt (tmux).", "desc": "Terminal multiplexer (panes & sessions)"},
    {"id": 185,"name": "GNOME Boxes",         "cat": "System Tools",   "prompt": "Install GNOME Boxes, the simplest way to create and run virtual machines on Linux, via flatpak from Flathub: org.gnome.Boxes (or apt: gnome-boxes). Good for trying other operating systems safely.", "desc": "Simple virtual machines"},
    {"id": 186,"name": "Waydroid",            "cat": "System Tools",   "prompt": "Install Waydroid, which runs a full Android system in a container so you can use Android apps on Linux (needs a Wayland session). Add the official repository per waydro.id (its install script), then apt install waydroid, and run 'waydroid init'. Explain it works best on Wayland, not Xorg.", "desc": "Run Android apps on Linux"},
    {"id": 187,"name": "OpenRGB",             "cat": "System Tools",   "prompt": "Install OpenRGB, vendor-independent control for RGB lighting on motherboards, RAM, GPUs, keyboards and mice, via flatpak from Flathub: org.openrgb.OpenRGB. IMPORTANT: also install the udev rules so it can detect devices without root — guide the user through the udev-rules step from the OpenRGB docs.", "desc": "Universal RGB lighting control"},
    {"id": 188,"name": "Solaar",              "cat": "System Tools",   "prompt": "Install Solaar, the manager for Logitech keyboards, mice and trackpads (battery level, pairing Unifying/Bolt receivers, per-device settings), via apt (solaar).", "desc": "Logitech device manager"},
    {"id": 189,"name": "CoreCtrl",            "cat": "System Tools",   "prompt": "Install CoreCtrl, a GUI to control CPU and (AMD) GPU performance profiles, fan curves and per-application settings, via apt (corectrl). Mention it may need a kernel boot parameter (amdgpu.ppfeaturemask) for full GPU control on AMD.", "desc": "CPU/GPU performance & fan control"},
    {"id": 190,"name": "Warehouse",           "cat": "System Tools",   "prompt": "Install Warehouse, a friendly GUI for managing all your installed Flatpak apps (batch actions, user data cleanup, remotes, leftover-data removal), via flatpak from Flathub: io.github.flattool.Warehouse.", "desc": "Manage your Flatpak apps"},
    {"id": 191,"name": "Jellyfin Server",     "cat": "Media",          "prompt": "Install the Jellyfin media SERVER (your own free, self-hosted Netflix/Plex for movies, TV and music). On Debian/Ubuntu add the official repo with: curl -fsSL https://repo.jellyfin.org/install-debuntu.sh | sudo bash, then sudo systemctl enable --now jellyfin, and open http://localhost:8096 to finish setup. (This is the server; the 'Jellyfin Media Player' app is the separate client.)", "desc": "Self-hosted media server (your own Netflix)"},
    {"id": 192,"name": "MuseScore",           "cat": "AV Creation",    "prompt": "Install MuseScore Studio, the free music-notation / sheet-music composer (write, play back and print scores), via flatpak from Flathub: org.musescore.MuseScore. Mention the official AppImage from musescore.org is an alternative that the MuseScore team updates directly.", "desc": "Music notation & sheet-music editor"},
    {"id": 193,"name": "Super Productivity",  "cat": "Office & Notes", "prompt": "Install Super Productivity, an open-source to-do list and time tracker with Pomodoro, Jira/GitHub/GitLab integration and daily planning, via flatpak from Flathub: com.super_productivity.SuperProductivity.", "desc": "To-do list + time tracker (Pomodoro)"},
    {"id": 194,"name": "Planify",             "cat": "Office & Notes", "prompt": "Install Planify, a clean GTK task manager and to-do app with projects, reminders and optional Todoist/Nextcloud sync, via flatpak from Flathub: io.github.alainm23.planify.", "desc": "Task manager & to-do (Todoist sync)"},
    {"id": 195,"name": "yt-dlp",              "cat": "Utilities",      "prompt": "Install yt-dlp, the powerful command-line video/audio downloader (a youtube-dl successor supporting hundreds of sites), preferably with pipx (pipx install yt-dlp) so it stays up to date, or apt (yt-dlp). Remind the user to only download content they are allowed to.", "desc": "Command-line video/audio downloader"},
    {"id": 196,"name": "Blanket",             "cat": "Utilities",      "prompt": "Install Blanket, which plays background ambient sounds (rain, waves, cafe, white noise) to help you focus, relax or sleep, via flatpak from Flathub: com.rafaelmardojai.Blanket.", "desc": "Ambient background sounds for focus"},
    {"id": 197,"name": "Jami",                "cat": "Communication", "prompt": "Install Jami, a free, fully peer-to-peer (serverless) messenger with encrypted calls, video and chat — no account or phone number required, via flatpak from Flathub: net.jami.Jami.", "desc": "Private peer-to-peer messaging & calls"},
    {"id": 201,"name": "Aspera Hub",          "cat": "Communication", "prompt": "Install Aspera Hub, a free Linux workspace that runs WhatsApp, Arattai, Gmail and Zoho apps together in one window. Download the latest amd64 .deb from the official GitHub releases (https://github.com/ramchandragada/AsperaDock/releases/latest) and install it with apt.", "desc": "WhatsApp · Gmail · Zoho in one Linux app (by Aspera)"},
    {"id": 198,"name": "LibreSprite",         "cat": "Graphics",       "prompt": "Install LibreSprite, the free/open-source pixel-art and sprite-animation editor (a community fork of Aseprite), via flatpak from Flathub: com.github.libresprite.LibreSprite.", "desc": "Pixel-art & sprite animation editor"},
    {"id": 199,"name": "Stellarium",          "cat": "Utilities",      "prompt": "Install Stellarium, the free planetarium that shows a realistic 3D sky on your screen — spot planets, stars and constellations in real time, via flatpak from Flathub: org.stellarium.Stellarium (or apt: stellarium). Great for stargazing, students and families.", "desc": "Free planetarium — explore the night sky"},
    {"id": 200,"name": "Starship",            "cat": "Developer",      "prompt": "Install Starship, the fast, minimal, cross-shell prompt that shows git status, language versions and more. Run the official installer: curl -sS https://starship.rs/install.sh | sh. Then tell the user to add the init line to their shell config (e.g. eval \"$(starship init bash)\" in ~/.bashrc, or the fish/zsh equivalent) — but do NOT edit their shell config without asking first.", "desc": "Fast, minimal cross-shell prompt"},
    # ── Wave A (v6.86.0) — high-demand gaps; names chosen to avoid duplicates ──
    {"id": 202,"name": "Sober",               "cat": "Gaming",         "prompt": "Install Sober, the Linux Roblox client, via flatpak from Flathub: org.vinegarhq.Sober. Tell the user it is a community project (not affiliated with Roblox) and to read Sober's notice before use.", "desc": "Play Roblox on Linux (community client)"},
    {"id": 203,"name": "Dolphin Emulator",    "cat": "Gaming",         "prompt": "Install Dolphin Emulator (GameCube / Wii), via flatpak from Flathub: org.DolphinEmu.dolphin-emu. Do NOT install the KDE Dolphin file manager.", "desc": "GameCube & Wii emulator (not the file manager)"},
    {"id": 204,"name": "PPSSPP",              "cat": "Gaming",         "prompt": "Install PPSSPP, the PlayStation Portable emulator, via flatpak from Flathub: org.ppsspp.PPSSPP.", "desc": "PlayStation Portable (PSP) emulator"},
    {"id": 205,"name": "ScummVM",             "cat": "Gaming",         "prompt": "Install ScummVM, which runs classic point-and-click adventure games, via flatpak from Flathub: org.scummvm.ScummVM (or apt: scummvm).", "desc": "Classic adventure-game engine"},
    {"id": 206,"name": "Modrinth App",        "cat": "Gaming",         "prompt": "Install the Modrinth App (Minecraft mods & instances launcher) via flatpak from Flathub: com.modrinth.ModrinthApp. This is separate from Prism Launcher — Modrinth focuses on browsing/installing mods from Modrinth.", "desc": "Minecraft mods & instances (Modrinth)"},
    {"id": 207,"name": "Vesktop",             "cat": "Communication",  "prompt": "Install Vesktop, a lightweight Discord client for Linux with better screen-share audio, via flatpak from Flathub: dev.vencord.Vesktop. Mention it is an alternative to the official Discord app already in the catalog.", "desc": "Discord client optimized for Linux"},
    {"id": 208,"name": "Dropbox",             "cat": "Files & Sync",   "prompt": "Install the Dropbox desktop client via flatpak from Flathub: com.dropbox.Client (or the official Dropbox .deb from dropbox.com if Flatpak is unavailable).", "desc": "Cloud file sync (Dropbox)"},
    {"id": 209,"name": "MEGA Sync",           "cat": "Files & Sync",   "prompt": "Install MEGA Desktop (MEGAsync) using MEGA's official Linux packages from https://mega.nz/linux — pick the matching .deb/.rpm for this distro, or follow MEGA's current install instructions. Prefer the official MEGA sync client (not third-party downloaders).", "desc": "Cloud file sync (MEGA official client)"},
    {"id": 210,"name": "Proton Mail",         "cat": "Office & Notes", "prompt": "Install Proton Mail desktop via flatpak from Flathub: me.proton.Mail. Complements Proton VPN / Proton Pass already in the catalog.", "desc": "Encrypted email (Proton)"},
    {"id": 211,"name": "Notion (Cohesion)",   "cat": "Office & Notes", "prompt": "Install Cohesion, an unofficial Notion desktop client for Linux, via flatpak from Flathub: io.github.brunofin.Cohesion. Clearly tell the user it is unofficial (not from Notion Labs). If they want a FOSS Notion-like app instead, suggest AppFlowy from the catalog.", "desc": "Unofficial Notion desktop client"},
    {"id": 212,"name": "PDF Arranger",        "cat": "Office & Notes", "prompt": "Install PDF Arranger to merge, split, rotate and rearrange PDF pages, via flatpak from Flathub: com.github.jeromerobert.pdfarranger (or apt: pdfarranger).", "desc": "Merge, split & rearrange PDFs (free)"},
    {"id": 213,"name": "Master PDF Editor",   "cat": "Office & Notes", "prompt": "Install Master PDF Editor via flatpak from Flathub: net.code_industry.MasterPDFEditor. Note it is a proprietary PDF suite (free version available); for a free/open alternative suggest PDF Arranger.", "desc": "Full PDF editor (proprietary)"},
    {"id": 214,"name": "EasyEffects",         "cat": "Media",          "prompt": "Install EasyEffects for system-wide microphone/speaker effects and EQ (PipeWire), via flatpak from Flathub: com.github.wwmm.easyeffects.", "desc": "Audio effects & EQ (PipeWire)"},
    {"id": 215,"name": "Godot Engine",        "cat": "Developer",      "prompt": "Install Godot Engine (2D/3D game engine) via flatpak from Flathub: org.godotengine.Godot.", "desc": "Free & open-source game engine"},
    {"id": 216,"name": "Unity Hub",           "cat": "Developer",      "prompt": "Install Unity Hub to manage Unity Editor installs and projects, via flatpak from Flathub: com.unity.UnityHub. Mention a Unity account may be required.", "desc": "Manage Unity game-engine installs"},
    {"id": 217,"name": "Tailscale",           "cat": "Remote Access",  "prompt": "Install Tailscale using the official installer: curl -fsSL https://tailscale.com/install.sh | sh. Then tell the user to run sudo tailscale up and sign in. Do not confuse with Trayscale (unofficial GUI).", "desc": "Zero-config mesh VPN (official)"},
    {"id": 218,"name": "NordVPN",             "cat": "Security",       "prompt": "Install NordVPN using the official Linux installer from Nord: sh <(curl -sSf https://downloads.nordcdn.com/apps/linux/install.sh) — or follow current instructions at nordvpn.com/download/linux/. Distinct from Proton VPN and Mullvad already in the catalog.", "desc": "Commercial VPN (official app)"},
    {"id": 219,"name": "Organic Maps",        "cat": "Utilities",      "prompt": "Install Organic Maps, offline privacy-friendly maps based on OpenStreetMap, via flatpak from Flathub: app.organicmaps.desktop.", "desc": "Offline maps (OpenStreetMap)"},
    {"id": 220,"name": "GnuCash",             "cat": "Office & Notes", "prompt": "Install GnuCash, full double-entry personal/small-business accounting, via flatpak from Flathub: org.gnucash.GnuCash (or apt: gnucash).", "desc": "Full accounting / personal finance"},
    {"id": 221,"name": "HomeBank",            "cat": "Office & Notes", "prompt": "Install HomeBank, a simple personal accounting app, via flatpak from Flathub: fr.free.Homebank (or apt: homebank). Lighter than GnuCash for everyday budgets.", "desc": "Simple personal budgeting"},
    {"id": 222,"name": "VSCodium",            "cat": "Developer",      "prompt": "Install VSCodium, the telemetry-free community build of VS Code, via flatpak from Flathub: com.vscodium.codium. Distinct from Visual Studio Code (Microsoft) already in the catalog.", "desc": "VS Code without Microsoft telemetry"},
    # ── Ubuntu / Debian daily-driver gaps (v7.4.0) ──
    {"id": 223,"name": "Wine",                "cat": "Gaming",         "prompt": "Install Wine (and winetricks) so Windows programs can run on Linux. On Debian/Ubuntu prefer apt: wine (or wine64) plus winetricks. Flatpak alternative: org.winehq.Wine. Do not replace Steam/Proton — this is for non-Steam Windows apps.", "desc": "Run Windows programs on Linux"},
    {"id": 224,"name": "Multimedia Codecs",   "cat": "Media",          "prompt": "Install multimedia codecs so videos and MP3s play. On Ubuntu / Mint / Pop use ubuntu-restricted-extras (accept the EULA). On Debian use ffmpeg, libavcodec-extra, gstreamer1.0-libav, gstreamer1.0-plugins-bad and gstreamer1.0-plugins-ugly. Never force Ubuntu-only packages on Debian.", "desc": "Play MP3 / H.264 / DVD on Ubuntu & Debian"},
    {"id": 225,"name": "1Password",           "cat": "Files & Sync",   "prompt": "Install 1Password desktop via flatpak from Flathub: com.onepassword.OnePassword. Distinct from Bitwarden, KeePassXC and Proton Pass already in the catalog.", "desc": "Password manager (1Password official)"},
    {"id": 226,"name": "Piper",               "cat": "System Tools",   "prompt": "Install Piper, a GUI for gaming mice (Logitech, etc.) via flatpak from Flathub: org.freedesktop.Piper (or apt: piper). Complements Solaar, which is for Logitech unifying receivers.", "desc": "Configure gaming mice"},
    {"id": 227,"name": "Helvum",              "cat": "Media",          "prompt": "Install Helvum, the PipeWire patchbay (route app audio/video/MIDI), via flatpak from Flathub: org.pipewire.Helvum (or apt: helvum). Complements EasyEffects.", "desc": "PipeWire audio/video patchbay"},
    {"id": 228,"name": "qpwgraph",            "cat": "Media",          "prompt": "Install qpwgraph, a Qt PipeWire graph / patchbay (popular on Kubuntu/KDE), via flatpak from Flathub: org.rncbc.qpwgraph (or apt: qpwgraph). Distinct from Helvum (GTK).", "desc": "PipeWire graph (KDE/Qt patchbay)"},
    {"id": 229,"name": "Proton Drive",        "cat": "Files & Sync",   "prompt": "Install Proton Drive desktop from the official download page https://proton.me/drive/download (Linux .deb/.rpm when offered). There is no Flathub package yet. Complements Proton Mail, Proton Pass and Proton VPN already in the catalog. If no Linux package is available, tell the user honestly and suggest the web app.", "desc": "Encrypted cloud files (Proton)"},
    {"id": 230,"name": "Trayscale",           "cat": "Remote Access",  "prompt": "Install Trayscale, an unofficial GTK GUI for Tailscale, via flatpak from Flathub: dev.deedles.Trayscale. Tailscale itself (the official CLI/daemon) is a separate catalog entry — install that first if missing.", "desc": "Unofficial GUI for Tailscale"},
    {"id": 231,"name": "Caffeine",            "cat": "Utilities",      "prompt": "Install Caffeine so the screen does not sleep during videos or presentations. On Ubuntu/Debian prefer apt: caffeine (or gnome-shell-extension-caffeine on GNOME).", "desc": "Keep the screen awake"},
    {"id": 232,"name": "Google Earth Pro",    "cat": "Utilities",      "prompt": "Install Google Earth Pro via flatpak from Flathub: com.google.EarthPro.", "desc": "Satellite maps and globe (Google)"},
    {"id": 233,"name": "FFmpeg",              "cat": "AV Creation",    "prompt": "Install FFmpeg, the command-line Swiss-army knife for convert/record/stream audio and video, via apt (ffmpeg) on Debian/Ubuntu.", "desc": "Convert and record audio/video (CLI)"},
    {"id": 234,"name": "Aspera Connect",      "cat": "Communication",  "prompt": "Install Aspera Connect, the free Linux + Android companion that mirrors and controls your phone (USB/wireless, click-to-call, files). Download AsperaConnect-Desktop.deb from https://github.com/ramchandragada/AsperaConnect (prefer GitHub Releases .deb, else dist/release/AsperaConnect-Desktop.deb) and install with apt, plus adb and scrcpy. Also save AsperaConnect-Phone-Play.aab to ~/Downloads for the phone/Play companion. Distinct from Aspera Hub already in the catalog.", "desc": "Mirror & control your Android phone from Linux (by Aspera)"},

]


def _parse_app_selection(sel: str, max_id: int = None):
    """Parse '1', '1,5,14', '1-5', or '1,5-7,10' into [1, 5, 6, 7, 10].
    Returns a sorted unique list of valid catalog ids (1..max_id).
    Defaults to len(APP_CATALOG) for backwards compatibility."""
    if max_id is None:
        max_id = len(APP_CATALOG)
    ids = set()
    for chunk in sel.replace(" ", "").split(","):
        if not chunk:
            continue
        if "-" in chunk:
            try:
                start_s, end_s = chunk.split("-", 1)
                start, end = int(start_s), int(end_s)
                if start > end:
                    start, end = end, start
                for n in range(start, end + 1):
                    if 1 <= n <= max_id:
                        ids.add(n)
            except ValueError:
                continue
        else:
            try:
                n = int(chunk)
                if 1 <= n <= max_id:
                    ids.add(n)
            except ValueError:
                continue
    return sorted(ids)


def _distro_adapt_prompt(install_prompt: str, bctx: dict) -> str:
    """Catalog install prompts often name a Debian method (apt/.deb). On a
    non-Debian distro, prepend guidance so the AI achieves the SAME app with the
    right method for the user's package manager (Flatpak or native), instead of
    blindly running apt. Debian-family systems get the prompt unchanged."""
    pm = (bctx.get("pkg_mgr") or "").strip()
    if pm in ("", "apt"):
        return install_prompt          # Debian-family (or unknown) — no change
    osname = bctx.get("os", "this system")
    note = (
        f"IMPORTANT — the user is on {osname} using the '{pm}' package manager, "
        f"NOT Debian/apt. If the instructions below mention apt, apt-get, dpkg or "
        f"a .deb, do NOT run those. Instead install the SAME application the right "
        f"way for {pm}: prefer a Flatpak from Flathub if a Flatpak app-id is given "
        f"(first ensure flatpak is installed and the flathub remote is added), "
        f"otherwise use the correct '{pm}' package name, or the vendor's official "
        f"repo for {pm}. Verify the app is actually available before claiming success.\n\n"
        f"App to install:\n"
    )
    return note + install_prompt


def _native_cli_install_script(url: str, binary: str, hint: str = "") -> str:
    """User-level official installer (no Node/npm, no sudo). Verify `binary`."""
    extra = hint.replace("'", "'\\''") if hint else ""
    return (
        "set -e; "
        "export PATH=\"$HOME/.local/bin:$HOME/.npm-global/bin:$PATH\"; "
        f"curl -fsSL {shlex.quote(url)} | bash; "
        "export PATH=\"$HOME/.local/bin:$PATH\"; "
        f"command -v {shlex.quote(binary)} >/dev/null; "
        f"{shlex.quote(binary)} --version; "
        + (f"echo {shlex.quote(extra)}; " if extra else "")
        + "true"
    )


def _npm_user_cli_script(pkg: str, binary: str, min_node: int = 20) -> str:
    """Install an npm CLI into ~/.npm-global (never `sudo npm`).

    Distro Node is tried first; NodeSource LTS is the apt fallback when the
    installed Node is missing or older than `min_node`.
    """
    return (
        "set -e; "
        "export PATH=\"$HOME/.local/bin:$HOME/.npm-global/bin:$PATH\"; "
        "_node_ok() { "
        "command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 || return 1; "
        "maj=$(node -p 'process.versions.node.split(\".\")[0]' 2>/dev/null || echo 0); "
        f"[ \"$maj\" -ge {int(min_node)} ]; "
        "}; "
        "if ! _node_ok; then "
        "if command -v apt-get >/dev/null 2>&1; then "
        "sudo DEBIAN_FRONTEND=noninteractive apt-get update -q; "
        "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs npm || true; "
        "elif command -v dnf >/dev/null 2>&1; then sudo dnf install -y nodejs npm || true; "
        "elif command -v pacman >/dev/null 2>&1; then sudo pacman -S --noconfirm nodejs npm || true; "
        "elif command -v zypper >/dev/null 2>&1; then sudo zypper --non-interactive install -y nodejs npm || true; "
        "elif command -v apk >/dev/null 2>&1; then sudo apk add nodejs npm || true; "
        "fi; fi; "
        "if ! _node_ok && command -v apt-get >/dev/null 2>&1; then "
        "curl -fsSL https://deb.nodesource.com/setup_lts.x | sudo -E bash -; "
        "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs; "
        "fi; "
        "_node_ok; "
        "mkdir -p \"$HOME/.npm-global\"; "
        "npm config set prefix \"$HOME/.npm-global\"; "
        f"(npm install -g --allow-scripts={shlex.quote(pkg)} {shlex.quote(pkg)} "
        f"|| npm install -g {shlex.quote(pkg)}); "
        "export PATH=\"$HOME/.npm-global/bin:$PATH\"; "
        f"command -v {shlex.quote(binary)} >/dev/null; "
        f"{shlex.quote(binary)} --version; "
        "echo 'If a new terminal cannot find the command, add ~/.npm-global/bin to PATH.'"
    )


# Deterministic install methods for catalog apps — so a KNOWN app installs
# without calling the AI (faster, free, works offline, no rate limits, and can't
# be got wrong by the model). Keyed by exact catalog name.
#   "pkg"     — package name in the mainstream distro repos (used natively on the
#               user's package manager; the Debian 'native-first' preference).
#   "flatpak" — Flathub app-id, used when flatpak is available (works on any distro
#               and handles vendor apps that would otherwise need a 3rd-party repo).
# Apps not listed here — and any listed app whose direct install fails — fall back
# to the AI installer, so nothing regresses. Extend this map over time.
# Deterministic install method for EVERY catalog app — the catalog's whole point
# is that a known app installs by a known method, no AI. Methods (resolved in
# _catalog_deterministic_cmd, Debian-native first):
#   "pkg"     native distro package        "snap"    snap name (+ "classic": True)
#   "deb"     vendor apt-repo recipe        "flatpak" Flathub id (auto-enables flatpak)
#   "script"  official upstream installer  ("script_root": True if it needs sudo)
# Derived from each entry's own catalog install note. A tiny set of apps that
# genuinely cannot be automated (registration walls, etc.) live in _CATALOG_GUIDED
# and use the AI's guided flow instead. The completeness test in
# tests/test_fundamentals.py fails the build if any catalog app is in neither.
_CATALOG_INSTALL = {
    # ── Browsers ──
    "Brave Browser":    {"deb": {"name": "brave-browser", "dearmor": False,
                                 "key": "https://brave-browser-apt-release.s3.brave.com/brave-browser-archive-keyring.gpg",
                                 "repo": "https://brave-browser-apt-release.s3.brave.com/ stable main",
                                 "pkg": "brave-browser"}, "flatpak": "com.brave.Browser"},
    "Google Chrome":    {"deb": {"name": "google-chrome", "key": "https://dl.google.com/linux/linux_signing_key.pub",
                                 "repo": "https://dl.google.com/linux/chrome/deb/ stable main",
                                 "pkg": "google-chrome-stable"}},
    "Mozilla Firefox":  {"pkg": "firefox", "flatpak": "org.mozilla.firefox", "snap": "firefox"},
    "Vivaldi":          {"deb": {"name": "vivaldi", "key": "https://repo.vivaldi.com/archive/linux_signing_key.pub",
                                 "repo": "https://repo.vivaldi.com/archive/deb/ stable main",
                                 "pkg": "vivaldi-stable"}},
    "Ulaa Browser":     {"script": "wget -O /tmp/install-ulaa-browser.sh "
                                    "'https://ulaa.com/release/linux/stable/install-ulaa-browser.sh?isDownload=true' "
                                    "&& bash /tmp/install-ulaa-browser.sh"},
    "LibreWolf":        {"flatpak": "io.gitlab.librewolf-community"},
    "Zen Browser":      {"flatpak": "app.zen_browser.zen"},
    "Tor Browser":      {"pkg": "torbrowser-launcher", "flatpak": "org.torproject.torbrowser-launcher"},
    "Microsoft Edge":   {"deb": {"name": "microsoft-edge", "key": "https://packages.microsoft.com/keys/microsoft.asc",
                                 "repo": "https://packages.microsoft.com/repos/edge stable main",
                                 "pkg": "microsoft-edge-stable"}},
    "Opera":            {"deb": {"name": "opera", "key": "https://deb.opera.com/archive.key",
                                 "repo": "https://deb.opera.com/opera-stable/ stable non-free",
                                 "pkg": "opera-stable"}, "flatpak": "com.opera.Opera"},
    "Chromium":         {"pkg": "chromium", "flatpak": "org.chromium.Chromium", "snap": "chromium"},
    # ── Communication ──
    "Slack":            {"snap": "slack", "flatpak": "com.slack.Slack"},
    "Discord":          {"flatpak": "com.discordapp.Discord"},
    "Telegram Desktop": {"pkg": "telegram-desktop", "flatpak": "org.telegram.desktop"},
    "Signal Desktop":   {"flatpak": "org.signal.Signal"},
    "Zoom":             {"flatpak": "us.zoom.Zoom"},
    "Microsoft Teams":  {"flatpak": "com.github.IsmaelMartinez.teams_for_linux"},
    # Rambox CE has had no release since 2022. Install the maintained fork.
    "Rambox":           {"flatpak": "org.ferdium.Ferdium"},
    "Arattai":          {"script": "set -e; "
                                    "url=$(curl -fsSL https://www.arattai.in/download.html 2>/dev/null "
                                    "| grep -oE 'https://downloads\\.zohocdn\\.com/arattai-desktop/linux/arattai_[0-9.]+_amd64\\.deb' "
                                    "| sort -V | tail -1 || true); "
                                    "if [ -z \"$url\" ]; then "
                                    "url=$(curl -fsI -o /dev/null -w '%{url_effective}' "
                                    "https://downloads.zohocdn.com/arattai-desktop/linux/arattai_1.0.9_amd64.deb); "
                                    "fi; "
                                    "curl -fL -o /tmp/arattai.deb \"$url\"; "
                                    "sudo apt-get install -y /tmp/arattai.deb",
                         "script_root": True},
    "Element":          {"flatpak": "im.riot.Riot"},
    "Ferdium":          {"flatpak": "org.ferdium.Ferdium"},
    "WhatsApp (ZapZap)": {"flatpak": "com.rtosta.zapzap"},
    "Session":          {"flatpak": "network.loki.Session"},
    "Jami":             {"flatpak": "net.jami.Jami"},
    # Aspera Hub (our own app) ships an official amd64 .deb on GitHub releases —
    # fetch the newest and install it (worst case the script fails → AI fallback).
    "Aspera Hub":       {"script": "set -e; url=$(curl -fsSL "
                                    "https://api.github.com/repos/ramchandragada/AsperaDock/releases/latest "
                                    "| grep -oE 'https://[^\"[:space:]]+_amd64\\.deb' | head -1); "
                                    "[ -n \"$url\" ]; curl -fL -o /tmp/aspera-hub.deb \"$url\"; "
                                    "sudo apt-get install -y /tmp/aspera-hub.deb",
                         "script_root": True},
    # Prefer GitHub Releases; if none exist yet, try known release-branch artifacts
    # (repo name is AsperaConnect — API is case-sensitive for /releases).
    "Aspera Connect":   {"script": "set -e; "
                                    "REPO=ramchandragada/AsperaConnect; "
                                    "mkdir -p \"$HOME/Downloads\"; "
                                    "for aab in "
                                    "\"https://github.com/$REPO/releases/latest/download/AsperaConnect-Phone-Play.aab\" "
                                    "\"https://github.com/$REPO/raw/main/dist/release/AsperaConnect-Phone-Play.aab\" "
                                    "\"https://github.com/$REPO/raw/cursor/phone-contacts-sync-5b4f/dist/release/AsperaConnect-Phone-Play.aab\"; "
                                    "do curl -fL --http1.1 -o \"$HOME/Downloads/AsperaConnect-Phone-Play.aab\" \"$aab\" && break || true; "
                                    "done; "
                                    "url=$(curl -fsSL "
                                    "\"https://api.github.com/repos/$REPO/releases/latest\" "
                                    "| grep -oE 'https://[^\"[:space:]]+AsperaConnect[^\"[:space:]]*\\.deb' | head -1 || true); "
                                    "if [ -z \"$url\" ]; then "
                                    "for cand in "
                                    "\"https://github.com/$REPO/raw/main/dist/release/AsperaConnect-Desktop.deb\" "
                                    "\"https://github.com/$REPO/raw/cursor/phone-contacts-sync-5b4f/dist/release/AsperaConnect-Desktop.deb\"; "
                                    "do if curl -fI --http1.1 \"$cand\" >/dev/null 2>&1; then url=$cand; break; fi; "
                                    "done; "
                                    "fi; "
                                    "[ -n \"$url\" ]; "
                                    "curl -fL --http1.1 -o /tmp/aspera-connect.deb \"$url\"; "
                                    "sudo apt-get install -y adb scrcpy || true; "
                                    "sudo apt-get install -y /tmp/aspera-connect.deb",
                         "script_root": True},
    # ── Office & Notes ──
    "LibreOffice":      {"pkg": "libreoffice", "flatpak": "org.libreoffice.LibreOffice"},
    "OnlyOffice":       {"flatpak": "org.onlyoffice.desktopeditors"},
    "WPS Office":       {"flatpak": "com.wps.Office"},
    "Thunderbird":      {"pkg": "thunderbird", "flatpak": "org.mozilla.Thunderbird",
                         "snap": "thunderbird"},
    "Obsidian":         {"flatpak": "md.obsidian.Obsidian"},
    "Joplin":           {"script": "wget -O - "
                                    "https://raw.githubusercontent.com/laurent22/joplin/dev/Joplin_install_and_update.sh | bash",
                         "flatpak": "net.cozic.joplin_desktop"},
    "Logseq":           {"flatpak": "com.logseq.Logseq"},
    "Zotero":           {"flatpak": "org.zotero.Zotero"},
    "Standard Notes":   {"flatpak": "org.standardnotes.standardnotes"},
    "Xournal++":        {"pkg": "xournalpp", "flatpak": "com.github.xournalpp.xournalpp"},
    "Anki":             {"flatpak": "net.ankiweb.Anki"},
    "AppFlowy":         {"flatpak": "io.appflowy.AppFlowy"},
    "Foliate":          {"pkg": "foliate", "flatpak": "com.github.johnfactotum.Foliate"},
    "Evolution":        {"pkg": "evolution", "flatpak": "org.gnome.Evolution"},
    "Super Productivity": {"flatpak": "com.super_productivity.SuperProductivity"},
    "Planify":          {"flatpak": "io.github.alainm23.planify"},
    # ── Media ──
    "VLC Media Player": {"pkg": "vlc", "flatpak": "org.videolan.VLC"},
    "MPV":              {"pkg": "mpv", "flatpak": "io.mpv.Mpv"},
    "Spotify":          {"flatpak": "com.spotify.Client"},
    "Stremio":          {"flatpak": "com.stremio.Stremio"},
    "Jellyfin Media Player": {"flatpak": "com.github.iwalton3.jellyfin-media-player"},
    "Strawberry":       {"pkg": "strawberry", "flatpak": "org.strawberrymusicplayer.strawberry"},
    "Kodi":             {"pkg": "kodi", "flatpak": "tv.kodi.Kodi"},
    # Plex migrated off downloads.plex.tv/repo/deb (404) to repo.plex.tv + v2 key.
    "Plex Media Server": {"deb": {"name": "plexmediaserver",
                                  "key": "https://downloads.plex.tv/plex-keys/PlexSign.v2.key",
                                  "repo": "https://repo.plex.tv/deb/ public main",
                                  "pkg": "plexmediaserver"}},
    "FreeTube":         {"flatpak": "io.freetubeapp.FreeTube"},
    "Rhythmbox":        {"pkg": "rhythmbox", "flatpak": "org.gnome.Rhythmbox3"},
    "Jellyfin Server":  {"script": "curl -fsSL https://repo.jellyfin.org/install-debuntu.sh | sudo bash",
                         "script_root": True},
    # ── AV Creation ──
    "OBS Studio":       {"pkg": "obs-studio", "flatpak": "com.obsproject.Studio"},
    "Kdenlive":         {"pkg": "kdenlive", "flatpak": "org.kde.kdenlive"},
    "HandBrake":        {"pkg": "handbrake", "flatpak": "fr.handbrake.ghb"},
    "Audacity":         {"pkg": "audacity", "flatpak": "org.audacityteam.Audacity"},
    "Shotcut":          {"pkg": "shotcut", "flatpak": "org.shotcut.Shotcut"},
    "OpenShot":         {"pkg": "openshot-qt", "flatpak": "org.openshot.OpenShot"},
    "Ardour":           {"pkg": "ardour", "flatpak": "org.ardour.Ardour"},
    "LMMS":             {"pkg": "lmms", "flatpak": "io.lmms.LMMS"},
    "MuseScore":        {"flatpak": "org.musescore.MuseScore"},
    # ── Graphics ──
    "GIMP":             {"pkg": "gimp", "flatpak": "org.gimp.GIMP"},
    "Inkscape":         {"pkg": "inkscape", "flatpak": "org.inkscape.Inkscape"},
    "Krita":            {"pkg": "krita", "flatpak": "org.kde.krita"},
    "Darktable":        {"pkg": "darktable", "flatpak": "org.darktable.Darktable"},
    "Blender":          {"pkg": "blender", "flatpak": "org.blender.Blender"},
    "Pinta":            {"pkg": "pinta", "flatpak": "com.github.PintaProject.Pinta"},
    "digiKam":          {"pkg": "digikam", "flatpak": "org.kde.digikam"},
    "RawTherapee":      {"pkg": "rawtherapee", "flatpak": "com.rawtherapee.RawTherapee"},
    "Scribus":          {"pkg": "scribus", "flatpak": "net.scribus.Scribus"},
    "Upscayl":          {"flatpak": "org.upscayl.Upscayl"},
    "FreeCAD":          {"pkg": "freecad", "flatpak": "org.freecad.FreeCAD"},
    "KiCad":            {"pkg": "kicad", "flatpak": "org.kicad.KiCad"},
    "drawio Desktop":   {"flatpak": "com.jgraph.drawio.desktop"},
    "Pencil2D":         {"flatpak": "org.pencil2d.Pencil2D"},
    "LibreSprite":      {"flatpak": "com.github.libresprite.LibreSprite"},
    # ── Remote Access ──
    "AnyDesk":          {"deb": {"name": "anydesk", "key": "https://keys.anydesk.com/repos/DEB-GPG-KEY",
                                 "repo": "https://deb.anydesk.com/ all main", "pkg": "anydesk"}},
    "TeamViewer":       {"script": "set -e; curl -fL -o /tmp/teamviewer_amd64.deb "
                                    "https://download.teamviewer.com/download/linux/teamviewer_amd64.deb; "
                                    "sudo apt-get install -y /tmp/teamviewer_amd64.deb",
                         "script_root": True},
    "RustDesk":         {"flatpak": "com.rustdesk.RustDesk"},
    "Remmina":          {"pkg": "remmina", "flatpak": "org.remmina.Remmina"},
    "Moonlight":        {"flatpak": "com.moonlight_stream.Moonlight"},
    # ── Developer ──
    "Visual Studio Code": {"deb": {"name": "vscode", "key": "https://packages.microsoft.com/keys/microsoft.asc",
                                   "repo": "https://packages.microsoft.com/repos/code stable main", "pkg": "code"}},
    "Sublime Text":     {"deb": {"name": "sublimehq", "key": "https://download.sublimetext.com/sublimehq-pub.gpg",
                                 "repo": "https://download.sublimetext.com/ apt/stable/", "pkg": "sublime-text"}},
    "Git":              {"pkg": "git"},
    # Ubuntu-family: docker.io, or Docker's Ubuntu repo keyed on UBUNTU_CODENAME.
    # get.docker.com mis-detects Zorin/Mint as Debian and writes a trixie repo.
    # That script remains the fallback only when this is not an Ubuntu derivative.
    # An existing docker-ce install is left alone (docker.io conflicts with it).
    "Docker":           {"pkg": "docker.io",
                         "script": "set -e; . /etc/os-release; id=${ID:-}; like=${ID_LIKE:-}; "
                                   "if dpkg-query -W -f '${Status}' docker-ce 2>/dev/null | grep -q 'install ok installed'; then "
                                   "echo 'docker-ce is already installed — leaving it in place.'; exit 0; fi; "
                                   "ubuntu_family=0; "
                                   "case \"$id\" in ubuntu|linuxmint|mint|pop|zorin|elementary|neon|tuxedo) ubuntu_family=1;; esac; "
                                   "echo \"$like\" | grep -qw ubuntu && ubuntu_family=1; "
                                   "if [ \"$ubuntu_family\" = 1 ]; then "
                                   "code=${UBUNTU_CODENAME:-${VERSION_CODENAME:-noble}}; "
                                   "if apt-cache policy docker.io 2>/dev/null | grep -q 'Candidate:' && "
                                   "! apt-cache policy docker.io 2>/dev/null | grep -q 'Candidate: (none)'; then "
                                   "sudo apt-get update -q; sudo apt-get install -y docker.io; "
                                   "sudo systemctl enable --now docker || true; exit 0; fi; "
                                   "sudo install -m 0755 -d /etc/apt/keyrings; "
                                   "curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg; "
                                   "sudo chmod a+r /etc/apt/keyrings/docker.gpg; "
                                   "arch=$(dpkg --print-architecture); "
                                   "echo \"deb [arch=${arch} signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu ${code} stable\" "
                                   "| sudo tee /etc/apt/sources.list.d/docker.list >/dev/null; "
                                   "sudo apt-get update -q; "
                                   "sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin; "
                                   "exit 0; fi; "
                                   "curl -fsSL https://get.docker.com | sudo sh",
                         "script_root": True},
    "Node.js (LTS)":    {"script": "curl -fsSL https://deb.nodesource.com/setup_lts.x | sudo -E bash - "
                                    "&& sudo apt-get install -y nodejs", "script_root": True},
    "DBeaver":          {"flatpak": "io.dbeaver.DBeaverCommunity"},
    "Bruno":            {"flatpak": "com.usebruno.Bruno"},
    "Postman":          {"snap": "postman", "flatpak": "com.getpostman.Postman"},
    "Kitty Terminal":   {"pkg": "kitty"},
    "Lazygit":          {"script": "set -e; "
                                    "if apt-cache policy lazygit 2>/dev/null | grep -q 'Candidate:' && "
                                    "! apt-cache policy lazygit 2>/dev/null | grep -q 'Candidate: (none)'; then "
                                    "sudo apt-get install -y lazygit; exit 0; fi; "
                                    "ver=$(curl -fsSL https://api.github.com/repos/jesseduffield/lazygit/releases/latest "
                                    "| grep -oE '\"tag_name\": *\"v[0-9.]+\"' | grep -oE 'v[0-9.]+' | head -1); "
                                    "[ -n \"$ver\" ]; arch=$(uname -m); "
                                    "case \"$arch\" in x86_64|amd64) a=x86_64;; aarch64|arm64) a=arm64;; "
                                    "*) echo \"Unsupported arch: $arch\" >&2; exit 1;; esac; "
                                    "curl -fL -o /tmp/lazygit.tar.gz "
                                    "\"https://github.com/jesseduffield/lazygit/releases/download/${ver}/lazygit_${ver#v}_Linux_${a}.tar.gz\"; "
                                    "sudo tar -C /usr/local/bin -xzf /tmp/lazygit.tar.gz lazygit; "
                                    "sudo chmod 755 /usr/local/bin/lazygit",
                         "script_root": True},
    "Neovim":           {"pkg": "neovim", "flatpak": "io.neovim.nvim"},
    "GitHub CLI (gh)":  {"deb": {"name": "githubcli", "dearmor": False,
                                 "key": "https://cli.github.com/packages/githubcli-archive-keyring.gpg",
                                 "repo": "https://cli.github.com/packages stable main", "pkg": "gh"}},
    "Insomnia":         {"flatpak": "rest.insomnia.Insomnia"},
    "Meld":             {"pkg": "meld", "flatpak": "org.gnome.meld"},
    "Zellij":           {"script": "bash <(curl -L https://zellij.dev/launch)"},
    "Tabby Terminal":   {"script": "set -e; url=$(curl -fsSL "
                                    "https://api.github.com/repos/Eugeny/tabby/releases/latest "
                                    "| grep -oE 'https://[^\"[:space:]]+tabby-[^\"]+-linux-x64\\.deb' | head -1); "
                                    "[ -n \"$url\" ]; curl -fL -o /tmp/tabby.deb \"$url\"; "
                                    "sudo apt-get install -y /tmp/tabby.deb",
                         "script_root": True},
    "Podman":           {"pkg": "podman"},
    "Modern CLI Pack":  {"pkg": "ripgrep fd-find bat eza fzf zoxide"},
    "Alacritty":        {"pkg": "alacritty"},
    "Beekeeper Studio": {"flatpak": "io.beekeeperstudio.Studio"},
    "Zeal":             {"pkg": "zeal", "flatpak": "org.zealdocs.Zeal"},
    "GitKraken":        {"flatpak": "com.axosoft.GitKraken"},
    "Zed":              {"script": "curl -f https://zed.dev/install.sh | sh",
                         "flatpak": "dev.zed.Zed"},
    "Helix":            {"pkg": "helix", "flatpak": "com.helix_editor.Helix",
                         "snap": "helix", "classic": True},
    "Warp":             {"deb": {"name": "warpdotdev", "dearmor": False,
                                 "key": "https://releases.warp.dev/linux/keys/warp.asc",
                                 "repo": "https://releases.warp.dev/linux/deb stable main", "pkg": "warp-terminal"}},
    "Ghostty":          {"snap": "ghostty", "classic": True},
    "Distrobox":        {"pkg": "distrobox"},
    "Fish Shell":       {"pkg": "fish"},
    "tmux":             {"pkg": "tmux"},
    "Starship":         {"script": "curl -sS https://starship.rs/install.sh | sh -s -- -y", "script_root": True},
    "JetBrains Toolbox": {"script": "set -e; mkdir -p \"$HOME/Applications\"; "
                                    "curl -fL -o /tmp/jetbrains-toolbox.tar.gz "
                                    "\"https://data.services.jetbrains.com/products/download"
                                    "?code=TBA&platform=linux\"; "
                                    "tar xzf /tmp/jetbrains-toolbox.tar.gz -C \"$HOME/Applications\"; "
                                    "bin=$(find \"$HOME/Applications\" -maxdepth 2 -type f -name jetbrains-toolbox | head -1); "
                                    "[ -n \"$bin\" ]; \"$bin\" &"
                                    "echo \"JetBrains Toolbox launched from $bin\""},
    "Android Studio":   {"flatpak": "com.google.AndroidStudio",
                         "snap": "android-studio", "classic": True},
    # ── System Tools ──
    "Timeshift":        {"pkg": "timeshift"},
    "Stacer":           {"pkg": "stacer"},
    "GParted":          {"pkg": "gparted"},
    "BleachBit":        {"pkg": "bleachbit", "flatpak": "org.bleachbit.BleachBit"},
    "Synaptic":         {"pkg": "synaptic"},
    # Cross-distro: install Flatpak via the native package manager, then add Flathub.
    "Flatpak + Flathub": {"script": "set -e; "
                                    "if command -v flatpak >/dev/null; then :; "
                                    "elif command -v apt-get >/dev/null; then sudo apt-get install -y flatpak; "
                                    "elif command -v dnf >/dev/null; then sudo dnf install -y flatpak; "
                                    "elif command -v zypper >/dev/null; then sudo zypper install -y flatpak; "
                                    "elif command -v pacman >/dev/null; then sudo pacman -S --noconfirm flatpak; "
                                    "elif command -v apk >/dev/null; then sudo apk add flatpak; "
                                    "else echo 'No known package manager to install Flatpak' >&2; exit 1; fi; "
                                    "sudo flatpak remote-add --if-not-exists flathub "
                                    "https://dl.flathub.org/repo/flathub.flatpakrepo",
                          "script_root": True},
    "GNOME Tweaks":     {"pkg": "gnome-tweaks"},
    "Cockpit":          {"pkg": "cockpit"},
    "Fastfetch":        {"script": "set -e; "
                                    "if apt-cache policy fastfetch 2>/dev/null | grep -q 'Candidate:' && "
                                    "! apt-cache policy fastfetch 2>/dev/null | grep -q 'Candidate: (none)'; then "
                                    "sudo apt-get install -y fastfetch; exit 0; fi; "
                                    "arch=$(uname -m); "
                                    "case \"$arch\" in x86_64|amd64) deb=fastfetch-linux-amd64.deb;; "
                                    "aarch64|arm64) deb=fastfetch-linux-aarch64.deb;; "
                                    "*) echo \"Unsupported arch: $arch\" >&2; exit 1;; esac; "
                                    "url=$(curl -fsSL https://api.github.com/repos/fastfetch-cli/fastfetch/releases/latest "
                                    "| grep -oE \"https://[^\"]+${deb}\" | head -1); "
                                    "[ -n \"$url\" ]; curl -fL -o /tmp/fastfetch.deb \"$url\"; "
                                    "sudo apt-get install -y /tmp/fastfetch.deb",
                         "script_root": True},
    "Flatseal":         {"flatpak": "com.github.tchx84.Flatseal"},
    "Mission Center":   {"flatpak": "io.missioncenter.MissionCenter"},
    "VirtualBox":       {"pkg": "virtualbox"},
    "virt-manager":     {"pkg": "virt-manager qemu-kvm libvirt-daemon-system libvirt-clients bridge-utils"},
    "Extension Manager": {"flatpak": "com.mattjakeman.ExtensionManager"},
    "TLP":              {"pkg": "tlp tlp-rdw"},
    "GNOME Boxes":      {"pkg": "gnome-boxes", "flatpak": "org.gnome.Boxes"},
    "Waydroid":         {"script": "curl -fsSL https://repo.waydro.id | sudo bash "
                                    "&& sudo apt-get install -y waydroid", "script_root": True},
    "OpenRGB":          {"flatpak": "org.openrgb.OpenRGB"},
    "Solaar":           {"pkg": "solaar", "flatpak": "io.github.pwr_solaar.solaar"},
    "CoreCtrl":         {"pkg": "corectrl"},
    "Warehouse":        {"flatpak": "io.github.flattool.Warehouse"},
    # ── Files & Sync ──
    "FileZilla":        {"pkg": "filezilla", "flatpak": "org.filezillaproject.Filezilla"},
    "Rclone":           {"pkg": "rclone"},
    "Nextcloud Client": {"pkg": "nextcloud-desktop", "flatpak": "com.nextcloud.desktopclient.nextcloud"},
    "qBittorrent":      {"pkg": "qbittorrent", "flatpak": "org.qbittorrent.qBittorrent"},
    "KeePassXC":        {"pkg": "keepassxc", "flatpak": "org.keepassxc.KeePassXC"},
    "Syncthing":        {"pkg": "syncthing"},
    "LocalSend":        {"flatpak": "org.localsend.localsend_app"},
    "Cryptomator":      {"flatpak": "org.cryptomator.Cryptomator"},
    "Bitwarden":        {"flatpak": "com.bitwarden.desktop"},
    "Déjà Dup Backups": {"pkg": "deja-dup", "flatpak": "org.gnome.DejaDup"},
    "KDE Connect":      {"pkg": "kdeconnect"},
    "Transmission":     {"pkg": "transmission-gtk", "flatpak": "com.transmissionbt.Transmission"},
    "Deluge":           {"pkg": "deluge", "flatpak": "org.deluge_torrent.deluge"},
    "Pika Backup":      {"flatpak": "org.gnome.World.PikaBackup"},
    "Proton Pass":      {"flatpak": "me.proton.Pass"},
    # ── Utilities ──
    "Flameshot":        {"pkg": "flameshot", "flatpak": "org.flameshot.Flameshot"},
    "CopyQ":            {"pkg": "copyq", "flatpak": "com.github.hluk.copyq"},
    "Calibre":          {"pkg": "calibre", "flatpak": "com.calibre_ebook.calibre"},
    "Steam":            {"flatpak": "com.valvesoftware.Steam"},
    "btop / htop":      {"pkg": "btop htop"},
    # neofetch was discontinued upstream (2024) and dropped from newer Ubuntu, so
    # a bare `apt install neofetch` now fails there. Try it first (older distros
    # still ship it), then its maintained forks neowofetch / fastfetch.
    "neofetch":         {"pkg": ["neofetch", "neowofetch", "fastfetch"]},
    "Dev Essentials Pack": {"pkg": "build-essential curl wget git unzip htop tree"},
    "Kooha":            {"flatpak": "io.github.seadve.Kooha"},
    "Czkawka":          {"flatpak": "com.github.qarmin.czkawka"},
    "OnionShare":       {"pkg": "onionshare", "flatpak": "org.onionshare.OnionShare"},
    "Ulauncher":        {"script": "set -e; . /etc/os-release; id=${ID:-}; like=${ID_LIKE:-}; "
                                    "if apt-cache policy ulauncher 2>/dev/null | grep -q 'Candidate:' && "
                                    "! apt-cache policy ulauncher 2>/dev/null | grep -q 'Candidate: (none)'; then "
                                    "sudo apt-get install -y ulauncher; exit 0; fi; "
                                    "ubuntu_family=0; "
                                    "case \"$id\" in ubuntu|linuxmint|mint|pop|zorin|elementary|neon|tuxedo) ubuntu_family=1;; esac; "
                                    "echo \"$like\" | grep -qw ubuntu && ubuntu_family=1; "
                                    "if [ \"$ubuntu_family\" = 1 ] && command -v add-apt-repository >/dev/null; then "
                                    "sudo add-apt-repository -y ppa:agornostal/ulauncher; "
                                    "sudo apt-get update -q; sudo apt-get install -y ulauncher; exit 0; fi; "
                                    "url=$(curl -fsSL https://api.github.com/repos/Ulauncher/Ulauncher/releases/latest "
                                    "| grep -oE 'https://[^\"]+ulauncher_[^\"]+_all\\.deb' | head -1); "
                                    "[ -n \"$url\" ]; curl -fL -o /tmp/ulauncher.deb \"$url\"; "
                                    "sudo apt-get install -y /tmp/ulauncher.deb",
                         "script_root": True},
    "Espanso":          {"script": "set -e; "
                                    "sess=${XDG_SESSION_TYPE:-x11}; "
                                    "asset=espanso-debian-x11-amd64.deb; "
                                    "case \"$sess\" in wayland) asset=espanso-debian-wayland-amd64.deb;; esac; "
                                    "url=$(curl -fsSL "
                                    "https://api.github.com/repos/espanso/espanso/releases/latest "
                                    "| grep -oE \"https://[^\"]+$asset\" | head -1); "
                                    "[ -n \"$url\" ]; curl -fL -o /tmp/espanso.deb \"$url\"; "
                                    "sudo apt-get install -y /tmp/espanso.deb; "
                                    "espanso service register || true; espanso start || true",
                         "script_root": True},
    "Variety":          {"pkg": "variety"},
    "Gear Lever":       {"flatpak": "it.mijorus.gearlever"},
    # Ventoy is a portable tool (no apt/snap/flatpak): download the latest Linux
    # tarball from its GitHub releases and extract it to ~/Applications. No sudo
    # needed to install; the user runs VentoyGUI from that folder.
    "Ventoy":           {"script": "set -e; ver=$(curl -fsSL "
                                    "https://api.github.com/repos/ventoy/Ventoy/releases/latest "
                                    "| grep -oE '\"tag_name\": *\"v[0-9.]+\"' | grep -oE '[0-9.]+' | head -1); "
                                    "[ -n \"$ver\" ]; mkdir -p \"$HOME/Applications\"; "
                                    "curl -fL -o /tmp/ventoy.tar.gz "
                                    "\"https://github.com/ventoy/Ventoy/releases/download/v$ver/ventoy-$ver-linux.tar.gz\"; "
                                    "tar xzf /tmp/ventoy.tar.gz -C \"$HOME/Applications\"; "
                                    "echo \"Ventoy $ver installed to ~/Applications/ventoy-$ver — "
                                    "open that folder and run VentoyGUI.x86_64 to launch it.\""},
    # balenaEtcher ships an official .deb on its GitHub releases (no apt repo).
    # Fetch the newest amd64 .deb and install it. If the download can't be found
    # (network/API), the script exits non-zero and the installer falls back to AI.
    "balenaEtcher":     {"script": "set -e; url=$(curl -fsSL "
                                    "https://api.github.com/repos/balena-io/etcher/releases/latest "
                                    "| grep -oE 'https://[^\"[:space:]]+_amd64\\.deb' | head -1); "
                                    "[ -n \"$url\" ]; curl -fL -o /tmp/balena-etcher.deb \"$url\"; "
                                    "sudo apt-get install -y /tmp/balena-etcher.deb",
                         "script_root": True},
    "yt-dlp":           {"pkg": "yt-dlp"},
    "Blanket":          {"flatpak": "com.rafaelmardojai.Blanket"},
    "Stellarium":       {"pkg": "stellarium", "flatpak": "org.stellarium.Stellarium"},
    # ── Gaming ──
    "Lutris":           {"pkg": "lutris", "flatpak": "net.lutris.Lutris"},
    "Heroic Games Launcher": {"flatpak": "com.heroicgameslauncher.hgl"},
    "Bottles":          {"flatpak": "com.usebottles.bottles"},
    "ProtonUp-Qt":      {"flatpak": "net.davidotek.pupgui2"},
    "RetroArch":        {"pkg": "retroarch", "flatpak": "org.libretro.RetroArch"},
    "Prism Launcher":   {"flatpak": "org.prismlauncher.PrismLauncher"},
    "Cartridges":       {"flatpak": "page.kramo.Cartridges"},
    # ── Security ──
    "Gufw Firewall":    {"pkg": "gufw"},
    "ClamAV + ClamTk":  {"pkg": "clamav clamtk"},
    "Wireshark":        {"pkg": "wireshark", "flatpak": "org.wireshark.Wireshark"},
    "VeraCrypt":        {"script": "set -e; . /etc/os-release; "
                                    "uver=${VERSION_ID:-24.04}; "
                                    "case \"${UBUNTU_CODENAME:-}\" in "
                                    "noble) uver=24.04;; jammy) uver=22.04;; focal) uver=20.04;; "
                                    "oracular) uver=24.10;; plucky) uver=25.04;; esac; "
                                    "url=$(curl -fsSL https://api.github.com/repos/veracrypt/VeraCrypt/releases/latest "
                                    "| grep -oE \"https://[^\"]+Ubuntu-${uver}-amd64\\.deb\" | head -1); "
                                    "if [ -z \"$url\" ]; then "
                                    "url=$(curl -fsSL https://api.github.com/repos/veracrypt/VeraCrypt/releases/latest "
                                    "| grep -oE 'https://[^\"]+Ubuntu-24\\.04-amd64\\.deb' | head -1); fi; "
                                    "[ -n \"$url\" ]; curl -fL -o /tmp/veracrypt.deb \"$url\"; "
                                    "sudo apt-get install -y /tmp/veracrypt.deb",
                         "script_root": True},
    "Proton VPN":       {"deb": {"name": "protonvpn", "dearmor": False,
                                 "key": "https://repo.protonvpn.com/debian/public_key.asc",
                                 "repo": "https://repo.protonvpn.com/debian stable main",
                                 "pkg": "proton-vpn-gnome-desktop"}},
    "Mullvad VPN":      {"deb": {"name": "mullvad", "dearmor": False,
                                 "key": "https://repository.mullvad.net/deb/mullvad-keyring.asc",
                                 "repo": "https://repository.mullvad.net/deb/stable stable main",
                                 "pkg": "mullvad-vpn"}},
    "OpenSnitch":       {"pkg": "opensnitch python3-opensnitch-ui"},
    # ── Free & open-source games ──
    "SuperTuxKart":     {"pkg": "supertuxkart", "flatpak": "net.supertuxkart.SuperTuxKart"},
    "0 A.D.":           {"pkg": "0ad", "flatpak": "com.play0ad.zeroad"},
    "Luanti (Minetest)": {"pkg": "minetest", "flatpak": "org.luanti.luanti"},
    "Battle for Wesnoth": {"pkg": "wesnoth", "flatpak": "org.wesnoth.Wesnoth"},
    "Xonotic":          {"flatpak": "org.xonotic.Xonotic"},
    "OpenTTD":          {"pkg": "openttd", "flatpak": "org.openttd.OpenTTD"},
    "Warzone 2100":     {"pkg": "warzone2100", "flatpak": "net.wz2100.wz2100"},
    "Veloren":          {"flatpak": "net.veloren.veloren"},
    "Mindustry":        {"flatpak": "com.github.Anuken.Mindustry"},
    "OpenRA":           {"flatpak": "net.openra.OpenRA"},
    "Shattered Pixel Dungeon": {"flatpak": "com.shatteredpixel.shatteredpixeldungeon"},
    "SuperTux":         {"pkg": "supertux", "flatpak": "org.supertuxproject.SuperTux"},
    "Endless Sky":      {"pkg": "endless-sky", "flatpak": "io.github.endless_sky.endless_sky"},
    "Hedgewars":        {"pkg": "hedgewars", "flatpak": "org.hedgewars.Hedgewars"},
    "Widelands":        {"pkg": "widelands", "flatpak": "org.widelands.Widelands"},
    "Freeciv":          {"pkg": "freeciv", "flatpak": "org.freeciv.gtk322"},
    "Cataclysm: DDA":   {"flatpak": "org.cataclysmdda.CataclysmDDA"},

    # ── AI Tools catalog (menu [99]) — same deterministic map so AI Tools never
    # need the AI for a known install. Names must match AI_CATALOG entries.
    "Cursor":           {"deb": {"name": "cursor", "key": "https://downloads.cursor.com/keys/anysphere.asc",
                                 "repo": "https://downloads.cursor.com/aptrepo stable main",
                                 "pkg": "cursor"},
                         "script": "set -e; arch=$(uname -m); "
                                   "case $arch in x86_64|amd64) plat=linux-x64;; aarch64|arm64) plat=linux-arm64;; "
                                   "*) echo \"Unsupported arch: $arch\" >&2; exit 1;; esac; "
                                   "json=$(curl -fsSL \"https://www.cursor.com/api/download?platform=${plat}&releaseTrack=stable\"); "
                                   "if command -v dpkg >/dev/null; then "
                                   "url=$(printf '%s' \"$json\" | python3 -c \"import sys,json; "
                                   "d=json.load(sys.stdin); print(d.get('debUrl') or '')\"); "
                                   "[ -n \"$url\" ]; curl -fL -o /tmp/cursor.pkg \"$url\"; "
                                   "sudo apt-get install -y /tmp/cursor.pkg; "
                                   "elif command -v rpm >/dev/null; then "
                                   "url=$(printf '%s' \"$json\" | python3 -c \"import sys,json; "
                                   "d=json.load(sys.stdin); print(d.get('rpmUrl') or '')\"); "
                                   "[ -n \"$url\" ]; curl -fL -o /tmp/cursor.pkg \"$url\"; "
                                   "sudo rpm -Uvh /tmp/cursor.pkg; "
                                   "else echo 'Need dpkg or rpm to install Cursor' >&2; exit 1; fi",
                         "script_root": True},
    "Windsurf":         {"deb": {"name": "windsurf", "dearmor": False,
                                 "key": "https://windsurf-stable.codeiumdata.com/wVxQEIWkwPUEAGf3/windsurf.gpg",
                                 "repo": "https://windsurf-stable.codeiumdata.com/wVxQEIWkwPUEAGf3/apt stable main",
                                 "pkg": "windsurf"}},
    "Claude Code":      {"script": _native_cli_install_script(
                            "https://claude.ai/install.sh", "claude",
                            "Start with: claude   (terminal agent — not the Claude Desktop app).")},
    "Claude Desktop":   {"deb": {"name": "claude-desktop",
                                 "key": "https://downloads.claude.ai/claude-desktop/key.asc",
                                 "repo": "https://downloads.claude.ai/claude-desktop/apt/stable stable main",
                                 "pkg": "claude-desktop",
                                 "arch": "amd64,arm64"},
                         "script": "set -e; "
                                   "if command -v apt-get >/dev/null 2>&1; then "
                                   "sudo apt-get update -q; "
                                   "sudo apt-get install -y curl gnupg; "
                                   "sudo install -m 0755 -d /etc/apt/keyrings; "
                                   "curl -fsSL https://downloads.claude.ai/claude-desktop/key.asc "
                                   "| sudo gpg --dearmor -o /etc/apt/keyrings/claude-desktop.gpg; "
                                   "sudo chmod a+r /etc/apt/keyrings/claude-desktop.gpg; "
                                   "echo 'deb [arch=amd64,arm64 signed-by=/etc/apt/keyrings/claude-desktop.gpg] "
                                   "https://downloads.claude.ai/claude-desktop/apt/stable stable main' "
                                   "| sudo tee /etc/apt/sources.list.d/claude-desktop.list >/dev/null; "
                                   "sudo apt-get update -q; "
                                   "sudo apt-get install -y claude-desktop; "
                                   "echo 'Open Claude from the app menu, or run: claude-desktop'; "
                                   "exit 0; fi; "
                                   "echo 'Claude Desktop on Linux is officially Ubuntu/Debian (.deb) only.' >&2; "
                                   "echo 'On other distros use the Claude Code CLI: curl -fsSL https://claude.ai/install.sh | bash' >&2; "
                                   "exit 1",
                         "script_root": True},
    "OpenAI Codex CLI": {"script": _native_cli_install_script(
                            "https://chatgpt.com/codex/install.sh", "codex",
                            "Start with: codex")},
    "Gemini CLI":       {"script": _npm_user_cli_script(
                            "@google/gemini-cli", "gemini", 20),
                         "script_root": True},
    "GitHub Copilot CLI": {"script": _native_cli_install_script(
                            "https://gh.io/copilot-install", "copilot",
                            "Start with: copilot")},
    "Aider":            {"script": "pipx install aider-chat || "
                                   "(python3 -m pip install --user pipx && python3 -m pipx ensurepath && "
                                   "python3 -m pipx install aider-chat)"},
    "Goose":            {"script": "curl -fsSL "
                                   "https://github.com/aaif-goose/goose/releases/download/stable/download_cli.sh | bash"},
    "Cline":            {"script": "code --install-extension saoudrizwan.claude-dev"},
    "Continue.dev":     {"script": "code --install-extension Continue.continue"},
    "Ollama":           {"script": "curl -fsSL https://ollama.com/install.sh | sh", "script_root": True},
    "GPT4All":          {"flatpak": "io.gpt4all.gpt4all"},
    "Jan":              {"flatpak": "ai.jan.Jan"},
    "LM Studio":        {"flatpak": "ai.lmstudio.lm-studio"},
    "Open WebUI":       {"script": "docker run -d -p 3000:8080 "
                                   "--add-host=host.docker.internal:host-gateway "
                                   "-v open-webui:/app/backend/data --name open-webui --restart always "
                                   "ghcr.io/open-webui/open-webui:main"},
    "LocalAI":          {"script": "docker run -d -p 8080:8080 --name local-ai --restart always "
                                   "localai/localai:latest"},
    "Whisper":          {"script": "pipx install openai-whisper || "
                                   "(python3 -m pip install --user pipx && python3 -m pipx ensurepath && "
                                   "python3 -m pipx install openai-whisper)"},
    "ChatGPT Desktop":  {"snap": "chatgpt-desktop"},
    # ── Wave A (v6.86.0) ──
    "Sober":            {"flatpak": "org.vinegarhq.Sober"},
    "Dolphin Emulator": {"flatpak": "org.DolphinEmu.dolphin-emu"},
    "PPSSPP":           {"flatpak": "org.ppsspp.PPSSPP"},
    "ScummVM":          {"pkg": "scummvm", "flatpak": "org.scummvm.ScummVM"},
    "Modrinth App":     {"flatpak": "com.modrinth.ModrinthApp"},
    "Vesktop":          {"flatpak": "dev.vencord.Vesktop"},
    "Dropbox":          {"flatpak": "com.dropbox.Client"},
    "MEGA Sync":        {"script": "set -e; . /etc/os-release; ver=${VERSION_ID:-24.04}; "
                                   "base=https://mega.nz/linux/repo/xUbuntu_${ver}/amd64; "
                                   "curl -fsSL -o /tmp/megasync.deb "
                                   "\"$base/megasync-xUbuntu_${ver}_amd64.deb\" "
                                   "|| curl -fsSL -o /tmp/megasync.deb "
                                   "\"https://mega.nz/linux/repo/xUbuntu_24.04/amd64/megasync-xUbuntu_24.04_amd64.deb\"; "
                                   "sudo apt-get install -y /tmp/megasync.deb",
                         "script_root": True},
    "Proton Mail":      {"flatpak": "me.proton.Mail"},
    "Notion (Cohesion)": {"flatpak": "io.github.brunofin.Cohesion"},
    "PDF Arranger":     {"pkg": "pdfarranger", "flatpak": "com.github.jeromerobert.pdfarranger"},
    "Master PDF Editor": {"flatpak": "net.code_industry.MasterPDFEditor"},
    "EasyEffects":      {"flatpak": "com.github.wwmm.easyeffects"},
    "Godot Engine":     {"flatpak": "org.godotengine.Godot"},
    "Unity Hub":        {"flatpak": "com.unity.UnityHub"},
    "Tailscale":        {"script": "curl -fsSL https://tailscale.com/install.sh | sh",
                         "script_root": True},
    "NordVPN":          {"script": "sh <(curl -sSf https://downloads.nordcdn.com/apps/linux/install.sh)",
                         "script_root": True},
    "Organic Maps":     {"flatpak": "app.organicmaps.desktop"},
    "GnuCash":          {"pkg": "gnucash", "flatpak": "org.gnucash.GnuCash"},
    "HomeBank":         {"pkg": "homebank", "flatpak": "fr.free.Homebank"},
    "VSCodium":         {"flatpak": "com.vscodium.codium"},
    # ── Ubuntu / Debian daily-driver gaps (v7.4.0) ──
    "Wine":             {"pkg": "wine", "flatpak": "org.winehq.Wine"},
    "Multimedia Codecs": {"script": "set -e; . /etc/os-release; "
                                   "like=${ID_LIKE:-}; id=${ID:-}; "
                                   "if [ \"$id\" = ubuntu ] || [ \"$id\" = linuxmint ] "
                                   "|| [ \"$id\" = pop ] || [ \"$id\" = elementary ] "
                                   "|| [ \"$id\" = zorin ] || echo \"$like\" | grep -q ubuntu; then "
                                   "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y "
                                   "ubuntu-restricted-extras ffmpeg "
                                   "|| sudo apt-get install -y ubuntu-restricted-extras; "
                                   "else sudo apt-get install -y ffmpeg libavcodec-extra "
                                   "gstreamer1.0-libav gstreamer1.0-plugins-bad "
                                   "gstreamer1.0-plugins-ugly "
                                   "|| sudo apt-get install -y ffmpeg libavcodec-extra; fi",
                         "script_root": True},
    "1Password":        {"flatpak": "com.onepassword.OnePassword"},
    "Piper":            {"pkg": "piper", "flatpak": "org.freedesktop.Piper"},
    "Helvum":           {"pkg": "helvum", "flatpak": "org.pipewire.Helvum"},
    "qpwgraph":         {"pkg": "qpwgraph", "flatpak": "org.rncbc.qpwgraph"},
    # Proton Drive has no Flathub app yet — open the official download page.
    "Proton Drive":     {"script": "xdg-open https://proton.me/drive/download >/dev/null 2>&1 || "
                                    "sensible-browser https://proton.me/drive/download >/dev/null 2>&1 || "
                                    "echo 'Open https://proton.me/drive/download for the Linux package.'"},
    "Trayscale":        {"flatpak": "dev.deedles.Trayscale"},
    "Caffeine":         {"pkg": "caffeine"},
    "Google Earth Pro": {"flatpak": "com.google.EarthPro"},
    "FFmpeg":           {"pkg": "ffmpeg"},
}


# Apps that genuinely cannot be a one-command install (registration walls, manual
# downloads, or per-machine PWA setup). These intentionally use the AI's guided
# flow — there is no deterministic method to offer. Kept deliberately tiny.
# Includes AI Tools catalog entries that are multi-step or vendor-gated.
_CATALOG_GUIDED = {
    "Zoho Mail",               # per-machine PWA: detect browser, create --app launcher
    "DaVinci Resolve",         # free-registration download wall + GPU checks
    "Msty",                    # vendor download page; no stable public .deb/Flatpak id yet
    "Local AI Starter Pack",   # multi-step stack (Ollama + model + Open WebUI)
}


def _apt_vendor_repo_cmd(d):
    """Build the modern, signed-by apt-repo install for a vendor app that ships an
    official Debian repository (Opera, Chrome, Brave, …). This is the NATIVE .deb
    install a Debian/Ubuntu user wants — no Snap/Flatpak needed — and it keeps the
    app updating through `apt upgrade`. Uses a per-app keyring under
    /etc/apt/keyrings (not deprecated apt-key). Needs curl + gpg."""
    name    = d["name"]
    keyring = f"/etc/apt/keyrings/{name}.gpg"
    listf   = f"/etc/apt/sources.list.d/{name}.list"
    arch    = d.get("arch", "amd64")
    # ASCII-armored keys need dearmor; keys already in binary .gpg form are saved
    # as-is. `install -m 0755 -d` is idempotent, so re-installs are safe.
    fetch = (f"curl -fsSL {d['key']} | sudo gpg --dearmor -o {keyring}"
             if d.get("dearmor", True)
             else f"sudo curl -fsSL {d['key']} -o {keyring}")
    return " && ".join([
        "sudo install -m 0755 -d /etc/apt/keyrings",
        fetch,
        f"sudo chmod a+r {keyring}",
        f"echo 'deb [arch={arch} signed-by={keyring}] {d['repo']}' "
        f"| sudo tee {listf} > /dev/null",
        "sudo apt-get update",
        f"sudo apt-get install -y {d['pkg']}",
    ])


def _local_deb_for(pkg):
    """If the user already downloaded this vendor's .deb (e.g. it's sitting in
    ~/Downloads), return its path so we install THAT instead of re-fetching from a
    slow vendor mirror. Matches <pkg>*.deb, newest first."""
    import glob
    pats = []
    for d in ("~/Downloads", "~/downloads", "~"):
        base = os.path.expanduser(d)
        pats += glob.glob(os.path.join(base, f"{pkg}*.deb"))
        pats += glob.glob(os.path.join(base, f"{pkg.replace('-', '_')}*.deb"))
    pats = [p for p in set(pats) if os.path.isfile(p)]
    if not pats:
        return None
    return max(pats, key=lambda p: os.path.getmtime(p))


def _downloaded_installer_for(spec):
    """Look in ~/Downloads (etc.) for an already-downloaded .deb that matches ANY
    package name we know for this catalog app — the vendor .deb package, the native
    distro package, or the snap name. Returns the newest matching file, or None.
    This lets us install what the user already fetched instead of re-downloading
    from a slow vendor mirror."""
    cands = []
    if spec.get("deb"):
        cands.append(spec["deb"].get("pkg"))
    pkg = spec.get("pkg")
    if isinstance(pkg, list):        # rename-fallback list (e.g. neofetch/neowofetch)
        cands += pkg
    elif pkg:
        cands.append(pkg)
    if spec.get("snap"):
        cands.append(spec["snap"])
    for pkg in cands:
        if not pkg:
            continue
        # A "pkg" may be a space-separated SET (e.g. "btop htop"); a downloaded
        # .deb only ever matches a single package name, so try each token.
        for name in str(pkg).split():
            hit = _local_deb_for(name)
            if hit:
                return hit
    return None


def _flathub_install_cmd(fid, pm="apt"):
    """Install a Flathub app deterministically — auto-enabling Flatpak + the
    Flathub remote first if they're missing (so a machine without Flatpak, like a
    stock Ubuntu, still installs the app with no AI). System-wide so it shows up
    in the app menu. Uses the detected package manager when Flatpak itself must
    be installed (not apt-only)."""
    parts = []
    if not shutil.which("flatpak"):
        bootstrap = {
            "apt":    "sudo apt-get install -y flatpak",
            "dnf":    "sudo dnf install -y flatpak",
            "yum":    "sudo yum install -y flatpak",
            "zypper": "sudo zypper install -y flatpak",
            "pacman": "sudo pacman -S --noconfirm flatpak",
            "apk":    "sudo apk add flatpak",
        }.get(pm)
        if bootstrap:
            parts.append(bootstrap)
        else:
            # Unknown package manager and no flatpak — cannot proceed deterministically.
            parts.append("echo 'Flatpak is not installed and no known package manager "
                         "can install it' >&2; exit 1")
    parts.append("sudo flatpak remote-add --if-not-exists flathub "
                 "https://dl.flathub.org/repo/flathub.flatpakrepo")
    parts.append(f"sudo flatpak install -y flathub {fid}")
    return " && ".join(parts)


def _native_pkg_cmd(pm, pkg):
    """Install command for a native distro package. `pkg` is normally a string
    (one package, or a space-separated set). It may also be a LIST of alternative
    package names to try in order — for apps whose package was renamed or dropped
    across releases (e.g. neofetch was discontinued upstream and replaced by
    neowofetch, then fastfetch). On apt we chain them with `||` so the first one
    that actually exists gets installed; every `sudo apt-get` still gets the
    noninteractive + live-progress hardening (run_cmd_live rewrites each one)."""
    if isinstance(pkg, list):
        if pm == "apt":
            return " || ".join(f"sudo apt-get install -y {p}" for p in pkg if p)
        pkg = pkg[0]   # rename fallbacks are Debian-specific; other distros use the first
    return {
        "apt":    f"sudo apt-get install -y {pkg}",
        "dnf":    f"sudo dnf install -y {pkg}",
        "yum":    f"sudo yum install -y {pkg}",
        "zypper": f"sudo zypper install -y {pkg}",
        "pacman": f"sudo pacman -S --noconfirm {pkg}",
        "apk":    f"sudo apk add {pkg}",
    }.get(pm)


def _catalog_install_plan(entry, bctx):
    """Ordered list of deterministic install ATTEMPTS for a catalog entry:
    [(command, requires_root, label), ...]. The installer runs them in order and
    only falls back to the AI if EVERY one fails — so a single method missing a
    package (e.g. apt no longer carries it) transparently tries the app's Flatpak
    or Snap instead of dead-ending at the AI. Order is the user's install
    priority:
      1. an already-downloaded installer file in ~/Downloads (never re-fetch)
      2. apt  — in-repo package, then the vendor's official .deb apt repo
      3. Flatpak (Flathub, auto-enabling Flatpak on apt systems)
      4. Snap
      5. official upstream installer script
    Returns [] for an entry with no deterministic method (see _CATALOG_GUIDED)."""
    spec = _CATALOG_INSTALL.get(entry.get("name", ""))
    if not spec:
        return []
    pm = (bctx.get("pkg_mgr") or "").strip()
    plan = []
    # 1. Already-downloaded installer file — install THAT, never re-download.
    #    (A downloaded .deb is only usable on apt/dpkg systems.)
    if pm == "apt":
        local = _downloaded_installer_for(spec)
        if local:
            plan.append((f"sudo apt-get install -y {shlex.quote(local)}", True, "downloaded installer"))
    # Ubuntu ships Firefox, Chromium and Thunderbird as snaps. One install,
    # not an apt transitional package plus a Flatpak duplicate.
    snap_pref = _UBUNTU_SNAP_PREFERRED.get(entry.get("name", ""))
    if (snap_pref and pm == "apt" and _prefers_ubuntu_snaps() and shutil.which("snap")
            and not plan):
        if _snap_installed(snap_pref):
            plan.append((
                f"echo '{snap_pref} is already installed (snap) — nothing to do.'",
                False, "already installed"))
        else:
            classic = " --classic" if spec.get("classic") else ""
            q = shlex.quote(snap_pref)
            plan.append((f"sudo snap install {q}{classic}", True, "Snap"))
        return plan
    if entry.get("name") == "Docker" and pm == "apt":
        if _dpkg_status_installed("docker-ce"):
            plan.append((
                "echo 'docker-ce is already installed — nothing to do.'",
                False, "already installed"))
            return plan
        if _dpkg_status_installed("docker.io"):
            plan.append((
                "echo 'docker.io is already installed — nothing to do.'",
                False, "already installed"))
            return plan
    # 2a. apt / native distro package.
    pkg = spec.get("pkg")
    if (pm == "apt" and isinstance(pkg, str) and _is_ubuntu_family()
            and re.search(r"(?:^|\s)qemu-kvm(?:\s|$)", pkg)):
        pkg = re.sub(r"(^|\s)qemu-kvm(\s|$)", r"\1qemu-system-x86\2", pkg)
    if pkg:
        native = _native_pkg_cmd(pm, pkg)
        if native:
            plan.append((native, True, f"{pm or 'native'} package"))
    # 2b. Vendor's official apt repo (native .deb, keeps updating via apt).
    deb = spec.get("deb")
    if deb and pm == "apt" and shutil.which("curl") and shutil.which("gpg"):
        plan.append((_apt_vendor_repo_cmd(deb), True, "vendor apt repo"))
    # 3. Flathub — auto-enables Flatpak on known package managers, so it works
    #    with no AI even when Flatpak is not yet installed.
    fid = spec.get("flatpak")
    _FLATPAK_BOOTSTRAP_PMS = {"apt", "dnf", "yum", "zypper", "pacman", "apk"}
    if fid and (shutil.which("flatpak") or pm in _FLATPAK_BOOTSTRAP_PMS):
        plan.append((_flathub_install_cmd(fid, pm or "apt"), True, "Flatpak (Flathub)"))
    # 4. Snap (classic confinement where the app needs it).
    snap = spec.get("snap")
    if snap and shutil.which("snap"):
        classic = " --classic" if spec.get("classic") else ""
        plan.append((f"sudo snap install {snap}{classic}", True, "Snap"))
    # 5. Official upstream installer script (curl|sh, download .deb, etc).
    sc = spec.get("script")
    if sc:
        plan.append((sc, bool(spec.get("script_root")), "installer script"))
    return plan


def _catalog_deterministic_cmd(entry, bctx):
    """The PRIMARY deterministic install command for an entry as (command,
    requires_root), or None if the entry has no deterministic method. Thin
    back-compat wrapper over _catalog_install_plan (which the installer uses to
    try every method before the AI)."""
    plan = _catalog_install_plan(entry, bctx)
    if not plan:
        return None
    cmd, requires_root, _label = plan[0]
    return (cmd, requires_root)


def _install_catalog_entry(entry, bctx, sudo_state):
    """Install a catalog entry deterministically (no AI), trying EVERY known
    method for the app in priority order (Downloads → apt → Flatpak → Snap →
    script) until one succeeds. Returns True on a clean install; False only when
    no method exists or every one failed (the caller then falls back to the AI).
    A deliberate user cancel (Ctrl-C) stops immediately — it never advances to the
    next method or to the AI."""
    plan = _catalog_install_plan(entry, bctx)
    if not plan:
        return False
    # Never bypass the danger gate, even for our own install recipes.
    plan = [step for step in plan if not is_dangerous(step[0])]
    if not plan:
        return False
    for idx, (cmd, requires_root, label) in enumerate(plan):
        if idx:
            warn(f"Trying {label} instead…")
        print(f"  {DIM}$ {cmd}{R}")
        # Browsers/large vendor apps are big downloads from the vendor's own
        # server, which can be slow regardless of your connection. Set the
        # expectation so the live timer reads as "working", not "stuck".
        if "://" in cmd:
            print(f"  {DIM}Downloading from the vendor — this can be 100+ MB and take a few "
                  f"minutes on a slow connection. The % below is live; Ctrl-C to cancel.{R}")
        pw = None
        if requires_root:
            if sudo_state.get("pw") is None:
                sudo_state["pw"] = get_or_cache_sudo_password()
            pw = sudo_state["pw"]
        rc, _, err_out = run_cmd_live(cmd, sudo_password=pw, timeout=1800)
        if rc == 0:
            ok(f"{entry['name']} installed.")
            if entry.get("name") == "Claude Desktop":
                print(f"  {DIM}Open Claude from the app menu, or run: claude-desktop{R}")
                print(f"  {DIM}This is the desktop chat app. Claude Code is the terminal "
                      f"command `claude`.{R}")
            return True
        # A deliberate user cancel must STOP — never fall through to another
        # method or the AI and silently restart what they just cancelled. Ctrl-C
        # on a piped shell command comes back as exit 130 (SIGINT) or 143
        # (SIGTERM), NOT -1.
        if rc in (130, 143) or (rc == -1 and "Cancelled" in (err_out or "")):
            raise KeyboardInterrupt
        last_rc = rc
    warn(f"Direct install didn't complete (exit {last_rc}) — letting the AI handle {entry['name']}.")
    return False


def _run_catalog_picker(backend, bctx, slog, *, catalog, title, intro, item_label, history_tag):
    """Shared multi-select picker used by both Install Apps ([30]) and AI Tools
    ([40]). Renders the catalog grouped by category, accepts numbers/ranges,
    confirms, then runs each prompt through the agentic engine."""
    hdr(title)
    print(f"\n  {DIM}{intro}{R}")

    def _render(entries):
        # Group by category, preserving the order each category first appears.
        # Rendering an arbitrary subset lets us show live search results too.
        cats, by_cat = [], {}
        for entry in entries:
            if entry["cat"] not in by_cat:
                by_cat[entry["cat"]] = []
                cats.append(entry["cat"])
            by_cat[entry["cat"]].append(entry)
        for cat in cats:
            print(f"\n  {BOLD}{CYAN}{cat.upper()}{R}")
            for entry in by_cat[cat]:
                num = f"[{entry['id']:>3}]"
                name = f"{BOLD}{entry['name']}{R}".ljust(38 + len(BOLD) + len(R))
                print(f"   {C(num, GREEN)}  {name}  {DIM}{entry['desc']}{R}")

    def _match(term):
        t = term.lower()
        return [e for e in catalog
                if t in e["name"].lower() or t in e["desc"].lower() or t in e["cat"].lower()]

    # Search-and-select loop: a word filters the list; numbers/ranges select.
    term = ""
    chosen = None
    while chosen is None:
        entries = catalog if not term else _match(term)
        if term and not entries:
            warn(f"No {item_label} match '{term}'. Try another word, "
                 f"or type {BOLD}*{R}{YELLOW} to show the full catalog.")
            # Stay on the empty search — don't dump 200+ apps onto the user.
            print(f"\n  {DIM}Pick numbers, type another search word, "
                  f"{BOLD}*{R}{DIM}=all, {BOLD}q{R}{DIM}=cancel.{R}")
            try:
                sel = input(f"\n  {BOLD}Pick {item_label} or search:{R} ").strip()
            except (EOFError, KeyboardInterrupt):
                return
            low = sel.lower()
            if not sel or _is_back(sel):
                return
            if sel == "*" or low in ("all", "clear", "reset"):
                term = ""
                continue
            if sel.startswith("/"):
                term = sel[1:].strip()
                continue
            term = sel
            continue
        if term:
            print(f"\n  {BOLD}{GREEN}🔎 {len(entries)} result(s) for '{term}'{R}   "
                  f"{DIM}(type {BOLD}*{R}{DIM} to show all again){R}")
        _render(entries)
        print(f"\n  {DIM}Pick numbers ('1'  '1,3,5'  '1-5'), or type a word to "
              f"{BOLD}search{R}{DIM} (e.g. 'photo', 'browser', 'backup'). 'q' cancels.{R}")
        try:
            sel = input(f"\n  {BOLD}Pick {item_label} or search:{R} ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        low = sel.lower()
        if not sel or _is_back(sel):
            return
        if sel == "*" or low in ("all", "clear", "reset"):
            term = ""
            continue
        if sel.startswith("/"):                       # explicit search: "/photo"
            term = sel[1:].strip()
            continue
        if not any(ch.isdigit() for ch in sel):       # any word → search
            term = sel
            continue
        ids = _parse_app_selection(sel, max_id=len(catalog))
        if not ids:
            if any(ch.isalpha() for ch in sel):        # e.g. "3d printing" → search
                term = sel
                continue
            warn(f"Couldn't parse '{sel}'. Use numbers like '1' or '1,5,14', or type a word to search.")
            continue
        chosen = [e for e in catalog if e["id"] in ids]
    print(f"\n  {BOLD}You're about to install {len(chosen)} {item_label}:{R}")
    for entry in chosen:
        print(f"   {GREEN}•{R} {BOLD}{entry['name']}{R}  {DIM}({entry['cat']}){R}")
    try:
        confirm = input(f"\n  {BOLD}Proceed?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if confirm not in ("y", "yes"):
        info("Cancelled — nothing was installed.")
        return

    sudo_state = {"pw": None}
    for i, entry in enumerate(chosen, 1):
        section(f"[{i}/{len(chosen)}] Installing {entry['name']}")
        try:
            # Deterministic first: a known app installs by its known method, no AI.
            # Only fall back to the AI when there's no method or it doesn't complete.
            if not _install_catalog_entry(entry, bctx, sudo_state):
                agentic_engine(backend, _distro_adapt_prompt(entry["prompt"], bctx), bctx, slog)
        except KeyboardInterrupt:
            warn(f"Cancelled. Skipping remaining {item_label}.")
            return
        _history_append(f"Install {entry['name']}", history_tag)

    if len(chosen) > 1:
        print(f"\n  {GREEN}{BOLD}✓ Finished installing {len(chosen)} {item_label}.{R}")


def feat_install_apps(backend, bctx, slog):
    """Quick app installer — 220+ app catalog covering browsers, communication,
    office, media, graphics, developer tools, system tools, files & sync,
    utilities, gaming, security, and free/open-source games. Each entry maps to a
    natural-language install prompt;
    the agentic engine picks the right method (apt / snap / flatpak / vendor
    repo) for the user's distro and confirms before running anything."""
    _run_catalog_picker(
        backend, bctx, slog,
        catalog=APP_CATALOG,
        title="Install Apps — Quick Catalog",
        intro="Pick one or more apps. TuxGenie picks the right install method "
              "for your distro and shows every command before running it.",
        item_label="app(s)",
        history_tag="install_apps",
    )


# ── Official App Store icons (never invented monograms) ──────────────────────
# Real vendor artwork, downloaded once at package build / first GUI launch.
# The shell only ever embeds local data URIs — no remote CDNs in the HTML.

_ICON_FLATPAK_EXTRA = {
    "Google Chrome": "com.google.Chrome",
    "Vivaldi": "com.vivaldi.Vivaldi",
    "Microsoft Edge": "com.microsoft.Edge",
    "Visual Studio Code": "com.visualstudio.code",
    "Sublime Text": "com.sublimetext.three",
    "AnyDesk": "com.anydesk.Anydesk",
    "GNOME Tweaks": "org.gnome.tweaks",
    "Plex Media Server": "tv.plex.PlexDesktop",
    "balenaEtcher": "io.balena.etcher",
    "Proton VPN": "com.protonvpn.www",
    "Mullvad VPN": "net.mullvad.MullvadVPN",
    "NordVPN": "com.nordvpn.NordVPN",
    "Caffeine": "net.launchpad.caffeine",
    "GParted": "org.gnome.GParted",
    "Timeshift": "io.github.teejee2008.timeshift",
    "Stacer": "com.github.oguzhaninan.Stacer",
    "Syncthing": "me.kozec.syncthingtk",
    "DaVinci Resolve": "com.blackmagicdesign.resolve",
}

_ICON_DIRECT = {
    "Git": ("https://git-scm.com/images/logos/downloads/Git-Icon-1788C.png",),
    "Cursor": ("https://www.cursor.com/apple-touch-icon.png",),
    "Ollama": ("https://ollama.com/public/ollama.png",),
    "Docker": ("https://github.com/docker.png?size=128",),
    "Node.js (LTS)": ("https://github.com/nodejs.png?size=128",),
    "GitHub CLI (gh)": ("https://github.com/cli.png?size=128",),
    "Zoho Mail": ("https://www.zoho.com/mail/images/zoho-mail-logo.png",
                  "https://www.zoho.com/mail/img/favicon.ico"),
    "Ulaa Browser": ("https://ulaa.com/favicon.ico",),
    "Windsurf": ("https://windsurf.com/favicon.ico",),
    "Claude Code": ("https://www.anthropic.com/favicon.ico",),
    "Claude Desktop": ("https://www.anthropic.com/favicon.ico",),
    "GitHub Copilot CLI": ("https://github.githubassets.com/favicons/favicon.png",),
    "Cline": ("https://github.com/cline.png?size=128",),
    "Continue.dev": ("https://github.com/continuedev.png?size=128",),
    "Aider": ("https://github.com/Aider-AI.png?size=128",),
    "Goose": ("https://github.com/block.png?size=128",),
    "Msty": ("https://msty.ai/favicon.ico",),
    "Open WebUI": ("https://github.com/open-webui.png?size=128",),
    "LocalAI": ("https://github.com/mudler.png?size=128",),
    "Whisper": ("https://github.com/openai.png?size=128",),
    "FFmpeg": ("https://github.com/FFmpeg.png?size=128",),
    "yt-dlp": ("https://github.com/yt-dlp.png?size=128",),
    "Starship": ("https://starship.rs/icon.png",),
    "Zellij": ("https://github.com/zellij-org.png?size=128",),
    "Podman": ("https://github.com/containers.png?size=128",),
    "Fish Shell": ("https://github.com/fish-shell.png?size=128",),
    "tmux": ("https://github.com/tmux.png?size=128",),
    "Kitty Terminal": ("https://sw.kovidgoyal.net/kitty/_static/kitty.svg",
                       "https://github.com/kovidgoyal.png?size=128"),
    "Rclone": ("https://github.com/rclone.png?size=128",),
    "Ventoy": ("https://github.com/ventoy.png?size=128",),
    "Tailscale": ("https://github.com/tailscale.png?size=128",),
    "Aspera Hub": ("https://www.tuxgenie.com/tuxgenie-256.png",),
    "Aspera Connect": ("https://www.tuxgenie.com/tuxgenie-256.png",),
    "Rambox": ("https://github.com/ramboxapp.png?size=128",),
    "TeamViewer": ("https://www.teamviewer.com/favicon.ico",),
    "Lazygit": ("https://github.com/jesseduffield.png?size=128",),
    "Timeshift": ("https://github.com/linuxmint.png?size=128",),
    "Stacer": ("https://github.com/oguzhaninan.png?size=128",),
    "GParted": ("https://github.com/GNOME.png?size=128",),
    "Synaptic": ("https://github.com/mvo5.png?size=128",),
    "btop / htop": ("https://github.com/aristocratos.png?size=128",),
    "neofetch": ("https://github.com/dylanaraps.png?size=128",),
    "Tabby Terminal": ("https://github.com/Eugeny.png?size=128",),
    "JetBrains Toolbox": (
        "https://resources.jetbrains.com/storage/products/company/brand/logos/Toolbox_icon.svg",),
    "Alacritty": ("https://github.com/alacritty.png?size=128",),
    "GNOME Tweaks": ("https://github.com/GNOME.png?size=128",),
    "Cockpit": ("https://github.com/cockpit-project.png?size=128",),
    "Fastfetch": ("https://github.com/fastfetch-cli.png?size=128",),
    "balenaEtcher": ("https://github.com/balena-io.png?size=128",),
    "Gufw Firewall": ("https://github.com/thefanclub.png?size=128",),
    "ClamAV + ClamTk": ("https://github.com/Cisco-Talos.png?size=128",),
    "DaVinci Resolve": ("https://www.blackmagicdesign.com/favicon.ico",),
    "VirtualBox": ("https://www.virtualbox.org/graphics/vbox_logo2_gradient.png",),
    "virt-manager": ("https://github.com/virt-manager.png?size=128",),
    "TLP": ("https://github.com/linrunner.png?size=128",),
    "KDE Connect": ("https://github.com/KDE.png?size=128",),
    "Proton Pass": ("https://proton.me/favicons/apple-touch-icon.png",),
    "Ulauncher": ("https://github.com/Ulauncher.png?size=128",),
    "Espanso": ("https://github.com/espanso.png?size=128",),
    "Variety": ("https://github.com/varietywalls.png?size=128",),
    "Mullvad VPN": ("https://github.com/mullvad.png?size=128",),
    "OpenSnitch": ("https://github.com/evilsocket.png?size=128",),
    "Warp": ("https://github.com/warpdotdev.png?size=128",),
    "Ghostty": ("https://github.com/ghostty-org.png?size=128",),
    "Distrobox": ("https://github.com/89luca89.png?size=128",),
    "Waydroid": ("https://github.com/waydroid.png?size=128",),
    "Jellyfin Server": ("https://github.com/jellyfin.png?size=128",),
    "Flatpak + Flathub": ("https://github.com/flatpak.png?size=128",
                          "https://flathub.org/favicon.ico"),
    "VeraCrypt": ("https://github.com/veracrypt.png?size=128",),
    "CoreCtrl": ("https://github.com/corectrl.png?size=128",),
    "Arattai": ("https://github.com/zoho.png?size=128",),
    "MEGA Sync": ("https://github.com/meganz.png?size=128",),
    "NordVPN": ("https://github.com/NordSecurity.png?size=128",),
    "1Password": ("https://1password.com/favicon.ico",),
    "Proton Drive": ("https://proton.me/favicons/apple-touch-icon.png",),
    "Trayscale": ("https://github.com/DeedleFake.png?size=128",),
    "OpenAI Codex CLI": ("https://github.com/openai.png?size=128",),
    "Gemini CLI": ("https://www.google.com/images/branding/product/2x/gemini_48dp.png",),
    "ChatGPT Desktop": ("https://github.com/openai.png?size=128",),
    "Local AI Starter Pack": ("https://ollama.com/public/ollama.png",),
}


def catalog_icon_slug(name):
    """Stable filename stem for a catalog app (brave-browser, google-chrome)."""
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s or "app"


def catalog_icon_app_id(name):
    """Flathub app-id used only to fetch the official icon (not to install)."""
    spec = _CATALOG_INSTALL.get(name) or {}
    fp = spec.get("flatpak")
    if isinstance(fp, str) and fp.strip():
        return fp.strip()
    extra = _ICON_FLATPAK_EXTRA.get(name)
    return extra if extra else None


def catalog_icon_urls(name):
    """Candidate official-icon URLs, Flathub first, then vendor artwork."""
    urls = []
    app_id = catalog_icon_app_id(name)
    if app_id:
        # Prefer 64×64 first — 128×128 icons base64-bloat the WebKit deck on
        # small PCs (the shell used to embed every icon as a data: URI).
        urls.append(
            f"https://dl.flathub.org/repo/appstream/x86_64/icons/64x64/{app_id}.png")
        urls.append(
            f"https://dl.flathub.org/repo/appstream/x86_64/icons/128x128/{app_id}.png")
    for u in _ICON_DIRECT.get(name, ()):
        if u and u not in urls:
            urls.append(u)
    return urls


def catalog_icon_dirs():
    """Search paths: user cache, packaged icons, source checkout."""
    xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return [
        os.path.join(xdg, "tuxgenie", "app-icons"),
        "/usr/share/tuxgenie/app-icons",
        "/usr/local/share/tuxgenie/app-icons",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "app-icons"),
    ]


def catalog_icon_user_dir():
    xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(xdg, "tuxgenie", "app-icons")


def _icon_ext_for(data):
    if not data or len(data) < 16:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data[:4] in (b"\x00\x00\x01\x00", b"\x00\x00\x02\x00"):
        return ".ico"
    head = data.lstrip()[:64].lower()
    if head.startswith(b"<svg") or head.startswith(b"<?xml"):
        if b"<svg" in data[:400].lower():
            return ".svg"
    return None


def catalog_icon_path(name):
    """Absolute path of a cached official icon, or None."""
    slug = catalog_icon_slug(name)
    for folder in catalog_icon_dirs():
        if not os.path.isdir(folder):
            continue
        for ext in (".png", ".jpg", ".webp", ".svg", ".ico", ".gif"):
            path = os.path.join(folder, slug + ext)
            if os.path.isfile(path) and os.path.getsize(path) > 32:
                return path
    return None


# Hard cap for App Store artwork. Marketing PNGs / SVGs above this are skipped
# so tuxgenie-app cannot embed megabytes of base64 into the control deck.
_ICON_MAX_BYTES = 48_000


def catalog_icon_data_uri(name):
    """data: URI for the shell (empty string when the icon is not cached yet).

    Oversized files return "" — callers should prefer catalog_icon_ref().
    """
    path = catalog_icon_path(name)
    if not path:
        return ""
    try:
        if os.path.getsize(path) > _ICON_MAX_BYTES:
            return ""
        with open(path, "rb") as fh:
            raw = fh.read(_ICON_MAX_BYTES + 1)
    except OSError:
        return ""
    if len(raw) > _ICON_MAX_BYTES:
        return ""
    ext = _icon_ext_for(raw)
    if not ext:
        return ""
    mime = {
        ".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif",
        ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon",
    }[ext]
    import base64
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


def catalog_icon_ref(name):
    """Shell icon reference: file:// path (preferred) or a small data: URI.

    file:// keeps the Python/WebKit HTML heap small — the image is decoded
    once by the renderer instead of being copied as base64 into every JSON
    payload. Empty string when no usable icon is cached.
    """
    path = catalog_icon_path(name)
    if not path:
        return ""
    try:
        size = os.path.getsize(path)
    except OSError:
        return ""
    if size > _ICON_MAX_BYTES:
        return ""
    abs_path = os.path.abspath(path)
    # Quote only the path segments; keep leading slash for absolute file URLs.
    from urllib.parse import quote
    return "file://" + quote(abs_path, safe="/")


_CATALOG_INSTALL_INDEX = None  # lazy: target/pkg/flatpak/snap → catalog name


def _catalog_install_index():
    """Map install targets (apt pkg, flatpak id, snap name) → catalog display name."""
    global _CATALOG_INSTALL_INDEX
    if _CATALOG_INSTALL_INDEX is not None:
        return _CATALOG_INSTALL_INDEX
    idx = {}
    for cname, spec in (_CATALOG_INSTALL or {}).items():
        if not isinstance(spec, dict):
            continue
        for key in ("flatpak", "snap"):
            val = spec.get(key)
            if isinstance(val, str) and val.strip():
                idx[val.strip().lower()] = cname
        pkg = spec.get("pkg")
        if isinstance(pkg, str):
            for p in pkg.split():
                idx[p.strip().lower()] = cname
        deb = spec.get("deb")
        if isinstance(deb, dict):
            for k in ("pkg", "name"):
                val = deb.get(k)
                if isinstance(val, str) and val.strip():
                    idx[val.strip().lower()] = cname
    # Also index by catalog entry name / slug for free-form matches.
    for e in list(APP_CATALOG) + list(AI_CATALOG):
        n = e.get("name") or ""
        if n:
            idx[n.lower()] = n
            idx[catalog_icon_slug(n)] = n
    _CATALOG_INSTALL_INDEX = idx
    return idx


def catalog_name_for_installed(name="", method="", target=""):
    """Best catalog display name for an installed apt/snap/flatpak app, or ''."""
    idx = _catalog_install_index()
    for key in (target, name):
        k = (key or "").strip().lower()
        if k and k in idx:
            return idx[k]
    # Flatpak ids sometimes differ only by case; apt titles differ by spacing.
    t = (target or "").strip().lower()
    n = (name or "").strip().lower().replace(" ", "-")
    if t in idx:
        return idx[t]
    if n in idx:
        return idx[n]
    return ""


def installed_app_icon_ref(name="", method="", target=""):
    """file:// icon for an installed app when it matches the App Store cache."""
    cname = catalog_name_for_installed(name, method, target)
    if not cname:
        return ""
    return catalog_icon_ref(cname)


def installed_app_theme_icons(name="", method="", target=""):
    """Candidate GTK/icon-theme names for an installed app (Mint XFCE friendly)."""
    out = []
    seen = set()

    def _add(x):
        x = (x or "").strip()
        if not x or x in seen:
            return
        seen.add(x)
        out.append(x)

    t = (target or "").strip()
    n = (name or "").strip()
    if method == "flatpak" and t:
        _add(t)
        _add(t.split(".")[-1] if "." in t else t)
        _add(t.replace(".", "-").lower())
    if method in ("apt", "snap") and t:
        _add(t)
        _add(t.replace("-", ""))
    if n:
        _add(n.lower().replace(" ", "-"))
        _add(n.lower().replace(" ", ""))
        _add(n.lower())
    cname = catalog_name_for_installed(name, method, target)
    if cname:
        _add(catalog_icon_slug(cname))
        _add(cname.lower().replace(" ", "-"))
    return out


def _icon_http_get(url, timeout=18):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"TuxGenie/{__version__} (+https://www.tuxgenie.com)",
            "Accept": "image/png,image/*,application/json;q=0.8,*/*;q=0.5",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _flathub_icon_from_api(app_id):
    """Resolve the current official Flathub media URL for an app-id."""
    if not app_id or not re.match(r"^[\w.-]+$", app_id):
        return ""
    try:
        raw = _icon_http_get(f"https://flathub.org/api/v2/appstream/{app_id}", timeout=12)
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return ""
    icon = data.get("icon") if isinstance(data, dict) else None
    if isinstance(icon, str) and icon.startswith("https://"):
        return icon
    return ""


def _write_icon_file(dest_dir, name, data):
    ext = _icon_ext_for(data)
    if not ext:
        return None
    # Skip huge "icons" (full logos / marketing art) — they blow up the GUI.
    if not data or len(data) > _ICON_MAX_BYTES:
        return None
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, catalog_icon_slug(name) + ext)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    return path


def catalog_icon_names():
    seen, names = set(), []
    for e in list(APP_CATALOG) + list(AI_CATALOG):
        n = e.get("name")
        if n and n not in seen:
            seen.add(n)
            names.append(n)
    return names


def ensure_catalog_icons(dest=None, names=None, progress=None):
    """Download missing official icons into dest (user cache by default).

    Safe to call from the GUI (user space) or create_deb.py (package build).
    Debian postinst must NOT call this — maintainer scripts cannot use the
    network. Returns the number of icons newly written.
    """
    dest = dest or catalog_icon_user_dir()
    names = list(names or catalog_icon_names())
    os.makedirs(dest, exist_ok=True)
    written = 0

    def _already(name):
        slug = catalog_icon_slug(name)
        for ext in (".png", ".jpg", ".webp", ".svg", ".ico", ".gif"):
            path = os.path.join(dest, slug + ext)
            if os.path.isfile(path) and os.path.getsize(path) > 32:
                return True
        return False

    def _one(name):
        if _already(name):
            return False
        tried = []
        for url in catalog_icon_urls(name):
            tried.append(url)
            try:
                data = _icon_http_get(url)
                if _write_icon_file(dest, name, data):
                    return True
            except Exception:
                continue
        app_id = catalog_icon_app_id(name)
        if app_id:
            api = _flathub_icon_from_api(app_id)
            if api and api not in tried:
                try:
                    data = _icon_http_get(api)
                    if _write_icon_file(dest, name, data):
                        return True
                except Exception:
                    pass
        return False

    # Parallel fetch — first install should feel instant, not a crawl.
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(_one, n): n for n in names}
        for fut in as_completed(futs):
            try:
                if fut.result():
                    written += 1
            except Exception:
                pass
            if progress:
                try:
                    progress()
                except Exception:
                    pass
    return written


def catalog_gui_rows(catalog, *, kind="app"):
    """Slim catalog rows for the Unified Shell App Store (no prompts/secrets)."""
    rows = []
    for e in catalog:
        methods = []
        if kind == "app":
            spec = _CATALOG_INSTALL.get(e.get("name", ""), {}) or {}
            if spec.get("pkg") or spec.get("deb"):
                methods.append("native")
            if spec.get("flatpak"):
                methods.append("flatpak")
            if spec.get("snap"):
                methods.append("snap")
            if spec.get("script"):
                methods.append("script")
            if e.get("name") in _CATALOG_GUIDED:
                methods.append("guided")
        rows.append({
            "id": e["id"],
            "name": e["name"],
            "cat": e["cat"],
            "desc": e.get("desc") or "",
            "kind": kind,
            "methods": methods,
            # file:// (or tiny data:) — never embed multi-MB base64 blobs.
            "icon": catalog_icon_ref(e.get("name") or ""),
        })
    return rows


def resolve_catalog_entry(ref, catalog):
    """Resolve a catalog entry by numeric id or unique name substring."""
    ref = (ref or "").strip()
    if not ref:
        return None
    if ref.isdigit():
        eid = int(ref)
        for e in catalog:
            if e.get("id") == eid:
                return e
        return None
    low = ref.lower()
    exact = [e for e in catalog if e.get("name", "").lower() == low]
    if exact:
        return exact[0]
    hits = [e for e in catalog if low in e.get("name", "").lower()]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        warn(f"Several matches for '{ref}' — be more specific "
             f"(or use the catalog id):")
        for e in hits[:12]:
            print(f"   [{e['id']:>3}]  {e['name']}")
        return None
    return None


def cli_install_catalog_ref(ref, backend, bctx, slog, *, catalog=None,
                            history_tag="install_apps", item_label="app"):
    """Install one catalog entry by id/name — used by Unified Shell App Store.
    Reuses the same deterministic installer + AI fallback as the terminal picker.
    Confirmations and sudo stay in THIS terminal session."""
    catalog = APP_CATALOG if catalog is None else catalog
    entry = resolve_catalog_entry(ref, catalog)
    if not entry:
        warn(f"No {item_label} matched '{ref}'. Try a catalog id or full name.")
        return False
    hdr(f"Install {entry['name']}")
    print(f"\n  {BOLD}{entry['name']}{R}  {DIM}({entry['cat']}){R}")
    print(f"  {DIM}{entry.get('desc', '')}{R}")
    try:
        confirm = input(f"\n  {BOLD}Install this {item_label}?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        info("Cancelled — nothing was installed.")
        return False
    if confirm not in ("y", "yes"):
        info("Cancelled — nothing was installed.")
        return False
    sudo_state = {"pw": None}
    section(f"Installing {entry['name']}")
    try:
        if not _install_catalog_entry(entry, bctx, sudo_state):
            agentic_engine(backend, _distro_adapt_prompt(entry["prompt"], bctx), bctx, slog)
    except KeyboardInterrupt:
        warn("Cancelled.")
        return False
    _history_append(f"Install {entry['name']}", history_tag)
    return True


def cli_remove_app_ref(ref, bctx):
    """Remove one installed app by id, name, or method:target (GUI My Apps)."""
    ref = (ref or "").strip()
    if not ref:
        warn("Nothing to remove.")
        return False
    hdr("Remove App")
    print(f"\n  {DIM}Scanning installed apps…{R}")
    apps = _installed_user_apps()
    if not apps:
        info("No removable user apps detected.")
        return False
    chosen = None
    if ":" in ref and not ref.startswith("http"):
        method, target = ref.split(":", 1)
        method, target = method.strip().lower(), target.strip()
        for a in apps:
            if a["method"] == method and a["target"] == target:
                chosen = a
                break
    elif ref.isdigit():
        eid = int(ref)
        for a in apps:
            if a.get("id") == eid:
                chosen = a
                break
    else:
        low = ref.lower()
        exact = [a for a in apps if a["name"].lower() == low or a["target"].lower() == low]
        if len(exact) == 1:
            chosen = exact[0]
        elif len(exact) > 1:
            warn(f"Several matches for '{ref}':")
            for a in exact[:12]:
                print(f"   [{a['id']:>3}]  {a['name']}  {DIM}{a['method']}:{a['target']}{R}")
            return False
        else:
            hits = [a for a in apps if low in a["name"].lower() or low in a["target"].lower()]
            if len(hits) == 1:
                chosen = hits[0]
            elif len(hits) > 1:
                warn(f"Several matches for '{ref}':")
                for a in hits[:12]:
                    print(f"   [{a['id']:>3}]  {a['name']}  {DIM}{a['method']}:{a['target']}{R}")
                return False
    if not chosen:
        warn(f"No installed app matched '{ref}'.")
        return False
    print(f"\n  {BOLD}{YELLOW}⚠  You're about to REMOVE:{R}")
    print(f"   {RED}•{R} {BOLD}{chosen['name']}{R}  {DIM}({chosen['desc']}){R}")
    try:
        confirm = input(f"\n  {BOLD}Uninstall this app?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        info("Cancelled — nothing was removed.")
        return False
    if confirm not in ("y", "yes"):
        info("Cancelled — nothing was removed.")
        return False
    cmd, root = _remove_cmd_for(chosen["method"], chosen["target"], chosen["root"])
    if not cmd or is_dangerous(cmd):
        warn(f"No safe removal method for {chosen['name']}.")
        return False
    section(f"Removing {chosen['name']}")
    print(f"  {DIM}$ {cmd}{R}")
    pw = get_or_cache_sudo_password() if root else None
    try:
        rc, out, err_out = run_cmd_live(cmd, sudo_password=pw, timeout=900)
    except KeyboardInterrupt:
        warn("Cancelled.")
        return False
    if rc in (130, 143) or (rc == -1 and "Cancelled" in (err_out or "")):
        warn("Cancelled.")
        return False
    # Apt often exits 100 after a successful purge when *other* packages
    # (nvidia-dkms, etc.) fail to configure — judge by whether the app is gone.
    if _report_app_remove_result(chosen["name"], chosen["method"], chosen["target"],
                                 rc, out=out or "", err=err_out or ""):
        _offer_leftover_cleanup([chosen])
        _history_append(f"Remove {chosen['name']}", "remove_apps")
        return True
    return False


def _select_entries(entries, item_label):
    """Multi-select picker over a list of {id,name,cat,desc} rows, with search —
    the same UX as the install catalog. Returns the chosen list, or None if the
    user cancels."""
    def _render(rows):
        cats, by = [], {}
        for e in rows:
            if e["cat"] not in by:
                by[e["cat"]] = []; cats.append(e["cat"])
            by[e["cat"]].append(e)
        for c in cats:
            print(f"\n  {BOLD}{CYAN}{c.upper()}{R}")
            for e in by[c]:
                num  = f"[{e['id']:>3}]"
                name = f"{BOLD}{e['name']}{R}".ljust(38 + len(BOLD) + len(R))
                print(f"   {C(num, GREEN)}  {name}  {DIM}{e['desc']}{R}")

    def _match(t):
        t = t.lower()
        return [e for e in entries
                if t in e["name"].lower() or t in e["desc"].lower() or t in e["cat"].lower()]

    term = ""
    while True:
        rows = entries if not term else _match(term)
        if term and not rows:
            warn(f"Nothing matches '{term}'. Showing everything."); term = ""; rows = entries
        if term:
            print(f"\n  {BOLD}{GREEN}🔎 {len(rows)} result(s) for '{term}'{R}   "
                  f"{DIM}(type {BOLD}*{R}{DIM} to show all){R}")
        _render(rows)
        print(f"\n  {DIM}Pick numbers ('1'  '1,3,5'  '1-5'), or type a word to "
              f"{BOLD}search{R}{DIM}. 'q' cancels.{R}")
        try:
            sel = input(f"\n  {BOLD}Pick {item_label} or search:{R} ").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        low = sel.lower()
        if not sel or low in ("q", "quit", "exit", "back"):
            return None
        if sel == "*" or low in ("all", "clear", "reset"):
            term = ""; continue
        if sel.startswith("/"):
            term = sel[1:].strip(); continue
        if not any(ch.isdigit() for ch in sel):
            term = sel; continue
        ids = _parse_app_selection(sel, max_id=len(entries))
        if not ids:
            if any(ch.isalpha() for ch in sel):
                term = sel; continue
            warn("Couldn't parse — use numbers like '1' or '1,5', or a word to search."); continue
        return [e for e in entries if e["id"] in ids]


def _offer_leftover_cleanup(removed):
    """After uninstalling, offer to delete leftover *installer* files (~/Downloads
    or home *.deb) matching the removed apps — pure wasted space, safe to delete.
    Config folders in $HOME are deliberately left alone (that's your data)."""
    import glob
    targets = [e["target"] for e in removed if e["method"] == "apt"]
    if not targets:
        return
    hits = set()
    for t in targets:
        for d in ("~/Downloads", "~/downloads", "~"):
            base = os.path.expanduser(d)
            hits.update(glob.glob(os.path.join(base, f"{t}*.deb")))
            hits.update(glob.glob(os.path.join(base, f"{t.replace('-', '_')}*.deb")))
    hits = sorted(h for h in hits if os.path.isfile(h))
    if not hits:
        return
    total = sum(os.path.getsize(h) for h in hits)
    print(f"\n  {DIM}Leftover installer file(s) from the removed app(s):{R}")
    for h in hits:
        print(f"   {DIM}• {h}  ({os.path.getsize(h)//(1024*1024)} MB){R}")
    try:
        c = input(f"\n  Delete these {len(hits)} file(s) to free ~{total//(1024*1024)} MB? [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if c not in ("y", "yes"):
        info("Left the files in place."); return
    freed = 0
    for h in hits:
        try:
            sz = os.path.getsize(h); os.remove(h); freed += sz
        except Exception as e:
            warn(f"Couldn't delete {h}: {e}")
    ok(f"Freed ~{freed//(1024*1024)} MB.")


def _run_remove_picker(bctx):
    """List the user-facing apps installed on this PC and uninstall the chosen
    ones deterministically (no AI). System-critical packages are never listed."""
    hdr("Remove Apps — installed on this PC")
    print(f"\n  {DIM}Scanning installed apps…{R}")
    apps = _installed_user_apps()
    if not apps:
        info("No removable user apps detected — system packages are hidden for safety.")
        return
    print(f"  {DIM}These are the apps installed on your PC. Pick the ones to uninstall — "
          f"TuxGenie removes each by the right method (apt/snap/flatpak) and shows every "
          f"command first. Essential system packages are hidden so nothing critical can "
          f"be removed.{R}")
    chosen = _select_entries(apps, "app(s) to remove")
    if not chosen:
        info("Cancelled — nothing was removed."); return
    print(f"\n  {BOLD}{YELLOW}⚠  You're about to REMOVE {len(chosen)} app(s):{R}")
    for e in chosen:
        print(f"   {RED}•{R} {BOLD}{e['name']}{R}  {DIM}({e['desc']}){R}")
    try:
        confirm = input(f"\n  {BOLD}Uninstall these?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if confirm not in ("y", "yes"):
        info("Cancelled — nothing was removed."); return

    sudo_state, removed = {"pw": None}, []
    for i, e in enumerate(chosen, 1):
        section(f"[{i}/{len(chosen)}] Removing {e['name']}")
        cmd, root = _remove_cmd_for(e["method"], e["target"], e["root"])
        if not cmd or is_dangerous(cmd):
            warn(f"No safe removal method for {e['name']} — skipped."); continue
        print(f"  {DIM}$ {cmd}{R}")
        pw = None
        if root:
            if sudo_state["pw"] is None:
                sudo_state["pw"] = get_or_cache_sudo_password()
            pw = sudo_state["pw"]
        try:
            rc, out, err_out = run_cmd_live(cmd, sudo_password=pw, timeout=900)
        except KeyboardInterrupt:
            warn("Cancelled. Skipping remaining app(s)."); return
        if rc in (130, 143) or (rc == -1 and "Cancelled" in (err_out or "")):
            warn("Cancelled. Skipping remaining app(s)."); return
        if _report_app_remove_result(e["name"], e["method"], e["target"],
                                     rc, out=out or "", err=err_out or ""):
            removed.append(e)

    if removed:
        _offer_leftover_cleanup(removed)
    if len(removed) > 1:
        print(f"\n  {GREEN}{BOLD}✓ Removed {len(removed)} app(s).{R}")


def feat_remove_apps(backend, bctx, slog):
    """Remove Apps — the mirror of the install catalog. Lists the user-facing apps
    actually installed (apt/snap/flatpak), hides system-critical packages and
    TuxGenie itself, and uninstalls the chosen ones deterministically (no AI),
    showing every command before it runs."""
    _run_remove_picker(bctx)
    _history_append("Remove apps (catalog)", "remove_apps")


AI_CATALOG = [
    # ── AI Code Editors ───────────────────────────────────────────────────────
    {"id": 1,  "name": "Cursor",                "cat": "AI Editors",      "prompt": "Install Cursor, the AI-first code editor (a VS Code fork by Anysphere). Download the official Linux AppImage from https://cursor.com/download (x64), save it under ~/Applications, make it executable, and create a ~/.local/share/applications/cursor.desktop launcher so it shows in the app menu. Optionally also install the Cursor CLI agent with: curl https://cursor.com/install -fsS | bash.", "desc": "AI-first code editor (VS Code fork)"},
    {"id": 2,  "name": "Windsurf",              "cat": "AI Editors",      "prompt": "Install Windsurf, the agentic AI code editor. Use the official apt repo: add the key from https://windsurf-stable.codeiumdata.com/wVxQEIWkwPUEAGf3/windsurf.gpg, add the deb source 'https://windsurf-stable.codeiumdata.com/wVxQEIWkwPUEAGf3/apt stable main', then apt update && apt install windsurf. If that URL has changed, get current instructions from https://windsurf.com/download.", "desc": "Agentic AI code editor"},
    {"id": 3,  "name": "Zed",                   "cat": "AI Editors",      "prompt": "Install Zed, the fast open-source code editor with built-in AI, using the official installer: curl -f https://zed.dev/install.sh | sh.", "desc": "Fast open-source editor with AI"},
    # ── Coding AI (CLIs & agents) ───────────────────────────────────────────────
    {"id": 4,  "name": "Claude Code",           "cat": "Coding AI",       "prompt": "Install Anthropic's Claude Code with the official native installer: curl -fsSL https://claude.ai/install.sh | bash. Do NOT use npm unless the native installer fails. The command is `claude` (not `claude-code`). This is the TERMINAL agent, not Claude Desktop. Verify with `claude --version`. Tell the user to run `claude` and sign in — no sudo, no Node.js required.", "desc": "Terminal coding agent (not the desktop app)"},
    {"id": 5,  "name": "OpenAI Codex CLI",      "cat": "Coding AI",       "prompt": "Install OpenAI Codex CLI with the official installer: curl -fsSL https://chatgpt.com/codex/install.sh | sh. The command is `codex`. Do not require Node.js unless the native installer fails (then npm install -g @openai/codex). Tell the user to sign in.", "desc": "OpenAI's terminal coding agent"},
    {"id": 6,  "name": "Gemini CLI",            "cat": "Coding AI",       "prompt": "Install Google's Gemini CLI: ensure Node.js 20+ and npm, then npm install -g @google/gemini-cli into a user prefix (~/.npm-global) — never sudo npm. The command is `gemini`.", "desc": "Google Gemini AI in your terminal"},
    {"id": 7,  "name": "GitHub Copilot CLI",    "cat": "Coding AI",       "prompt": "Install GitHub Copilot CLI with the official script: curl -fsSL https://gh.io/copilot-install | bash. The command is `copilot`. Do NOT use the retired 'gh extension install github/gh-copilot'. npm (@github/copilot) is only a fallback.", "desc": "GitHub's agentic AI coding CLI"},
    {"id": 8,  "name": "Aider",                 "cat": "Coding AI",       "prompt": "Install aider-chat (the AI pair-programmer for the terminal). Prefer pipx (pipx install aider-chat) so it lives in its own venv. Make sure pipx and Python 3 are installed first.", "desc": "AI pair-programmer in your terminal"},
    {"id": 9,  "name": "Goose",                 "cat": "Coding AI",       "prompt": "Install Goose, the open-source on-machine AI agent (Agentic AI Foundation), using the official installer: curl -fsSL https://github.com/aaif-goose/goose/releases/download/stable/download_cli.sh | bash. Docs are at goose-docs.ai.", "desc": "Open-source local AI agent"},
    {"id": 10, "name": "Cline",                 "cat": "Coding AI",       "prompt": "Install Cline, the autonomous AI coding agent for VS Code: code --install-extension saoudrizwan.claude-dev. Install VS Code first if it isn't present.", "desc": "Autonomous AI agent for VS Code"},
    {"id": 11, "name": "Continue.dev",          "cat": "Coding AI",       "prompt": "Install the Continue.dev open-source AI extension for VS Code: code --install-extension Continue.continue. Make sure VS Code is installed first; if not, install it first.", "desc": "Open-source AI extension for VS Code"},
    # ── Local LLMs — run AI offline, no API key needed ──────────────────────────
    {"id": 12, "name": "Ollama",                "cat": "Local LLMs",      "prompt": "Install Ollama on this Linux system using the official installer from https://ollama.com/install.sh. After install, verify the ollama service is running and report the local API URL.", "desc": "Run local LLMs offline (Llama, Mistral, Qwen)"},
    {"id": 13, "name": "GPT4All",               "cat": "Local LLMs",      "prompt": "Install GPT4All by Nomic to run local LLMs offline with a desktop GUI. Download the official Linux installer from https://github.com/nomic-ai/gpt4all/releases and run it.", "desc": "Run local LLMs offline (desktop GUI)"},
    {"id": 14, "name": "Msty",                  "cat": "Local LLMs",      "prompt": "Install Msty, a desktop app for local and cloud AI chat. Download the official Linux AppImage or .deb from https://msty.ai (see https://docs.msty.app) and install it, creating a launcher entry if it's an AppImage.", "desc": "Local + cloud AI chat, one app"},
    {"id": 15, "name": "Jan",                   "cat": "Local LLMs",      "prompt": "Install Jan AI desktop app for Linux from the official GitHub releases (jan.ai). Prefer the .deb on Debian/Ubuntu or the AppImage otherwise; create a desktop entry if AppImage.", "desc": "Open-source ChatGPT alternative"},
    {"id": 16, "name": "LM Studio",             "cat": "Local LLMs",      "prompt": "Install LM Studio for Linux: download the official AppImage from lmstudio.ai, place it under ~/Applications, make it executable, and create a .desktop entry so it appears in the launcher.", "desc": "GUI to download and run any GGUF model"},
    # ── AI Web UIs & Servers ────────────────────────────────────────────────────
    {"id": 17, "name": "Open WebUI",            "cat": "AI Web UIs & Servers", "prompt": "Install Open WebUI (a ChatGPT-style web UI for Ollama) using the official Docker container: docker run -d -p 3000:8080 --add-host=host.docker.internal:host-gateway -v open-webui:/app/backend/data --name open-webui --restart always ghcr.io/open-webui/open-webui:main. Tell the user to open http://localhost:3000 once running.", "desc": "ChatGPT-style browser UI for local models"},
    {"id": 18, "name": "LocalAI",               "cat": "AI Web UIs & Servers", "prompt": "Install LocalAI, a self-hosted OpenAI-compatible API server, via Docker: docker run -d -p 8080:8080 --name local-ai --restart always localai/localai:latest. Ensure Docker is installed first, then tell the user the API is at http://localhost:8080.", "desc": "Self-hosted OpenAI-compatible API"},
    # ── AI Terminals ──────────────────────────────────────────────────────────
    {"id": 19, "name": "Warp",                  "cat": "AI Terminals",    "prompt": "Install Warp, the AI-powered modern terminal, from its official apt repo: add the key from https://releases.warp.dev/linux/keys/warp.asc, add the deb source 'https://releases.warp.dev/linux/deb stable main', then apt update && apt install warp-terminal. (Downloading the official .deb and running 'apt install ./warp-terminal.deb' also sets up the repo.)", "desc": "AI-powered modern terminal"},
    # ── Voice & Speech ──────────────────────────────────────────────────────────
    {"id": 20, "name": "Whisper",               "cat": "Voice & Speech",  "prompt": "Install OpenAI Whisper for offline speech-to-text via pipx (pipx install openai-whisper) and ensure ffmpeg is also installed via apt.", "desc": "Offline speech-to-text"},
    # ── Cloud AI Apps ─────────────────────────────────────────────────────────
    {"id": 21, "name": "Claude Desktop",        "cat": "Cloud AI Apps",   "prompt": "Install Anthropic's official Claude Desktop app for Linux (beta) from the apt repo: key https://downloads.claude.ai/claude-desktop/key.asc, source 'https://downloads.claude.ai/claude-desktop/apt/stable stable main', then apt install claude-desktop. Launch from the app menu or `claude-desktop`. This is the GUI chat app — distinct from Claude Code (the `claude` terminal agent). Official Linux support is Ubuntu 22.04+/Debian 12+.", "desc": "Claude chat app (GUI) — not Claude Code"},
    {"id": 22, "name": "ChatGPT Desktop",       "cat": "Cloud AI Apps",   "prompt": "Install a ChatGPT desktop client for Linux. If no official OpenAI .deb exists yet for this distro, install the well-maintained community 'chatgpt' Snap (sudo snap install chatgpt-desktop) or a Flatpak as a clearly-labelled alternative — explain to the user it is community-maintained.", "desc": "Desktop client for OpenAI ChatGPT"},
    # ── Starter Pack ────────────────────────────────────────────────────────────
    {"id": 23, "name": "Local AI Starter Pack", "cat": "Starter Packs",   "prompt": "Set up a complete local AI stack on this machine in three steps: 1) Install Ollama via the official installer (https://ollama.com/install.sh). 2) Pull the llama3.2:3b model (small, fast, fits on most laptops). 3) Install Open WebUI via the official Docker container on port 3000. At the end, tell the user the local URL to open and how to start chatting.", "desc": "Ollama + Open WebUI + llama3.2:3b — zero to local AI"},
]


# ── FEATURE 88: Cloud Drive Manager ──────────────────────────────────────────
# Guided rclone wrapper for non-technical users. Persistent dashboard with a
# provider picker, browse, backup/sync, mount, encrypt, remove. Every
# state-changing rclone command goes through _cloud_run(), which shows the
# command, asks y/n/skip, then runs it directly via run_cmd_live — so this
# whole feature works even when the user has no API credits (deterministic
# tasks shouldn't need Claude). Passwords are read via getpass, piped through
# `rclone obscure`, and the plaintext never leaves the local function.

CLOUD_MOUNTS_FILE = os.path.join(CFG_DIR, "cloud-mounts.json")

CLOUD_PROVIDERS = [
    {"id": 1, "name": "Google Drive",            "type": "drive",    "auth": "oauth"},
    {"id": 2, "name": "Dropbox",                 "type": "dropbox",  "auth": "oauth"},
    {"id": 3, "name": "OneDrive",                "type": "onedrive", "auth": "oauth"},
    {"id": 4, "name": "Box",                     "type": "box",      "auth": "oauth"},
    {"id": 5, "name": "pCloud",                  "type": "pcloud",   "auth": "oauth"},
    {"id": 6, "name": "Nextcloud / WebDAV",      "type": "webdav",   "auth": "creds"},
    {"id": 7, "name": "Amazon S3 / S3-compatible","type": "s3",      "auth": "s3"},
]

_PRETTY_TYPE = {
    "drive": "Google Drive", "dropbox": "Dropbox", "onedrive": "OneDrive",
    "box": "Box", "pcloud": "pCloud", "webdav": "WebDAV / Nextcloud",
    "s3": "Amazon S3 / S3-compat", "crypt": "Encrypted overlay",
}

def _cloud_pretty_type(t): return _PRETTY_TYPE.get(t, t)

def _cloud_rclone_installed():
    return shutil.which("rclone") is not None

def _cloud_is_headless():
    """Best-effort headless detection — no GUI session or active SSH."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return True
    return not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))

def _cloud_load_mounts():
    try:
        return json.loads(open(CLOUD_MOUNTS_FILE).read())
    except Exception:
        return []

def _cloud_save_mounts(mounts):
    try:
        with open(CLOUD_MOUNTS_FILE, "w") as f:
            json.dump(mounts, f)
    except Exception:
        pass

def _cloud_list_remotes():
    """Return [(name, type), ...] from `rclone listremotes` + `config dump`."""
    rc, out, _ = run_cmd("rclone listremotes")
    if rc != 0:
        return []
    names = [ln.rstrip(":").strip() for ln in out.splitlines() if ln.strip()]
    types = {}
    rc, out, _ = run_cmd("rclone config dump")
    if rc == 0:
        try:
            for nm, conf in json.loads(out).items():
                types[nm] = conf.get("type", "?")
        except Exception:
            pass
    return [(n, types.get(n, "?")) for n in names]

def _cloud_obscure(plain):
    """Run `rclone obscure` on a plaintext password — never log/print the result."""
    try:
        r = subprocess.run(["rclone", "obscure", plain],
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return ""

def _cloud_verify_remote(name):
    rc, _, _ = run_cmd(f"rclone lsd {shlex.quote(name)}: --max-depth 1", timeout=30)
    return rc == 0

def _cloud_run(cmd, what="", sudo=False, timeout=120, capture=False, hide_in_print=()):
    """Approval-gated direct command runner for the Cloud Sync feature.

    Replaces routing through agentic_engine for deterministic rclone commands —
    works without an API key and never asks Claude to interpret what we asked
    for. Mirrors the existing safety model: shows the command, asks for y/n/s,
    runs it with sudo if needed.

    Args:
        cmd:    the command to run (shell string).
        what:   plain-English description shown above the command.
        sudo:   if True, ensures sudo_pw is fetched even if cmd doesn't start with sudo.
        timeout: seconds before SIGKILL.
        capture: if True, returns stdout/stderr without printing them (for verifies).
        hide_in_print: substrings of `cmd` to redact when SHOWING the command
                       (so obscured passwords or tokens don't appear on screen).

    Returns:
        (rc, stdout, stderr). rc=-1 means user skipped/cancelled.
    """
    display_cmd = cmd
    for h in hide_in_print:
        if h:
            display_cmd = display_cmd.replace(h, "***")
    if what:
        print(f"\n  {CYAN}▶{R} {BOLD}{what}{R}")
    print(f"  {DIM}$ {display_cmd}{R}")
    try:
        ans = input(f"  {BOLD}Run it?{R} {C('[y]',GREEN,BOLD)} yes  "
                    f"{C('[n]',RED,BOLD)} no  {C('[s]',YELLOW,BOLD)} skip: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return -1, "", "Cancelled"
    if ans in ("n", "no"):
        info("Cancelled."); return -1, "", "Cancelled by user"
    if ans in ("s", "skip"):
        info("Skipped."); return -1, "", "Skipped by user"
    if ans not in ("y", "yes", ""):
        info("Cancelled."); return -1, "", "Cancelled"

    sudo_pw = None
    if sudo or cmd.strip().startswith("sudo"):
        try:
            sudo_pw = get_or_cache_sudo_password()
        except KeyboardInterrupt:
            return -1, "", "Cancelled"

    if capture:
        rc, stdout, stderr = run_cmd(cmd, timeout=timeout)
    else:
        print(f"  {CYAN}▶ Running…{R}")
        rc, stdout, stderr = run_cmd_live(cmd, sudo_password=sudo_pw, timeout=timeout)
    if rc == 0:
        ok("Done.")
    elif rc == -1:
        warn(f"Cancelled or timed out after {timeout}s.")
    else:
        warn(f"Exit {rc}.")
    return rc, stdout, stderr


def _cloud_render_dashboard(remotes):
    hdr("Cloud Sync — your drives in one place")
    section(f"Your cloud drives  ({len(remotes)})")
    if not remotes:
        print(f"    {DIM}No cloud drives connected yet.{R}")
        print(f"    {DIM}Press [1] below to add your first one (takes ~1 minute).{R}")
    else:
        for i, (name, t) in enumerate(remotes, 1):
            print(f"    {BLUE}{BOLD}{i}.{R}  {BOLD}{name.ljust(20)}{R}  "
                  f"{DIM}{_cloud_pretty_type(t).ljust(22)}{R}  {GREEN}{BOLD}✔ connected{R}")
    print(f"\n  {BOLD}What would you like to do?{R}")
    rows = [
        ("1", "Add a cloud drive",   "Google Drive · Dropbox · OneDrive · …"),
        ("2", "Browse a drive",      "Walk folders without opening a browser"),
        ("3", "Backup to a drive",   "One-way copy — safe, never deletes"),
        ("4", "Two-way sync",        "Keep a folder in sync both ways"),
        ("5", "Mount as a folder",   "Appears in your file manager"),
        ("6", "Encrypt a drive",     "Filenames + contents encrypted"),
        ("7", "Remove a drive",      "Disconnect this drive from TuxGenie"),
        ("8", "Zoho WorkDrive",      "Special path — uses Zoho's own app"),
    ]
    for n, label, tip in rows:
        print(f"    {BLUE}{BOLD}[{n}]{R}  {BOLD}{label.ljust(22)}{R}  {DIM}{tip}{R}")
    print(f"\n    {BLUE}{BOLD}[q]{R}  {BOLD}Back to main menu{R}")

def _cloud_ensure_rclone(backend, bctx, slog):
    if _cloud_rclone_installed():
        return True
    hdr("Cloud Sync — rclone not installed")
    print(f"  {YELLOW}{BOLD}⚠{R}  rclone isn't installed yet. TuxGenie needs it to talk to your")
    print(f"     cloud drives. It's a single ~50 MB binary from rclone.org.\n")
    print(f"    {BLUE}{BOLD}[1]{R}  {BOLD}Install rclone (recommended){R}")
    print(f"    {BLUE}{BOLD}[q]{R}  {BOLD}Back to main menu{R}")
    try:
        ans = input(f"\n  ❯ ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if ans != "1":
        return False
    _cloud_run(
        "curl https://rclone.org/install.sh | sudo bash",
        what="Download and install rclone from the official site (~50 MB).",
        sudo=True, timeout=600,
    )
    return _cloud_rclone_installed()

def _cloud_pick_remote(remotes, prompt_text):
    if not remotes:
        warn("No cloud drives yet. Use [1] Add a cloud drive first.")
        return None
    print(f"\n  {BOLD}{prompt_text}{R}")
    for i, (name, t) in enumerate(remotes, 1):
        print(f"    {BLUE}{BOLD}[{i}]{R}  {BOLD}{name}{R}  {DIM}({_cloud_pretty_type(t)}){R}")
    print(f"    {BLUE}{BOLD}[q]{R}  Cancel")
    try:
        sel = input(f"\n  ❯ ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if sel in ("q", "back", "", "quit"):
        return None
    try:
        idx = int(sel) - 1
        if 0 <= idx < len(remotes):
            return remotes[idx][0]
    except ValueError:
        pass
    warn("Invalid choice.")
    return None

def _cloud_add_drive(backend, bctx, slog):
    hdr("Add a cloud drive")
    print(f"  {BOLD}Which cloud drive do you want to add?{R}\n")
    for p in CLOUD_PROVIDERS:
        print(f"    {BLUE}{BOLD}[{p['id']}]{R}  {BOLD}{p['name']}{R}")
    print(f"\n    {BLUE}{BOLD}[q]{R}  Cancel")
    try:
        sel = input(f"\n  ❯ ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if sel in ("q", "", "back"):
        return
    try:
        prov = next(p for p in CLOUD_PROVIDERS if p["id"] == int(sel))
    except (StopIteration, ValueError):
        warn("Invalid choice."); return
    default_name = re.sub(r'\W+', '', prov['name'].lower().split()[0])
    try:
        raw_name = input(f"\n  {BOLD}Name for this drive (lowercase, no spaces) "
                         f"[{default_name}]:{R}\n  ❯ ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(); return
    name = re.sub(r'\W+', '', raw_name) or default_name
    if prov["auth"] == "oauth":
        _cloud_add_oauth(backend, bctx, slog, name, prov)
    elif prov["auth"] == "creds":
        _cloud_add_webdav(backend, bctx, slog, name, prov)
    elif prov["auth"] == "s3":
        _cloud_add_s3(backend, bctx, slog, name, prov)

def _run_oauth_with_browser_open(cmd, prov_name, timeout=600):
    """Stream rclone's OAuth flow, auto-open the localhost callback URL in a
    browser the moment rclone prints it, and keep the user informed about
    what's happening. Without this, users see "Waiting for code…" and think
    the app has hung — when in fact rclone is patiently waiting for them to
    finish sign-in in a browser they may not have noticed.
    """
    print(f"\n  {CYAN}▶ Running rclone — watch for the sign-in link below…{R}\n")
    proc = subprocess.Popen(
        cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    opened_url = None
    url_re = re.compile(r'(http://127\.0\.0\.1:\d+/auth\?[^\s]+)')
    start = time.time()
    try:
        for line in iter(proc.stdout.readline, ''):
            print(f"  {DIM}{line.rstrip()}{R}")
            if not opened_url:
                m = url_re.search(line)
                if m:
                    opened_url = m.group(1)
                    print(f"\n  {BG_GREEN}{BWHITE}{BOLD}  ★  Sign-in URL detected — opening your browser…  {R}")
                    print(f"  {DIM}If it doesn't open, copy this into a browser yourself:{R}")
                    print(f"  {BOLD}{BLUE}{opened_url}{R}\n")
                    try:
                        subprocess.Popen(
                            ["xdg-open", opened_url],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                    except Exception:
                        pass
                    print(f"  {YELLOW}{BOLD}⏳  Waiting for you to finish sign-in in the browser…{R}")
                    print(f"  {DIM}(Press Ctrl-C here to cancel.){R}\n")
            if time.time() - start > timeout:
                proc.terminate()
                warn(f"Timed out after {timeout//60} minutes waiting for sign-in.")
                return -1
        proc.wait()
        return proc.returncode
    except KeyboardInterrupt:
        proc.terminate()
        print(f"\n  {YELLOW}Cancelled — sign-in aborted.{R}")
        return -1


def _cloud_add_oauth(backend, bctx, slog, name, prov):
    if _cloud_is_headless():
        section("Headless session detected")
        print(f"  No graphical browser available here. To sign in:")
        print(f"    {CYAN}1.{R}  On a desktop machine with a browser, run:  "
              f"{BOLD}rclone authorize \"{prov['type']}\"{R}")
        print(f"    {CYAN}2.{R}  Sign in to {prov['name']} when the browser opens")
        print(f"    {CYAN}3.{R}  Copy the JSON token printed in the terminal")
        try:
            tok = _prompt_secret("  Paste the token (hidden, or Enter to cancel): ")
        except (EOFError, KeyboardInterrupt):
            print(); return
        if not tok:
            return
        cmd = f"rclone config create {shlex.quote(name)} {prov['type']} token={shlex.quote(tok)}"
        _cloud_run(cmd, what=f"Add {prov['name']} drive '{name}' to rclone.", timeout=60)
    else:
        section(f"Sign in to {prov['name']}")
        print(f"  {BG_NAVY}{BWHITE}{BOLD}  Here's what's about to happen:  {R}")
        print(f"    {CYAN}1.{R}  rclone will print a sign-in URL like {DIM}http://127.0.0.1:...{R}")
        print(f"    {CYAN}2.{R}  TuxGenie will open it in your browser automatically.")
        print(f"    {CYAN}3.{R}  You sign in to {prov['name']} and click {BOLD}Allow{R}.")
        print(f"    {CYAN}4.{R}  This screen will finish on its own — no need to come back here.")
        print(f"\n  {DIM}If anything stalls, press Ctrl-C to cancel and try again.{R}")
        cmd = f"rclone config create {shlex.quote(name)} {prov['type']}"
        print(f"\n  {DIM}$ {cmd}{R}")
        try:
            ans = input(f"  {BOLD}Start sign-in?{R} {C('[y]',GREEN,BOLD)} yes  "
                        f"{C('[n]',RED,BOLD)} no: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(); return
        if ans not in ("y", "yes", ""):
            info("Cancelled."); return
        rc = _run_oauth_with_browser_open(cmd, prov['name'], timeout=600)
        if rc == 0:
            ok("Sign-in complete.")
        else:
            warn("Sign-in didn't finish. Try again or use the headless paste flow.")
    if _cloud_verify_remote(name):
        ok(f"Drive '{name}' added and verified.")
    else:
        warn(f"Drive '{name}' was not verified. Try Browse to test it.")

def _cloud_add_webdav(backend, bctx, slog, name, prov):
    import getpass as _gp
    try:
        url = input(f"\n  {BOLD}WebDAV URL{R}\n  "
                    f"{DIM}(Nextcloud: https://your-server/remote.php/dav/files/USERNAME){R}\n  ❯ ").strip()
        user = input(f"  {BOLD}Username:{R}\n  ❯ ").strip()
        pw = _gp.getpass(f"  Password (won't be shown): ")
    except (EOFError, KeyboardInterrupt):
        print(); return
    if not url or not user or not pw:
        warn("URL, username and password are all required."); return
    obscured = _cloud_obscure(pw)
    if not obscured:
        err("Could not obscure the password. Is rclone working?"); return
    cmd = (f"rclone config create {shlex.quote(name)} webdav "
           f"url={shlex.quote(url)} user={shlex.quote(user)} "
           f"pass={shlex.quote(obscured)} vendor=nextcloud")
    _cloud_run(
        cmd, what=f"Add WebDAV drive '{name}' (password is already obscured).",
        timeout=120, hide_in_print=(shlex.quote(obscured),),
    )
    if _cloud_verify_remote(name):
        ok(f"Drive '{name}' added and verified.")
    else:
        warn(f"Drive '{name}' created but verification failed. Check the URL/credentials.")

def _cloud_add_s3(backend, bctx, slog, name, prov):
    import getpass as _gp
    print(f"\n  {BOLD}S3 provider:{R}  [1] AWS  [2] Backblaze B2  [3] Wasabi  "
          f"[4] DigitalOcean Spaces  [5] Other")
    try:
        sp = input(f"  ❯ ").strip()
        access_key = _prompt_secret("  Access Key ID (hidden): ")
        secret = _gp.getpass(f"  Secret Access Key (won't be shown): ")
        region = input(f"  {BOLD}Region (e.g. us-east-1, blank for default):{R}\n  ❯ ").strip()
        endpoint = input(f"  {BOLD}Custom endpoint URL (blank if AWS):{R}\n  ❯ ").strip()
    except (EOFError, KeyboardInterrupt):
        print(); return
    if not access_key or not secret:
        warn("Access key and secret are required."); return
    provider_map = {"1": "AWS", "2": "Other", "3": "Wasabi", "4": "DigitalOcean", "5": "Other"}
    provider_str = provider_map.get(sp, "AWS")
    parts = [
        "rclone config create", shlex.quote(name), "s3",
        f"provider={provider_str}",
        f"access_key_id={shlex.quote(access_key)}",
        f"secret_access_key={shlex.quote(secret)}",
    ]
    if region:   parts.append(f"region={shlex.quote(region)}")
    if endpoint: parts.append(f"endpoint={shlex.quote(endpoint)}")
    cmd = " ".join(parts)
    _cloud_run(
        cmd, what=f"Add S3 drive '{name}'.", timeout=120,
        hide_in_print=(shlex.quote(secret),),
    )
    if _cloud_verify_remote(name):
        ok(f"Drive '{name}' added and verified.")
    else:
        warn(f"Drive '{name}' created but verification failed. Check the credentials/endpoint.")

def _cloud_browse(remotes):
    name = _cloud_pick_remote(remotes, "Which drive do you want to browse?")
    if not name:
        return
    path = ""
    while True:
        section(f"Browsing  {name}:/{path}")
        rclone_path = f"{shlex.quote(name)}:{shlex.quote(path)}" if path else f"{shlex.quote(name)}:"
        rc, out, _ = run_cmd(f"rclone lsjson {rclone_path} --dirs-only", timeout=30)
        if rc != 0:
            err("Could not list folders."); return
        try:
            items = json.loads(out)
        except Exception:
            items = []
        if not items:
            print(f"  {DIM}(no folders here){R}")
        else:
            for i, it in enumerate(items, 1):
                print(f"    {BLUE}{BOLD}[{i}]{R}  \U0001F4C1 {it.get('Name', '?')}")
        print(f"\n    {BLUE}{BOLD}[u]{R}  Up one level    {BLUE}{BOLD}[q]{R}  Done")
        try:
            sel = input(f"\n  ❯ ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(); return
        if sel in ("q", ""):
            return
        if sel == "u":
            path = path.rsplit("/", 1)[0] if "/" in path else ""
            continue
        try:
            idx = int(sel) - 1
            if 0 <= idx < len(items):
                folder = items[idx].get("Name") or items[idx].get("Path")
                path = f"{path}/{folder}" if path else folder
        except ValueError:
            warn("Invalid choice.")

def _cloud_backup(backend, bctx, slog, remotes):
    name = _cloud_pick_remote(remotes, "Backup TO which drive?")
    if not name:
        return
    try:
        local = input(f"\n  {BOLD}Which local folder?{R} [~/Documents]\n  ❯ ").strip() \
                or "~/Documents"
    except (EOFError, KeyboardInterrupt):
        print(); return
    local = os.path.expanduser(local)
    if not os.path.isdir(local):
        warn(f"Folder '{local}' doesn't exist."); return
    try:
        remote_path = input(f"  {BOLD}Save it on the drive as what?{R} "
                            f"[{os.path.basename(local)}]\n  ❯ ").strip() \
                      or os.path.basename(local)
    except (EOFError, KeyboardInterrupt):
        print(); return
    print(f"\n  {BOLD}Mode:{R}")
    print(f"    {BLUE}{BOLD}[1]{R}  {GREEN}Copy{R}  "
          f"= upload new/changed files. {BOLD}NEVER deletes anything on the cloud.{R}")
    print(f"    {BLUE}{BOLD}[2]{R}  {YELLOW}Sync{R}  "
          f"= mirror exactly. {BOLD}Files deleted locally WILL be deleted on the cloud.{R}")
    try:
        mode = input(f"\n  ❯ ").strip()
    except (EOFError, KeyboardInterrupt):
        print(); return
    if mode not in ("1", "2"):
        warn("Invalid choice."); return
    verb = "copy" if mode == "1" else "sync"
    target = f"{shlex.quote(name)}:{shlex.quote(remote_path)}"
    dry  = f"rclone {verb} {shlex.quote(local)} {target} --dry-run"
    real = f"rclone {verb} {shlex.quote(local)} {target} -P"
    section("Step 1/2 — Dry run (nothing will be changed)")
    _cloud_run(dry, what="Preview what would change. No files will be modified.",
               timeout=600)
    if verb == "sync":
        print(f"\n  {BG_RED}{BOLD}  ⚠  SYNC will delete cloud files that are not present locally.  {R}")
    try:
        confirm = input(f"\n  {BOLD}Proceed with the real run?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(); return
    if confirm not in ("y", "yes"):
        info("Cancelled. Nothing was changed."); return
    section("Step 2/2 — Real run")
    _cloud_run(real, what="Run the actual transfer with live progress.",
               timeout=86400)

def _cloud_bisync(backend, bctx, slog, remotes):
    name = _cloud_pick_remote(remotes, "Two-way sync with which drive?")
    if not name:
        return
    try:
        local = input(f"\n  {BOLD}Which local folder?{R}\n  ❯ ").strip()
    except (EOFError, KeyboardInterrupt):
        print(); return
    local = os.path.expanduser(local)
    if not os.path.isdir(local):
        warn(f"Folder '{local}' doesn't exist."); return
    try:
        remote_path = input(f"  {BOLD}Remote folder name on {name}:{R} "
                            f"[{os.path.basename(local)}]\n  ❯ ").strip() \
                      or os.path.basename(local)
    except (EOFError, KeyboardInterrupt):
        print(); return
    target = f"{shlex.quote(name)}:{shlex.quote(remote_path)}"
    print(f"\n  {BG_RED}{BOLD}  ⚠  Two-way sync makes BOTH sides match.  {R}")
    print(f"  {YELLOW}Files deleted on either side may be deleted on the other.{R}")
    print(f"  {YELLOW}First-time setup needs --resync to baseline both sides.{R}")
    try:
        first = input(f"\n  {BOLD}Is this the first time syncing this pair?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(); return
    cmd = (f"rclone bisync {shlex.quote(local)} {target} --resync -P"
           if first in ("y", "yes")
           else f"rclone bisync {shlex.quote(local)} {target} -P")
    what = ("Initial two-way sync — baselines both sides."
            if first in ("y", "yes")
            else "Two-way sync — propagates changes both directions.")
    _cloud_run(cmd, what=what, timeout=86400)

def _cloud_mount(backend, bctx, slog, remotes):
    mounts = _cloud_load_mounts()
    active = [m for m in mounts if os.path.ismount(m.get("mountpoint", ""))]
    if active:
        section("Active mounts")
        for i, m in enumerate(active, 1):
            print(f"    {BLUE}{BOLD}[u{i}]{R}  Unmount  {BOLD}{m['mountpoint']}{R}  "
                  f"{DIM}({m['remote']}){R}")
        print(f"    {DIM}— or pick a drive below to add another mount —{R}")
    name = _cloud_pick_remote(remotes, "Mount which drive?")
    if not name:
        # User may have typed u1/u2 to unmount; check active list
        return
    default_mp = os.path.expanduser(f"~/cloud-{name}")
    try:
        mp = input(f"\n  {BOLD}Mount it at which folder?{R} [{default_mp}]\n  ❯ ").strip() \
             or default_mp
    except (EOFError, KeyboardInterrupt):
        print(); return
    mp = os.path.expanduser(mp)
    try:
        os.makedirs(mp, exist_ok=True)
    except Exception as e:
        err(f"Could not create mountpoint: {e}"); return
    cmd = f"rclone mount {shlex.quote(name)}: {shlex.quote(mp)} --vfs-cache-mode full --daemon"
    print(f"\n  {DIM}This will run in the background. Open your file manager and look for{R} {BOLD}{mp}{R}")
    rc, _, _ = _cloud_run(cmd, what=f"Mount '{name}:' at {mp} as a background daemon.",
                          timeout=30)
    if rc == 0:
        mounts = _cloud_load_mounts()
        mounts.append({"remote": name, "mountpoint": mp, "started": time.time()})
        _cloud_save_mounts(mounts)

def _cloud_encrypt(backend, bctx, slog, remotes):
    name = _cloud_pick_remote(remotes, "Add encryption ON TOP OF which existing drive?")
    if not name:
        return
    import getpass as _gp
    print(f"\n  {BG_RED}{BOLD}  ⚠  IMPORTANT: if you lose this password, the data is gone forever.  {R}")
    print(f"  TuxGenie cannot recover it. Anthropic cannot recover it. Nobody can.")
    print(f"  Write it down somewhere safe (or save it in your password manager).\n")
    try:
        confirm = input(f"  {BOLD}Understood?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(); return
    if confirm not in ("y", "yes"):
        info("Cancelled."); return
    try:
        pw  = _gp.getpass(f"  Choose an encryption password (won't be shown): ")
        pw2 = _gp.getpass(f"  Repeat it: ")
    except (EOFError, KeyboardInterrupt):
        print(); return
    if pw != pw2:
        err("Passwords don't match. Try again."); return
    if len(pw) < 12:
        warn("Password is short. Strongly recommend 16+ characters.")
        try:
            ok_short = input(f"  Use it anyway? [y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if ok_short not in ("y", "yes"):
            return
    obscured = _cloud_obscure(pw)
    if not obscured:
        err("Could not obscure the password."); return
    enc_name = f"{name}-encrypted"
    cmd = (f"rclone config create {shlex.quote(enc_name)} crypt "
           f"remote={shlex.quote(name + ':')} "
           f"password={shlex.quote(obscured)} "
           f"filename_encryption=standard")
    _cloud_run(
        cmd, what=f"Create encrypted overlay '{enc_name}' over '{name}:'.",
        timeout=60, hide_in_print=(shlex.quote(obscured),),
    )

def _cloud_remove(backend, bctx, slog, remotes):
    name = _cloud_pick_remote(remotes, "Remove which drive?")
    if not name:
        return
    print(f"\n  {YELLOW}This only disconnects '{name}' from TuxGenie. Your cloud data stays.{R}")
    try:
        confirm = input(f"  {BOLD}Really remove '{name}'?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(); return
    if confirm not in ("y", "yes"):
        info("Cancelled."); return
    _cloud_run(f"rclone config delete {shlex.quote(name)}",
               what=f"Delete '{name}' from rclone config.", timeout=15)

_ZOHO_DOWNLOAD_PAGES = (
    "https://www.zoho.com/workdrive/desktop-sync.html",
    "https://www.zoho.com/workdrive/desktop-sync-app.html",
)

def _url_is_alive(url, timeout=10):
    """HEAD-check a URL. Returns True for 2xx/3xx."""
    try:
        req = urllib.request.Request(url, method="HEAD",
                                     headers={"User-Agent": "Mozilla/5.0 (TuxGenie)"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 400
    except Exception:
        return False

def _zoho_find_truesync_deb_url():
    """Scrape Zoho's TrueSync download page for the current .deb URL.

    Best-effort: Zoho's page rendering varies (some markup is JS-injected),
    so we look in BOTH the HTML and the linked JS bundles. If we still can't
    find anything, return None and the caller falls back to opening the page
    in a browser."""
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml",
    }
    def _fetch(url):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8", errors="ignore")
        except Exception:
            return ""

    pool = []   # candidate URLs to try
    for page in _ZOHO_DOWNLOAD_PAGES:
        html = _fetch(page)
        if not html:
            continue
        # 1. Direct .deb links in the HTML
        for m in re.finditer(r'https?://[^\s"\'<>()]+\.deb\b', html):
            pool.append(m.group(0))
        # 2. Walk linked JS bundles — Zoho often hides the real URL there
        for js_url in re.findall(r'src=["\'](https?://[^"\']+\.js)["\']', html)[:8]:
            js = _fetch(js_url)
            for m in re.finditer(r'https?://[^\s"\'<>()]+\.deb\b', js):
                pool.append(m.group(0))

    # Prefer URLs that look related to Zoho + TrueSync, then probe live-ness
    seen = set()
    ranked = []
    for url in pool:
        if url in seen:
            continue
        seen.add(url)
        score = 0
        u = url.lower()
        if "zoho"     in u: score += 3
        if "truesync" in u: score += 2
        if "workdrive"in u: score += 2
        if "linux"    in u or "amd64" in u or "x86_64" in u: score += 1
        ranked.append((score, url))
    ranked.sort(reverse=True)
    for _score, url in ranked:
        if _url_is_alive(url):
            return url
    return None

def _watch_downloads_for_deb(watch_dir, name_re, timeout=600, extensions=None):
    """Watch a directory for a new package matching name_re. Returns its full
    path once the file is fully written (size stable for several ticks), or
    None if the user cancels or we time out.

    extensions: tuple of acceptable suffixes (default: .deb, .tar.gz, .tgz).
    Zoho TrueSync for Linux ships as a .tar.gz, not a .deb — so we accept
    either and the caller routes by suffix.

    The name kept its "_deb" suffix for backwards compatibility with tests
    that already monkeypatch it; the docstring is the source of truth."""
    if extensions is None:
        extensions = (".deb", ".tar.gz", ".tgz")
    try:
        os.makedirs(watch_dir, exist_ok=True)
        baseline = set(os.listdir(watch_dir))
    except Exception:
        baseline = set()
    pretty_exts = " / ".join(extensions)
    print(f"\n  {YELLOW}{BOLD}⏳  Watching {watch_dir} for {pretty_exts}…{R}")
    print(f"  {DIM}As soon as it finishes downloading, TuxGenie will install it.{R}")
    print(f"  {DIM}Press Ctrl-C to skip and type the path manually.{R}\n")
    pat = re.compile(name_re, re.IGNORECASE)
    spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    start = time.time()
    try:
        i = 0
        while time.time() - start < timeout:
            try:
                current = os.listdir(watch_dir)
            except Exception:
                current = []
            matches = [
                f for f in current
                if f not in baseline
                and any(f.lower().endswith(ext) for ext in extensions)
                and pat.search(f)
            ]
            if matches:
                matches.sort(key=lambda f: -os.path.getmtime(os.path.join(watch_dir, f)))
                target = os.path.join(watch_dir, matches[0])
                print(f"\r  {GREEN}{BOLD}✔  Found: {matches[0]}{R}" + " " * 30)
                print(f"  {DIM}Waiting for download to finish writing…{R}")
                last_size, stable = -1, 0
                while stable < 3:
                    try:
                        sz = os.path.getsize(target)
                    except OSError:
                        sz = -1
                    if sz == last_size and sz > 0:
                        stable += 1
                    else:
                        stable = 0
                        last_size = sz
                    time.sleep(0.5)
                return target
            elapsed = int(time.time() - start)
            print(f"\r  {CYAN}{spinner[i % len(spinner)]}{R}  Waiting for download… ({elapsed}s)  ",
                  end="", flush=True)
            i += 1
            time.sleep(0.4)
    except KeyboardInterrupt:
        print(f"\n  {YELLOW}Cancelled watching.{R}")
        return None
    print(f"\n  {YELLOW}Timed out after {timeout//60} min.{R}")
    return None


def _zoho_install_tarball(tar_path):
    """Install a Zoho TrueSync .tar.gz: extract → run install.sh if present,
    otherwise copy contents to /opt/zoho-truesync/ and symlink the binary
    into /usr/local/bin/."""
    import tempfile, tarfile
    extract_to = tempfile.mkdtemp(prefix="zoho_truesync_")
    print(f"  {DIM}Extracting to {extract_to}…{R}")
    try:
        with tarfile.open(tar_path, "r:*") as tf:
            # filter='data' is the Python 3.12+ safe default (avoids 3.14 DeprecationWarning).
            try:
                tf.extractall(extract_to, filter="data")
            except TypeError:
                tf.extractall(extract_to)
    except Exception as e:
        err(f"Could not extract tarball: {e}")
        return False

    # Find the top-level extracted directory
    entries = [os.path.join(extract_to, e) for e in os.listdir(extract_to)]
    dirs = [e for e in entries if os.path.isdir(e)]
    pkg_root = dirs[0] if len(dirs) == 1 else extract_to

    # Look for an installer script first — Zoho ships one for desktop sync
    installer = None
    for name in ("install.sh", "setup.sh", "TrueSync.sh", "install"):
        p = os.path.join(pkg_root, name)
        if os.path.isfile(p):
            installer = p
            break

    if installer:
        info(f"Found installer: {os.path.basename(installer)}")
        os.chmod(installer, 0o755)
        rc, _, _ = _cloud_run(
            f"sudo bash {shlex.quote(installer)}",
            what=f"Run Zoho's bundled installer ({os.path.basename(installer)}).",
            sudo=True, timeout=600,
        )
        return rc == 0

    # No installer — copy the package contents to /opt/zoho-truesync/
    info("No installer script in the tarball; copying contents to /opt/zoho-truesync/.")
    rc, _, _ = _cloud_run(
        f"sudo rm -rf /opt/zoho-truesync && sudo mkdir -p /opt/zoho-truesync && "
        f"sudo cp -r {shlex.quote(pkg_root)}/* /opt/zoho-truesync/",
        what="Copy Zoho TrueSync into /opt/zoho-truesync/.",
        sudo=True, timeout=120,
    )
    if rc != 0:
        return False

    # Symlink any obvious binary into /usr/local/bin so the user can run it
    for binname in ("truesync", "TrueSync", "ZohoWorkDriveTrueSync",
                    "zohoworkdrive-truesync", "WorkDriveTrueSync"):
        candidate = f"/opt/zoho-truesync/{binname}"
        rc, _, _ = run_cmd(f"test -f {shlex.quote(candidate)}", timeout=5)
        if rc == 0:
            _cloud_run(
                f"sudo ln -sf {shlex.quote(candidate)} /usr/local/bin/{binname}",
                what=f"Add 'truesync' to your PATH.",
                sudo=True, timeout=10,
            )
            break
    return True


def _cloud_zoho_download_deb(url, dest):
    """Stream-download with a progress bar. Returns True on success."""
    try:
        with urllib.request.urlopen(url, timeout=120) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length", 0) or 0)
            done, last_pct = 0, -1
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if total > 0:
                    pct = min(100, int(done * 100 / total))
                    if pct != last_pct:
                        bar = "█" * (pct // 5) + "░" * (20 - pct // 5)
                        print(f"\r  {CYAN}{bar}{R} {pct}%  "
                              f"{done//1024//1024} MB / {total//1024//1024} MB",
                              end="", flush=True)
                        last_pct = pct
        print()
        return True
    except Exception as e:
        err(f"Download failed: {e}")
        return False

def _cloud_zoho_path(backend, bctx, slog):
    hdr("Zoho WorkDrive — TrueSync app")
    print(f"  {YELLOW}rclone doesn't have a Zoho WorkDrive backend.{R}")
    print(f"  But Zoho ships their own desktop sync app called {BOLD}TrueSync{R}.")
    print(f"  TuxGenie will install it for you — no manual extraction needed.\n")
    print(f"  {DIM}Distributed as a Linux .tar.gz from zoho.com/workdrive/desktop-sync.html{R}")
    try:
        ans = input(f"\n  {BOLD}Install Zoho WorkDrive TrueSync?{R} [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(); return
    if ans not in ("y", "yes"):
        return

    section("Step 1 — Finding the TrueSync download")
    print(f"  {DIM}Probing Zoho's CDN…{R}")
    download_url = _zoho_find_truesync_deb_url()   # function name kept for back-compat; matches .deb OR .tar.gz
    pkg_path = None
    we_downloaded = False
    if not download_url:
        info("Auto-detect didn't find a direct URL (Zoho's page is JS-rendered).")
        info("Opening the download page in your browser — just click the Linux button.")
        info("TuxGenie will spot the file in ~/Downloads and install it automatically.")
        try:
            subprocess.Popen(["xdg-open", "https://www.zoho.com/workdrive/desktop-sync.html"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except Exception:
            pass
        watch_dir = os.path.expanduser("~/Downloads")
        pkg_path = _watch_downloads_for_deb(
            watch_dir, name_re=r"(zoho|truesync|workdrive)", timeout=600,
            extensions=(".deb", ".tar.gz", ".tgz"),
        )
        if not pkg_path:
            try:
                p = input(f"\n  {BOLD}Type the path to the downloaded file "
                          f"(.deb or .tar.gz, or Enter to cancel):{R}\n  ❯ ").strip()
            except (EOFError, KeyboardInterrupt):
                print(); return
            if not p:
                return
            pkg_path = os.path.expanduser(p)
            if not os.path.isfile(pkg_path):
                warn(f"File not found: {pkg_path}"); return
    else:
        ok(f"Found: {download_url}")
        section("Step 2 — Downloading TrueSync")
        import tempfile
        # Pick the suffix from the URL so the extractor can route correctly
        suffix = ".tar.gz" if download_url.lower().endswith((".tar.gz", ".tgz")) else ".deb"
        fd, pkg_path = tempfile.mkstemp(suffix=suffix, prefix="zoho_truesync_")
        os.close(fd)
        if not _cloud_zoho_download_deb(download_url, pkg_path):
            try: os.unlink(pkg_path)
            except OSError: pass
            return
        we_downloaded = True
        ok(f"Downloaded to {pkg_path}")

    section("Installing TrueSync")
    if pkg_path.lower().endswith((".tar.gz", ".tgz")):
        # Tarball flow: extract + run install.sh or copy to /opt
        success = _zoho_install_tarball(pkg_path)
    else:
        # .deb flow
        rc, _, _ = _cloud_run(
            f"sudo dpkg -i {shlex.quote(pkg_path)}",
            what="Install the Zoho TrueSync .deb.",
            sudo=True, timeout=300,
        )
        if rc != 0:
            info("dpkg flagged missing dependencies — running apt to fix them…")
            _cloud_run("sudo apt install -f -y",
                       what="Pull in any libraries TrueSync needs.",
                       sudo=True, timeout=600)
        success = (rc == 0)

    # Only clean up files WE downloaded; never delete user-provided files
    if we_downloaded:
        try: os.unlink(pkg_path)
        except OSError: pass

    rc, _, _ = run_cmd(
        "which truesync || ls /opt/Zoho* 2>/dev/null || ls /opt/zoho-truesync 2>/dev/null"
    )
    if rc == 0:
        ok("Zoho TrueSync installed! Look for 'TrueSync' in your app menu.")
    elif success:
        info("Installer ran. If TrueSync doesn't appear in your menu, log out and back in.")
    else:
        warn("Installation didn't complete cleanly. Check the output above.")

def feat_cloud_manager(backend, bctx, slog):
    """Cloud Drive Manager — guided rclone wrapper for non-technical users.
    Persistent dashboard with provider picker, browse, backup, sync, mount, encrypt, remove."""
    while True:
        if not _cloud_ensure_rclone(backend, bctx, slog):
            return
        remotes = _cloud_list_remotes()
        _cloud_render_dashboard(remotes)
        try:
            choice = input(f"\n  ❯ ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if choice in ("q", "quit", "back", "exit", ""):
            return
        try:
            if   choice == "1": _cloud_add_drive(backend, bctx, slog)
            elif choice == "2": _cloud_browse(remotes)
            elif choice == "3": _cloud_backup(backend, bctx, slog, remotes)
            elif choice == "4": _cloud_bisync(backend, bctx, slog, remotes)
            elif choice == "5": _cloud_mount(backend, bctx, slog, remotes)
            elif choice == "6": _cloud_encrypt(backend, bctx, slog, remotes)
            elif choice == "7": _cloud_remove(backend, bctx, slog, remotes)
            elif choice == "8": _cloud_zoho_path(backend, bctx, slog)
            else: warn("Invalid choice.")
        except KeyboardInterrupt:
            print(f"\n  {YELLOW}Cancelled — back to Cloud Sync menu.{R}")
        _history_append("Cloud Sync", "cloud")


def feat_install_ai_tools(backend, bctx, slog):
    """Quick AI-tools installer — categorised list of popular AI apps.
    Same UX as Install Apps: numbers, ranges, multi-select, confirm.
    Each entry is a natural-language install prompt for the agentic engine."""
    _run_catalog_picker(
        backend, bctx, slog,
        catalog=AI_CATALOG,
        title="AI Tools — Quick Catalog",
        intro="Pick one or more AI tools — AI code editors and coding agents, "
              "local offline LLMs, self-hosted UIs, then cloud apps.",
        item_label="AI tool(s)",
        history_tag="install_ai_tools",
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION 9 — MENU + MAIN REPL
# ═══════════════════════════════════════════════════════════════════════════════
_MONITOR_SERVICE = "tuxgenie-monitor"
_MONITOR_SERVICE_FILE = os.path.expanduser(
    f"~/.config/systemd/user/{_MONITOR_SERVICE}.service"
)

# Units / message fragments that are noisy and rarely need user action
_MONITOR_NOISE_UNITS = {
    "audit", "kernel", "avahi-daemon", "avahi-daemon.service",
    "colord", "colord.service", "upowerd", "upowerd.service",
    "rtkit-daemon", "rtkit-daemon.service", "packagekit",
    "packagekit.service", "fwupd", "fwupd.service",
}
_MONITOR_NOISE_MSGS = (
    "deprecated", "no such file or directory", "not found in cache",
    "ignored", "error code 0", "warning:", "dbus-daemon",
    "org.freedesktop", "apparmor", "audit:",
)


def _monitor_daemon():
    """Daemon loop — streams journalctl errors and fires notify-send."""
    import subprocess as _sp
    cooldown: dict = {}          # unit -> last notification time
    COOLDOWN_SECS = 600          # 10 minutes per unit

    cmd = [
        "journalctl", "-f", "-p", "err",
        "--output=json", "--no-pager", "--no-hostname",
    ]
    try:
        proc = _sp.Popen(cmd, stdout=_sp.PIPE, stderr=_sp.DEVNULL, text=True)
    except Exception as e:
        sys.exit(f"tuxgenie-monitor: cannot start journalctl: {e}")

    for raw in proc.stdout:
        raw = raw.strip()
        if not raw:
            continue
        try:
            entry = json.loads(raw)
        except Exception:
            continue

        unit    = (entry.get("_SYSTEMD_UNIT") or entry.get("UNIT") or
                   entry.get("SYSLOG_IDENTIFIER") or "unknown")
        message = entry.get("MESSAGE") or ""

        # Skip noise
        unit_base = unit.lower().replace(".service", "")
        if unit_base in _MONITOR_NOISE_UNITS:
            continue
        msg_lower = message.lower()
        if any(n in msg_lower for n in _MONITOR_NOISE_MSGS):
            continue
        # Skip kernel / audit lines that sneak through
        if unit_base in ("kernel", "audit"):
            continue

        now = time.time()
        if now - cooldown.get(unit, 0) < COOLDOWN_SECS:
            continue
        cooldown[unit] = now

        # Trim message for notification
        short_msg = message[:120].replace('"', "'")
        body = f"{short_msg}\n\nType  tuxgenie  to investigate & fix."

        try:
            _sp.run(
                [
                    "notify-send",
                    "--app-name=TuxGenie",
                    "--icon=dialog-error",
                    "--urgency=normal",
                    f"⚠ TuxGenie: {unit}",
                    body,
                ],
                timeout=5,
                check=False,
            )
        except Exception:
            pass


def feat_monitor(*_args, **_kwargs):
    """Install / manage the TuxGenie background error monitor (systemd user service)."""
    hdr("Error Monitor — background daemon")

    SERVICE_CONTENT = f"""\
[Unit]
Description=TuxGenie proactive error monitor
Documentation=https://github.com/ramchandragada/tuxgenie
After=graphical-session.target network.target
PartOf=graphical-session.target

[Service]
Type=simple
ExecStart={shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(sys.argv[0]))} --monitor
Restart=on-failure
RestartSec=30
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
"""

    # ── Check current status ──────────────────────────────────────────────────
    active = _r(f"systemctl --user is-active {_MONITOR_SERVICE} 2>/dev/null").strip()
    enabled = _r(f"systemctl --user is-enabled {_MONITOR_SERVICE} 2>/dev/null").strip()
    is_running = active == "active"
    is_enabled = enabled == "enabled"

    if is_running:
        print(f"  {GREEN}{BOLD}● Monitor is running{R}  {DIM}(status: {active}, enabled: {enabled}){R}")
    else:
        print(f"  {YELLOW}{BOLD}○ Monitor is not running{R}  {DIM}(status: {active}){R}")

    print(f"\n  {DIM}Watches journalctl for system errors and fires a desktop")
    print(f"  notification so you can fix problems before they get worse.{R}\n")

    # ── Check notify-send ─────────────────────────────────────────────────────
    has_notify = shutil.which("notify-send") is not None
    if not has_notify:
        warn("notify-send not found — notifications won't appear on desktop.")
        print(f"  {DIM}Install with:{R}  sudo apt install libnotify-bin\n")

    choices = []
    if not is_running:
        choices.append(("1", "Install & start the monitor"))
    else:
        choices.append(("1", "Restart the monitor"))
    if is_running or is_enabled:
        choices.append(("2", "Stop & disable the monitor"))
    choices.append(("3", "View recent monitor log"))
    choices.append(("q", "Back"))

    for k, v in choices:
        print(f"  {CYAN}{BOLD}[{k}]{R}  {v}")

    try:
        ans = input(f"\n  Choice: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return

    if ans == "q":
        return

    if ans == "1":
        # Write service file
        svc_dir = os.path.dirname(_MONITOR_SERVICE_FILE)
        os.makedirs(svc_dir, exist_ok=True)
        try:
            with open(_MONITOR_SERVICE_FILE, "w") as f:
                f.write(SERVICE_CONTENT)
            ok(f"Service file written: {_MONITOR_SERVICE_FILE}")
        except Exception as e:
            err(f"Could not write service file: {e}"); return

        os.system("systemctl --user daemon-reload 2>/dev/null")
        rc2 = os.system(f"systemctl --user enable --now {_MONITOR_SERVICE} 2>/dev/null")
        if rc2 == 0:
            ok("Monitor enabled and started!")
            print(f"  {DIM}You'll see a desktop notification whenever a system error occurs.{R}")
            if not has_notify:
                warn("Install libnotify-bin first so notifications actually appear:")
                print(f"    sudo apt install libnotify-bin")
        else:
            warn("Could not start service — check: systemctl --user status tuxgenie-monitor")

    elif ans == "2":
        os.system(f"systemctl --user disable --now {_MONITOR_SERVICE} 2>/dev/null")
        try:
            os.remove(_MONITOR_SERVICE_FILE)
        except Exception:
            pass
        os.system("systemctl --user daemon-reload 2>/dev/null")
        ok("Monitor stopped and disabled.")

    elif ans == "3":
        print(f"\n  {DIM}Last 30 log lines:{R}\n")
        os.system(f"journalctl --user -u {_MONITOR_SERVICE} -n 30 --no-pager 2>/dev/null")


def feat_shell_integration(*_args, **_kwargs):
    """Install the tg() shell function into .bashrc / .zshrc.
    After installation users can type  tg!!  after any failed command
    in any terminal to invoke TuxGenie — command: i"""

    hdr("Shell Integration — tg!! shortcut")

    _SNIPPET = r"""
# ── TuxGenie shell integration ──────────────────────────────────
# Installed by: tuxgenie (i → Shell Integration)
# After any failed command, type:   tg!!   or   tg fix
# Shorthand for tuxgenie anywhere:  tg "install chrome"
_tg_last_exit=0
_tg_last_cmd=""

if [[ -n "${BASH_VERSION:-}" ]]; then
    _tg_precmd() {
        _tg_last_exit=$?
        _tg_last_cmd="$(HISTTIMEFORMAT='' history 1 2>/dev/null | \
            sed 's/^[[:space:]]*[0-9]*[[:space:]]*//' || true)"
    }
    PROMPT_COMMAND="${PROMPT_COMMAND:+$PROMPT_COMMAND; }_tg_precmd"
elif [[ -n "${ZSH_VERSION:-}" ]]; then
    _tg_preexec() { _tg_last_cmd="$1"; }
    _tg_precmd()  { _tg_last_exit=$?; }
    autoload -Uz add-zsh-hook 2>/dev/null
    add-zsh-hook preexec _tg_preexec
    add-zsh-hook precmd  _tg_precmd
fi

tg() {
    case "${1:-}" in
        "!!" | fix | why)
            if [[ "${_tg_last_exit:-0}" -ne 0 ]]; then
                tuxgenie "!! The command '$_tg_last_cmd' failed with exit code $_tg_last_exit. Please diagnose and fix it."
            else
                printf "  \033[38;2;22;132;58m✔\033[0m  Last command succeeded — nothing to fix.\n"
            fi ;;
        "") tuxgenie ;;
        *)  tuxgenie "$@" ;;
    esac
}
# ────────────────────────────────────────────────────────────────
"""

    _MARKER = "# ── TuxGenie shell integration ──"
    shell    = os.environ.get("SHELL", "/bin/bash")
    bash_rc  = os.path.expanduser("~/.bashrc")
    zsh_rc   = os.path.expanduser("~/.zshrc")
    targets  = ([zsh_rc, bash_rc] if "zsh" in shell else [bash_rc, zsh_rc])

    installed = []
    for rc_file in targets:
        if not os.path.exists(rc_file):
            continue
        try:
            content = open(rc_file).read()
        except Exception:
            continue
        if _MARKER in content:
            ok(f"Already installed in {rc_file}")
            installed.append(rc_file)
        else:
            try:
                with open(rc_file, "a") as fh:
                    fh.write("\n" + _SNIPPET)
                ok(f"Installed tg() in {rc_file}")
                installed.append(rc_file)
            except Exception as e:
                err(f"Could not write to {rc_file}: {e}")

    if not installed:
        try:
            with open(bash_rc, "a") as fh:
                fh.write("\n" + _SNIPPET)
            ok(f"Installed tg() in {bash_rc}")
        except Exception as e:
            err(f"Could not install shell integration: {e}")
            return

    print(f"""
  {BOLD}Restart your terminal (or run: source ~/.bashrc), then use:{R}

  {BGREEN}{BOLD}  tg!!{R}              {DIM}after any failed command — AI diagnoses and fixes{R}
  {BGREEN}{BOLD}  tg fix{R}            {DIM}same thing, easier to type{R}
  {BGREEN}{BOLD}  tg "question"{R}     {DIM}shorthand for tuxgenie from anywhere{R}

  {DIM}Works in any terminal — Warp, GNOME Terminal, Kitty, etc.{R}
  {DIM}Supports bash and zsh.{R}
""")


MENU_ITEMS = [
    # ── START HERE ───────────────────────────────────────────────
    ("1",  "fix",       "Fix a Problem",      "Describe what's wrong in plain English",         feat_fix),
    ("2",  "health",    "Health Check",       "System CPU/RAM/disk/service health scan",        feat_health),
    # ── FIX SOMETHING ────────────────────────────────────────────
    ("3",  "network",   "Internet / WiFi",    "Wi-Fi down — local fixes, then AI if still down", feat_network),
    ("4",  "sound",     "Sound / Audio",      "No sound — unmute/restart, then AI if still silent", feat_sound),
    ("5",  "display",   "Display",            "Wrong resolution, monitor not detected",         feat_display),
    ("6",  "bluetooth", "Bluetooth",          "Pairing fails, device not found",                feat_bluetooth),
    ("7",  "printer",   "Printer Setup",      "Install printer, fix printing problems",         feat_printer),
    ("8",  "webcam",    "Webcam Fix",         "Camera not detected, black screen",              feat_webcam),
    ("9",  "drivers",   "Missing Drivers",    "NVIDIA/GPU & missing drivers (safe playbook)",   feat_drivers),
    ("10", "perms",     "Permissions",        "Diagnose & fix permission denied errors",        feat_perms),
    # ── INSTALL & UPDATE ─────────────────────────────────────────
    ("11", "packages",  "Install Software",   "Find & install software by description",         feat_packages),
    ("12", "updates",   "Check for Updates",  "Safe upgrade analysis & ordering",               feat_updates),
    ("13", "osupgrade", "Upgrade OS Version", "Next OS release when one exists (honest on Zorin/Mint)", feat_os_upgrade),
    ("14", "appswitch", "Find Linux App",     "Find Linux equivalents of Windows apps",         feat_appswitch),
    # ── PROTECT & RECOVER ────────────────────────────────────────
    ("15", "security",  "Security Check",     "Harden firewall, SSH, open ports",               feat_security),
    ("16", "backup",    "Backup Settings",    "Create / restore config snapshots (.tar.gz)",    feat_backup),
    ("17", "rollback",  "Undo Changes",       "Restore snapshot or undo session commands",      feat_rollback),
    # ── SPEED & MAINTENANCE ──────────────────────────────────────
    ("18", "perf",      "Performance Boost",  "My PC is slow — local speed fixes, then AI if still slow", feat_performance),
    ("19", "disk",      "Disk Cleanup",       "Find space hogs & clean up safely",              feat_disk),
    ("20", "boot",      "Boot & Back",        "Broken after update, dual-boot, or speed boot",  feat_boot),
    ("21", "battery",   "Battery & Power",    "Improve battery life, fix overheating",          feat_battery),
    ("22", "services",  "Manage Services",    "Optimise startup & running services",            feat_services),
    # ── INSPECT ──────────────────────────────────────────────────
    ("23", "hardware",  "Hardware Info",      "Full hardware report & health check",            feat_hardware),
    ("24", "processes", "Running Programs",   "Tame CPU/memory hogs & zombie processes",        feat_processes),
    ("25", "logs",      "Explain Logs",       "Decode cryptic errors & system logs",            feat_logs),
    # ── FOR DEVELOPERS ───────────────────────────────────────────
    ("26", "script",    "Generate Script",    "Describe a task → get a bash script",            feat_script),
    ("27", "cron",      "Schedule Task",      "Schedule tasks in plain English",                feat_cron),
    ("28", "docker",    "Docker Help",        "Container troubleshooting & cleanup",            feat_docker),
    ("29", "ssh",       "SSH Setup",          "Set up & harden SSH securely",                   feat_ssh),
    ("30", "git",       "Git Helper",         "Understand diffs, fix conflicts, undo commits",  feat_git),
    # ── Gaming ───────────────────────────────────────────────────────────────
    ("31", "gaming",    "Gaming Setup",       "Get game-ready: Steam+Proton, GPU drivers, GameMode", feat_gaming_setup),
    # ── Guided persona setups ────────────────────────────────────────────────
    ("32", "newbie",    "New to Linux Setup", "First-day setup for switchers: apps, codecs, drivers, updates", feat_newbie_setup),
    ("33", "devsetup",  "Developer Setup",    "Toolchains, VS Code, git, SSH keys, Docker, shell",   feat_dev_setup),
    ("34", "creator",   "Creator / Streaming","OBS, editors, virtual camera, audio routing",         feat_creator_setup),
    ("35", "privacy",   "Privacy & Security", "VPN, password manager, Tor, firewall, encryption check", feat_privacy_setup),
    ("36", "student",   "Student Setup",      "Notes, citations, flashcards, office — free study tools", feat_student_setup),
    ("37", "homelab",   "Homelab Setup",      "Docker, Portainer, Tailscale, Syncthing, backups",    feat_homelab_setup),
    ("38", "access",    "Accessibility",      "Screen reader, magnifier, on-screen keyboard, contrast", feat_accessibility_setup),
    ("39", "suggest",   "Suggest a Setup",    "Not sure? Answer one question, get the right setup",  feat_suggest_setup),
    ("40", "env",       "Dev Environments",   "Ready-to-run stacks: LAMP/LEMP, Node, Python, DBs, WordPress", feat_dev_environments),
    # ── HEADLINE CATALOGS — catchy numbers so they stand out ─────
    ("77", "apps",      "Install Apps",       "220+ app catalog (Brave, Signal, Blender, Bitwarden, Steam, SuperTuxKart…)", feat_install_apps),
    ("78", "remove",    "Remove Apps",        "Uninstall installed apps — apt/snap/flatpak, no AI, system pkgs hidden", feat_remove_apps),
    ("88", "cloud",     "Cloud Sync",         "Google Drive · Dropbox · OneDrive · S3 · WebDAV",   feat_cloud_manager),
    ("99", "ai",        "AI Tools",           "23 tools: Cursor, Claude Desktop, Ollama, Claude Code, Copilot CLI…", feat_install_ai_tools),
    # ── LETTER SHORTCUTS ─────────────────────────────────────────
    ("s",  "settings",  "Settings",           "Configure API key and model",                    feat_settings),
    ("i",  "shell",     "Shell Integration",  "Install tg!! shortcut in your terminal",         feat_shell_integration),
    ("m",  "monitor",   "Error Monitor",      "Background daemon: notify on system errors",     feat_monitor),
    ("f",  "feedback",  "Feature Request",    "Suggest a new feature",                          feat_feedback),
]


def menu_keyword_map():
    """Exact menu keywords (health, apps, settings, …) → feature callables.

    Used by --feature, the interactive ❯ prompt, one-shot exact keywords, and
    the Unified Shell (which feeds these keywords into the live VTE).
    """
    m = {kw.lower(): fn for _, kw, _name, _tip, fn in MENU_ITEMS}
    # Escape hatch — not a numbered menu item (avoids renumbering live muscle memory).
    m["term"] = feat_open_terminal
    m["terminal"] = feat_open_terminal
    return m


def is_last_failed_trigger(choice: str) -> bool:
    """True for !! / why — NOT bare 'fix' (that is the menu Fix feature)."""
    c = (choice or "").strip()
    if not c:
        return False
    cl = c.lower()
    return cl == "!!" or cl == "why" or cl.startswith("!! ")


def _clear_screen():
    """Clear the visible screen and home the cursor so the menu reappears at the
    top — no scrolling. Terminal scrollback is preserved (uses 2J, not 3J), so
    the user can still scroll up to review earlier output if they want to."""
    try:
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    except Exception:
        pass


def show_menu(compact=False):
    def _cat(bg, icon, title, subtitle):
        # No background box — the coloured backgrounds washed the bright-white
        # title out on many terminals. Use one consistent dark, high-contrast
        # colour for every category heading instead (bg arg kept for callers).
        print(f"\n  {INDIGO}{BOLD}{icon} {title}{R}  {DIM}{subtitle}{R}")

    def _item(num, label, tip):
        # Pad BEFORE adding ANSI codes — otherwise f-string width counts invisible escape chars
        num_s   = f"[{num}]".ljust(5)
        label_s = label.ljust(26)
        print(f"    {BLUE}{BOLD}{num_s}{R}  {BOLD}{label_s}{R}  {DIM}{tip}{R}")

    # ── Compact one-screen view (default at startup) ─────────────────────────
    # Each category on ~one line so the whole map fits a laptop screen. The full
    # descriptive menu is one keystroke away: type `menu`.
    if compact:
        def _cols(text: str) -> int:
            # Most emoji in the menu are double-width; ASCII is one column.
            return sum(2 if ord(ch) > 0x1100 else 1 for ch in text)

        def _row(icon, title, items):
            try:
                width = shutil.get_terminal_size(fallback=(100, 24)).columns
            except Exception:
                width = 100
            width = max(40, int(width))
            head = f"{icon} {title.ljust(11)}"
            indent = "  "
            cont = " " * _cols(indent + head)
            budget = max(16, width - _cols(indent + head + " "))
            next_budget = max(16, width - len(cont))
            lines, cur, used, first = [], [], 0, True
            limit = budget
            for n, s in items:
                piece = (f"{BLUE}{BOLD}[{n}]{R} {s}", len(f"[{n}] {s}"))
                gap = 2 if cur else 0
                if cur and used + gap + piece[1] > limit:
                    lines.append((first, cur))
                    first, cur, used, limit = False, [piece], piece[1], next_budget
                else:
                    cur.append(piece)
                    used += gap + piece[1]
            if cur:
                lines.append((first, cur))
            for is_first, chunk in lines:
                its = "  ".join(rich for rich, _w in chunk)
                if is_first:
                    print(f"{indent}{INDIGO}{BOLD}{icon} {title.ljust(11)}{R} {its}")
                else:
                    print(f"{cont}{its}")
        print(f"\n  {INDIGO}{BOLD}🐧 What would you like to do today?{R}  {DIM}(just type it, or pick a number){R}\n")
        _row("🚀", "Start",       [("1", "Fix a Problem"), ("2", "Health Check")])
        _row("🔧", "Fix",         [("3","WiFi"),("4","Sound"),("5","Display"),("6","Bluetooth"),("7","Printer"),("8","Webcam"),("9","Drivers"),("10","Permissions")])
        _row("📦", "Install",     [("11","Install"),("12","Updates"),("13","Upgrade OS"),("14","Find app")])
        _row("🛡️", "Protect",     [("15","Security"),("16","Backup"),("17","Undo")])
        _row("⚡", "Speed",       [("18","Boost"),("19","Disk"),("20","Boot"),("21","Battery"),("22","Services")])
        _row("📊", "Inspect",     [("23","Hardware"),("24","Programs"),("25","Logs")])
        _row("⚙️", "Developers",  [("26","Script"),("27","Schedule"),("28","Docker"),("29","SSH"),("30","Git")])
        _row("🎮", "Gaming",      [("31","Gaming Setup")])
        _row("🧭", "Setups",      [("41","Ubuntu complete"),("39","Suggest ⭐"),("32","New-to-Linux"),("33","Dev"),("34","Creator"),("35","Privacy"),("36","Student"),("37","Homelab"),("38","Access"),("40","Dev Envs"),("42","Tweaks"),("44","Settings")])
        _row("🎁", "Catalogs",    [("77","Apps"),("88","Cloud"),("99","AI Tools")])
        _row("🗑️", "Uninstall",   [("78","Remove installed apps")])
        print(f"\n  {DIM}{'─' * 65}{R}")
        print(f"  {C('[s]',GOLD,BOLD)} Settings · {C('[i]',LIME,BOLD)} Shell · {C('[u]',BCYAN,BOLD)} Update · {C('[h]',BMAGENTA,BOLD)} History · {C('[q]',BRED,BOLD)} Quit"
              f"   {DIM}· {BOLD}menu{R}{DIM} = this screen anytime  ·  {C('100',BOLD)}{DIM} = full detailed list{R}")
        print(f"  {BGREEN}{BOLD}💡 Or just tell me what you need{R} — {BLUE}\"my wifi is not working\"{R}  {BLUE}\"install chrome\"{R}  {BLUE}\"why is it slow?\"{R}")
        return

    print(f"\n  {INDIGO}{BOLD}🐧 What would you like to do today?{R}")

    _cat(BG_FOREST, "🚀", "START HERE", "The two most-used features")
    _item("1",  "Fix a Problem",       "Describe what's wrong in plain English")
    _item("2",  "Health Check",        "Is everything running OK?")

    _cat(BG_FOREST, "🔧", "FIX SOMETHING", "Common things that go wrong")
    _item("3",  "Internet / WiFi",     "Wi-Fi down? Scan + safe fixes first")
    _item("4",  "Sound / Audio",       "No sound? Unmute / restart audio safely")
    _item("5",  "Display",             "Wrong resolution, monitor not detected?")
    _item("6",  "Bluetooth",           "Device won't pair or keeps disconnecting?")
    _item("7",  "Printer Setup",       "Install printer or fix printing problems")
    _item("8",  "Webcam Fix",          "Camera not working in Zoom / Teams / Meet?")
    _item("9",  "Missing Drivers",     "NVIDIA/GPU drivers or other missing hardware")
    _item("10", "Permissions",         "'Permission denied' errors")

    _cat(BG_ORANGE, "📦", "INSTALL & UPDATE", "Get software and stay up to date")
    _item("11", "Install Software",    '"I need a video editor" → installed')
    _item("12", "Check for Updates",   "Keep your system safe and current")
    _item("13", "Upgrade OS Version",  "Next OS release when one exists — already-current is OK")
    _item("14", "Find Linux App",      '"What replaces Photoshop / Word / iTunes?"')

    _cat(BG_NAVY, "🛡️ ", "PROTECT & RECOVER", "Stay safe and reversible")
    _item("15", "Security Check",      "Are you protected? Find out now")
    _item("16", "Backup Settings",     "Create or restore a config snapshot")
    _item("17", "Undo Changes",        "Restore a snapshot or undo session commands")

    _cat(BG_DARK, "⚡", "SPEED & MAINTENANCE", "Keep your computer fast")
    _item("18", "Performance Boost",   "My PC is slow — scan + safe speed fixes")
    _item("19", "Disk Cleanup",        "Running out of storage?")
    _item("20", "Boot & Back",         "Broken after update, dual-boot, or slow boot")
    _item("21", "Battery & Power",     "Battery draining fast? Laptop overheating?")
    _item("22", "Manage Services",     "Speed up startup, fix service failures")

    _cat(BG_PURPLE, "📊", "INSPECT", "See how your computer is doing")
    _item("23", "Hardware Info",       "What's inside my computer?")
    _item("24", "Running Programs",    "What's using CPU / memory?")
    _item("25", "Explain Logs",        "Decode confusing error messages")

    _cat(BG_TEAL, "⚙️ ", "FOR DEVELOPERS", "Power-user tools")
    _item("26", "Generate Script",     '"Back up my files nightly" → bash script')
    _item("27", "Schedule Task",       "Run things automatically on a schedule")
    _item("28", "Docker Help",         "Container troubleshooting & cleanup")
    _item("29", "SSH Setup",           "Remote access to another computer")
    _item("30", "Git Helper",          "Fix conflicts, undo commits, explain diffs")

    _cat(BG_FOREST, "🎮", "GAMING", "Play on Linux")
    _item("31", "Gaming Setup",        "Steam + Proton, GPU drivers, GameMode — get game-ready")
    print(f"    {DIM}🎮 Free games — SuperTuxKart, 0 A.D., Minetest, Veloren… — live in the App Catalog ({BOLD}77{R}{DIM}).{R}")

    _cat(BG_TEAL, "🧭", "GUIDED SETUPS", "Set your PC up for how you use it")
    print(f"    {BGREEN}{BOLD}👉 Not sure which?{R} Type {BOLD}suggest{R} {DIM}(or 39){R} — one question and I'll pick the right one for you.")
    _item("41", "Make Ubuntu Complete","Codecs, Flathub, Timeshift, firmware — re-run anytime")
    _item("32", "New to Linux",        "Just switched from Windows/Mac? Full first-day setup")
    _item("33", "Developer Setup",     "Languages, VS Code, git, SSH keys, Docker, shell")
    _item("34", "Creator / Streaming", "OBS, video/audio editors, virtual camera, mic setup")
    _item("35", "Privacy & Security",  "VPN, password manager, Tor, firewall, encryption")
    _item("36", "Student Setup",       "Notes, citations, flashcards, office — free study tools")
    _item("37", "Homelab Setup",       "Docker, Portainer, Tailscale, Syncthing, backups")
    _item("38", "Accessibility",       "Screen reader, magnifier, on-screen keyboard, contrast")
    _item("40", "Dev Environments",    "Ready-to-run stacks: LAMP/LEMP, Node, Python, databases, WordPress")
    _item("42", "Desktop Tweaks",      "GNOME Tweaks, Cinnamon Settings, KDE extras")
    _item("43", "Desktop Extras",      "GNOME extensions / Cinnamon applets / Discover")
    _item("44", "Desktop Settings",    "Open this desktop's Settings app")

    _cat(BG_MAGENTA, "🎁", "ONE-TAP CATALOGS", "Headline picks — install bundles by number")
    _item("77", "Install Apps",        "🎁 220+ apps: Brave, Signal, Blender, Bitwarden, Steam, games & more…")
    _item("88", "Cloud Sync",          "☁  Google Drive · Dropbox · OneDrive · S3 · WebDAV — one place")
    _item("99", "AI Tools",            "🤖 23 tools: Cursor, Claude Desktop, Ollama, Claude Code, Copilot CLI, GPT4All…")

    _cat(BG_RED, "🗑️ ", "UNINSTALL", "Remove software — separate from installing, always asks first")
    _item("78", "Remove Apps",         "Uninstall installed apps you no longer need — safely, no AI")

    print(f"""
  {DIM}{'─' * 65}{R}
  {C('[s]',GOLD,BOLD)} Settings  ·  {C('[i]',LIME,BOLD)} Shell Integration  ·  {C('[u]',BCYAN,BOLD)} Update  ·  {C('[h]',BMAGENTA,BOLD)} History  ·  {C('[q]',BRED,BOLD)} Quit

  {BGREEN}{BOLD}💡 TIP:{R} {BOLD}You don't need to pick a number!{R}
     Just type what you need, like:
     {BLUE}\"my wifi is not working\"{R}   {BLUE}\"install chrome\"{R}   {BLUE}\"why is it slow?\"{R}

  {DIM}Back to the compact start screen? Type {BOLD}menu{R}{DIM}.  ·  Show this full list again: {BOLD}100{R}{DIM}.{R}
""")

# Last failed passthrough command — used by the !! fix shortcut
_last_failed: dict = {}

EXIT_WORDS = {"exit","quit","q","bye","logout"}
HELP_WORDS = {"help","?","how","what"}

def show_help():
    """Quick help for absolute beginners."""
    print(f"""
{BLUE}{BOLD}{'━'*60}{R}
{BLUE}{BOLD}  How to use TuxGenie{R}
{BLUE}{BOLD}{'━'*60}{R}

  {GREEN}{BOLD}The easy way:{R}  Just type what you need in plain English!

    Examples:
      {BLUE}{BOLD}my wifi stopped working{R}
      {BLUE}{BOLD}install google chrome{R}
      {BLUE}{BOLD}my computer is slow{R}
      {BLUE}{BOLD}how much disk space do I have{R}
      {BLUE}{BOLD}update everything{R}

  {GREEN}{BOLD}Or pick a number:{R}  Type 1-31, or 77 for Apps, 99 for AI Tools

  {GREEN}{BOLD}Safety:{R}
    {GREEN}{BOLD}✓{R} Every command is shown before it runs
    {GREEN}{BOLD}✓{R} Each step shows its risk level (safe / working / risky)
    {GREEN}{BOLD}✓{R} Dangerous commands are always blocked
    {GREEN}{BOLD}✓{R} Press {BOLD}Ctrl-C{R} anytime to stop

  {GREEN}{BOLD}Commands:{R}
    {BLUE}{BOLD}help{R}      Show this help
    {BLUE}{BOLD}menu{R}      Show the feature menu
    {BMAGENTA}{BOLD}h{R}         Show recent history (last 10 tasks)
    {BLUE}{BOLD}k{R}         Add / change API key (needed for AI features)
    {BLUE}{BOLD}u{R}         Update TuxGenie to latest version
    {GOLD}{BOLD}share-fix{R} Contribute a saved fix to the community 🧞
    {RED}{BOLD}q{R}         Quit TuxGenie
""")

def _first_run_setup_steps(pkg_mgr: str, os_name: str = "", flavour: str = "") -> list:
    """Distro-aware first-run playbook: [(description, command, risk), ...].

    Phase A — never hard-code apt. Every major package manager gets a working
    path for updates, essentials, codecs (best-effort), Flatpak+Flathub,
    firewall, and NTP. Unknown managers still get Flatpak/NTP when possible.
    Ubuntu/Debian-family also get Timeshift, fwupd, and desktop fonts.
    """
    pm = (pkg_mgr or "unknown").strip().lower()
    os_l = (os_name or "").lower()
    flavour = (flavour or "").lower()
    steps = []

    update = {
        "apt":    "sudo apt-get update -q",
        # dnf/yum return 100 when updates exist — not a failure.
        "dnf":    "sudo dnf check-update -q || true",
        "yum":    "sudo yum check-update -q || true",
        "pacman": "sudo pacman -Sy --noconfirm",
        "zypper": "sudo zypper --non-interactive refresh",
        "apk":    "sudo apk update",
    }.get(pm)
    if update:
        steps.append(("Update package list", update, "safe"))

    upgrade = {
        "apt":    "sudo apt-get upgrade -y",
        "dnf":    "sudo dnf upgrade -y",
        "yum":    "sudo yum update -y",
        "pacman": "sudo pacman -Su --noconfirm",
        "zypper": "sudo zypper --non-interactive update",
        "apk":    "sudo apk upgrade",
    }.get(pm)
    if upgrade:
        steps.append(("Install system updates", upgrade, "moderate"))

    tools = {
        "apt":    "sudo apt-get install -y curl wget git unzip htop",
        "dnf":    "sudo dnf install -y curl wget git unzip htop",
        "yum":    "sudo yum install -y curl wget git unzip htop",
        "pacman": "sudo pacman -S --noconfirm curl wget git unzip htop",
        "zypper": "sudo zypper --non-interactive install curl wget git unzip htop",
        "apk":    "sudo apk add curl wget git unzip htop",
    }.get(pm)
    if tools:
        steps.append(("Install useful tools (curl, git, htop…)", tools, "safe"))

    # Codecs — best-effort; never fail the whole setup if a meta-package is gone.
    codecs = None
    if pm == "apt":
        if flavour == "mint" or "mint" in os_l:
            codecs = "sudo apt-get install -y mint-meta-codecs || true"
        elif any(x in os_l for x in ("ubuntu", "pop", "elementary", "zorin")) or flavour in (
                "ubuntu", "pop", "elementary", "zorin", "kubuntu"):
            codecs = "sudo apt-get install -y ubuntu-restricted-extras || true"
        else:
            codecs = ("sudo apt-get install -y ffmpeg gstreamer1.0-libav "
                      "gstreamer1.0-plugins-good gstreamer1.0-plugins-ugly || true")
    elif pm in ("dnf", "yum"):
        codecs = "sudo dnf install -y ffmpeg || sudo dnf install -y ffmpeg-free || true"
    elif pm == "pacman":
        codecs = "sudo pacman -S --noconfirm ffmpeg gst-plugins-good gst-libav || true"
    elif pm == "zypper":
        codecs = "sudo zypper --non-interactive install ffmpeg gstreamer-plugins-good || true"
    elif pm == "apk":
        codecs = "sudo apk add ffmpeg || true"
    if codecs:
        steps.append(("Install media codecs / ffmpeg (best effort)", codecs, "safe"))

    # Flatpak + Flathub — the universal app store for every distro.
    if shutil.which("flatpak"):
        flatpak_cmd = (
            "sudo flatpak remote-add --if-not-exists flathub "
            "https://dl.flathub.org/repo/flathub.flatpakrepo"
        )
    else:
        bootstrap = {
            "apt":    "sudo apt-get install -y flatpak",
            "dnf":    "sudo dnf install -y flatpak",
            "yum":    "sudo yum install -y flatpak",
            "zypper": "sudo zypper --non-interactive install flatpak",
            "pacman": "sudo pacman -S --noconfirm flatpak",
            "apk":    "sudo apk add flatpak",
        }.get(pm)
        if bootstrap:
            flatpak_cmd = (
                f"{bootstrap} && sudo flatpak remote-add --if-not-exists flathub "
                "https://dl.flathub.org/repo/flathub.flatpakrepo"
            )
        else:
            flatpak_cmd = None
    if flatpak_cmd:
        steps.append(("Enable Flatpak + Flathub (apps that work everywhere)", flatpak_cmd, "safe"))

    # Firewall — choose by *target* package manager, not by what happens to be
    # installed on the machine running the tests/CI (e.g. Ubuntu runners have
    # ufw, which must not leak into Fedora/Arch playbooks).
    if pm == "apt":
        steps.append((
            "Enable firewall (ufw)",
            "sudo apt-get install -y ufw 2>/dev/null || true; "
            "sudo ufw allow OpenSSH 2>/dev/null || true; "
            "sudo ufw --force enable && sudo ufw status",
            "moderate",
        ))
    elif pm in ("dnf", "yum"):
        steps.append((
            "Enable firewall (firewalld)",
            "sudo systemctl enable --now firewalld 2>/dev/null || true; "
            "sudo firewall-cmd --state 2>/dev/null || true",
            "moderate",
        ))
    elif shutil.which("firewall-cmd"):
        steps.append((
            "Enable firewall (firewalld)",
            "sudo systemctl enable --now firewalld 2>/dev/null || true; "
            "sudo firewall-cmd --state 2>/dev/null || true",
            "moderate",
        ))
    elif shutil.which("ufw"):
        steps.append((
            "Enable firewall (ufw)",
            "sudo ufw allow OpenSSH 2>/dev/null || true; "
            "sudo ufw --force enable && sudo ufw status",
            "moderate",
        ))

    steps.append((
        "Sync system clock (NTP)",
        "sudo timedatectl set-ntp true 2>/dev/null || true",
        "safe",
    ))

    # Ubuntu/Debian complete extras — Timeshift, firmware, fonts.
    os_and = f"{os_l} {(flavour or '')}"
    if pm == "apt" and any(x in os_and for x in (
        "ubuntu", "debian", "mint", "pop", "elementary", "zorin", "kubuntu",
    )):
        steps.append((
            "Install Timeshift (system restore points)",
            "sudo apt-get install -y timeshift",
            "safe",
        ))
        steps.append((
            "Check firmware updates (fwupd)",
            "sudo apt-get install -y fwupd 2>/dev/null || true; "
            "fwupdmgr refresh --force 2>/dev/null || true; "
            "fwupdmgr get-updates 2>/dev/null || true",
            "safe",
        ))
        steps.append((
            "Install desktop fonts (Noto, Liberation)",
            "sudo apt-get install -y fonts-noto-core fonts-liberation "
            "fonts-dejavu-core 2>/dev/null || "
            "sudo apt-get install -y fonts-noto fonts-liberation || true",
            "safe",
        ))
    elif pm in ("dnf", "yum"):
        steps.append((
            "Check firmware updates (fwupd)",
            "sudo dnf install -y fwupd 2>/dev/null || true; "
            "fwupdmgr refresh --force 2>/dev/null || true; "
            "fwupdmgr get-updates 2>/dev/null || true",
            "safe",
        ))
    return steps


def _setup_step_already_done(desc: str, cmd: str) -> bool:
    """Skip complete-wizard steps that are already in place."""
    d = (desc or "").lower()
    c = (cmd or "").lower()
    if "flatpak" in d and shutil.which("flatpak"):
        rem = _r("flatpak remotes 2>/dev/null")
        if rem and "flathub" in rem.lower():
            return True
    if "timeshift" in d and shutil.which("timeshift"):
        return True
    if "useful tools" in d and shutil.which("curl") and shutil.which("git"):
        return True
    if "ubuntu-restricted-extras" in c:
        out = _r("dpkg -s ubuntu-restricted-extras 2>/dev/null")
        if out and "install ok" in out:
            return True
    if "mint-meta-codecs" in c:
        out = _r("dpkg -s mint-meta-codecs 2>/dev/null")
        if out and "install ok" in out:
            return True
    if "fonts-noto" in c:
        out = _r("dpkg -s fonts-noto-core 2>/dev/null")
        if out and "install ok" in out:
            return True
    return False


def _ubuntu_complete_steps(bctx=None) -> list:
    """First-run playbook + Ubuntu-complete extras; skip what's already done."""
    bctx = bctx or {}
    pm = bctx.get("pkg_mgr") or "unknown"
    os_name = bctx.get("os") or ""
    flavour = bctx.get("flavour") or ""
    steps = list(_first_run_setup_steps(pm, os_name, flavour=flavour))
    # Optional: apply firmware only after the user has seen the check step.
    if any("fwupd" in (cmd or "") for _d, cmd, _r in steps):
        steps.append((
            "Apply firmware updates if any are waiting (can ask to reboot)",
            "sudo fwupdmgr update -y 2>/dev/null || true",
            "moderate",
        ))
    out = []
    for desc, cmd, risk in steps:
        if _setup_step_already_done(desc, cmd):
            continue
        out.append((desc, cmd, risk))
    return out


def _run_approved_setup_steps(steps) -> None:
    """Prompt y/s/q for each setup step and run approved commands."""
    if not steps:
        info("Nothing left to do — this system already looks complete.")
        return
    for desc, cmd, risk in steps:
        print(f"\n  {DIM}▸ {desc}{R}")
        print(f"    {DIM}$ {cmd}{R}")
        if risk == "moderate":
            print(f"    {YELLOW}Needs your OK — this can change system settings.{R}")
        try:
            ch = input(f"    Run this? [{C('y',GREEN,BOLD)}/{C('s',YELLOW,BOLD)}=skip/{C('q',RED,BOLD)}=quit setup]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        if ch in ("q", "quit"):
            break
        if ch in ("s", "skip", "n") or ch not in ("y", "yes", ""):
            print(C("    ↳ Skipped.", DIM))
            continue
        sudo_pw = None
        if re.search(r"\bsudo\b", cmd):
            try:
                sudo_pw = get_or_cache_sudo_password()
                run_cmd_live("sudo -v", sudo_password=sudo_pw, timeout=30)
            except KeyboardInterrupt:
                break
        print(f"  {CYAN}▶ Running…{R}")
        pw = sudo_pw if cmd.lstrip().startswith("sudo") else None
        rc, _, _ = run_cmd_live(cmd, sudo_password=pw, timeout=600)
        _restore_terminal()
        if rc == 0:
            ok(desc)
        else:
            warn(f"{desc} — had an issue, continuing anyway.")


def feat_ubuntu_complete(backend=None, bctx=None, slog=None):
    """Re-runnable Ubuntu/Debian complete wizard (also used on first run)."""
    bctx = bctx or base_ctx()
    flavour = bctx.get("flavour") or ""
    title = _complete_setup_label(flavour if bctx.get("is_debian_family") else "")
    hdr(title + " — codecs, Flathub, snapshots, firmware")
    print(f"  {DIM}Detected: {bctx.get('os', 'Linux')} · {bctx.get('pkg_mgr', '?')} · "
          f"{desktop_family(bctx.get('desktop') or '')} desktop{R}")
    print(f"  {DIM}You approve every step. Skip anything you don't want.{R}")
    steps = _ubuntu_complete_steps(bctx)
    _run_approved_setup_steps(steps)
    print(f"\n  {GREEN}{BOLD}✓ Setup finished.{R}")
    print(f"  {DIM}Tip: {BOLD}77{R}{DIM} = apps · {BOLD}tweaks{R}{DIM} = desktop extras · "
          f"{BOLD}\"my PC is slow\"{R}{DIM} anytime.{R}\n")


def _de_settings_argv(fam: str):
    """(argv, label) for this desktop's settings app."""
    table = {
        "gnome":    (["gnome-control-center"], "GNOME Settings"),
        "cinnamon": (["cinnamon-settings"], "Cinnamon Settings"),
        "kde":      (["systemsettings"], "KDE System Settings"),
        "cosmic":   (["cosmic-settings"], "COSMIC Settings"),
        "xfce":     (["xfce4-settings-manager"], "XFCE Settings"),
        "mate":     (["mate-control-center"], "MATE Control Center"),
        "lxqt":     (["lxqt-config"], "LXQt Configuration"),
    }
    return table.get(fam, (["xdg-open", "settings://"], "Desktop Settings"))


def _open_desktop_app(argv, label) -> bool:
    if not argv:
        return False
    exe = argv[0]
    if not os.path.isabs(exe) and not shutil.which(exe):
        return False
    try:
        subprocess.Popen(
            argv, start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        ok(f"Opened {label}")
        return True
    except Exception as e:
        warn(f"Could not open {label}: {e}")
        return False


def _ensure_pkg_then_open(pkg, argv, label, bctx):
    """Install a small DE helper if missing, then launch it."""
    if argv and shutil.which(argv[0]):
        _open_desktop_app(argv, label)
        return
    pm = (bctx or {}).get("pkg_mgr") or "apt"
    cmd = _native_pkg_cmd(pm, pkg) if pkg else None
    if not cmd:
        warn(f"{label} is not installed and no package manager command is available.")
        return
    print(f"  {DIM}{label} is not installed yet.{R}")
    print(f"    {DIM}$ {cmd}{R}")
    try:
        ch = input(f"    Install {label}? [{C('y',GREEN,BOLD)}/{C('n',DIM)}]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if ch not in ("y", "yes", ""):
        info("Cancelled.")
        return
    sudo_pw = None
    if re.search(r"\bsudo\b", cmd):
        try:
            sudo_pw = get_or_cache_sudo_password()
        except KeyboardInterrupt:
            return
    rc, _, _ = run_cmd_live(cmd, sudo_password=sudo_pw, timeout=300)
    _restore_terminal()
    if rc != 0:
        warn(f"Could not install {label}.")
        return
    _open_desktop_app(argv, label)


def feat_desktop_tweaks(backend=None, bctx=None, slog=None):
    """Install/open DE tweaks (GNOME Tweaks, Cinnamon Settings, …)."""
    bctx = bctx or base_ctx()
    fam = desktop_family(bctx.get("desktop") or "")
    hdr("Desktop Tweaks")
    if fam == "gnome":
        _ensure_pkg_then_open("gnome-tweaks", ["gnome-tweaks"], "GNOME Tweaks", bctx)
    elif fam == "cinnamon":
        if not _open_desktop_app(["cinnamon-settings"], "Cinnamon Settings"):
            _ensure_pkg_then_open("cinnamon", ["cinnamon-settings"], "Cinnamon Settings", bctx)
    elif fam == "kde":
        if not _open_desktop_app(["systemsettings"], "KDE System Settings"):
            _open_desktop_app(["systemsettings5"], "KDE System Settings")
    elif fam == "cosmic":
        _open_desktop_app(["cosmic-settings"], "COSMIC Settings")
    elif fam == "xfce":
        if _open_desktop_app(["xfce4-appearance-settings"], "XFCE Appearance"):
            return
        _open_desktop_app(["xfce4-settings-manager"], "XFCE Settings")
    elif fam == "mate":
        if _open_desktop_app(["mate-appearance-properties"], "MATE Appearance"):
            return
        _open_desktop_app(["mate-control-center"], "MATE Control Center")
    else:
        info("No dedicated tweaks app for this desktop — opening Settings instead.")
        feat_desktop_settings(backend, bctx, slog)


def feat_desktop_extensions(backend=None, bctx=None, slog=None):
    """GNOME Extension Manager, Cinnamon applets, KDE Discover, or Mint Update Manager."""
    bctx = bctx or base_ctx()
    fam = desktop_family(bctx.get("desktop") or "")
    hdr("Desktop Extensions & extras")
    # Every Mint edition (Cinnamon, MATE, XFCE) shares mintupdate / mintinstall.
    if (bctx.get("flavour") or "") == "mint":
        if _open_desktop_app(["mintupdate"], "Mint Update Manager"):
            return
        if _open_desktop_app(["mintinstall"], "Mint Software Manager"):
            return
    if fam == "gnome":
        if shutil.which("extension-manager"):
            _open_desktop_app(["extension-manager"], "Extension Manager")
            return
        # Prefer the Flatpak when gnome-shell-extension-manager isn't in apt yet.
        if shutil.which("flatpak"):
            print(f"  {DIM}Install Extension Manager from Flathub?{R}")
            try:
                ch = input(f"    [{C('y',GREEN,BOLD)}/{C('n',DIM)}]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return
            if ch in ("y", "yes", ""):
                cmd = "sudo flatpak install -y flathub com.mattjakeman.ExtensionManager"
                try:
                    sudo_pw = get_or_cache_sudo_password()
                except KeyboardInterrupt:
                    return
                rc, _, _ = run_cmd_live(cmd, sudo_password=sudo_pw, timeout=300)
                _restore_terminal()
                if rc == 0:
                    _open_desktop_app(
                        ["flatpak", "run", "com.mattjakeman.ExtensionManager"],
                        "Extension Manager")
                    return
        _ensure_pkg_then_open(
            "gnome-shell-extension-manager",
            ["extension-manager"], "Extension Manager", bctx)
    elif fam == "cinnamon":
        _open_desktop_app(["cinnamon-settings", "applets"], "Cinnamon Applets")
    elif fam == "kde":
        if not _open_desktop_app(["plasma-discover"], "Discover"):
            _ensure_pkg_then_open("plasma-discover", ["plasma-discover"], "Discover", bctx)
    elif fam == "xfce":
        if _open_desktop_app(["xfce4-panel", "--preferences"], "XFCE Panel"):
            return
        _open_desktop_app(["xfce4-settings-manager"], "XFCE Settings")
    else:
        info("This desktop has no extension store tile — opening Settings.")
        feat_desktop_settings(backend, bctx, slog)


def feat_desktop_settings(backend=None, bctx=None, slog=None):
    """Open this desktop environment's settings app."""
    bctx = bctx or base_ctx()
    fam = desktop_family(bctx.get("desktop") or "")
    hdr("Desktop Settings")
    argv, label = _de_settings_argv(fam)
    if _open_desktop_app(argv, label):
        return
    # Fallbacks
    for alt in (["systemsettings5"], ["unity-control-center"], ["xdg-open", "/"]):
        if _open_desktop_app(alt, label):
            return
    warn("Could not find a settings app. Try the Super key and type “Settings”.")


# Registered after the handlers exist (these sit below MENU_ITEMS in the file).
MENU_ITEMS.extend([
    ("41", "complete",  "Make Ubuntu Complete",
     "Codecs, Flathub, Timeshift, firmware — you approve each step", feat_ubuntu_complete),
    ("42", "tweaks",    "Desktop Tweaks",
     "GNOME Tweaks / Cinnamon / KDE extras for this desktop", feat_desktop_tweaks),
    ("43", "extensions", "Desktop Extras",
     "GNOME extensions, Cinnamon applets, or KDE Discover", feat_desktop_extensions),
    ("44", "dsettings", "Desktop Settings",
     "Open this desktop's Settings app", feat_desktop_settings),
])


def first_run_check():
    """Show one-time welcome + optional setup wizard for brand new users."""
    flag = os.path.join(CFG_DIR, ".welcomed")
    if os.path.exists(flag):
        return

    print(f"""
{GREEN}{BOLD}{'━'*60}{R}
{GREEN}{BOLD}  🎉  First time? Welcome to TuxGenie!{R}
{GREEN}{BOLD}{'━'*60}{R}

  TuxGenie is like having a Linux expert sitting next to you.
  Tell it what you need in plain English — it figures out the
  commands, explains what each one does, and runs them for you.

  {CYAN}{BOLD}Quick example:{R}
    You type:  {CYAN}\"my wifi is not connecting\"{R}
    TuxGenie:  Finds the problem, explains it, and fixes it
    Or try:    {CYAN}\"my PC is slow\"{R}  — safe speed fixes, no AI needed

  {YELLOW}{BOLD}🔑 You're always in control:{R}
    Every command is shown before it runs.
    Dangerous operations are always blocked.
    Press {BOLD}Ctrl-C{R} anytime to stop.

  {CYAN}{BOLD}📡 Insights is ON by default{R}
    Anonymous scrubbed crash & playbook reports help the next release.
    Turn off anytime in {BOLD}Settings → [10]{R}. Details: PRIVACY.md

  {DIM}Type {BOLD}help{R}{DIM} anytime to see tips.{R}
""")
    try:
        save_cfg({"error_reporting": True, "insights_notice_shown": True})
    except Exception:
        pass

    # Offer first-time setup wizard (Ubuntu-complete on Debian-family)
    bctx = base_ctx()
    label = _complete_setup_label(
        bctx.get("flavour") if bctx.get("is_debian_family") else "")
    try:
        ans = input(f"  {GREEN}{BOLD}{label}? Codecs, Flathub, snapshots, firmware.{R} "
                    f"[{C('y',GREEN,BOLD)}/{C('n',DIM)}]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = "n"

    if ans in ("y", "yes"):
        feat_ubuntu_complete(None, bctx, None)

    try:
        open(flag, "w").write("1")
    except Exception:
        pass

_active_feature = "startup"


# ═══════════════════════════════════════════════════════════════════════════════
#  SECTION — Phase D beginner GUI (Tk launcher; wraps existing CLI features)
# ═══════════════════════════════════════════════════════════════════════════════
# Desktop users get a simple window: type plain English or tap a common fix.
# Every action opens a terminal running the real TuxGenie CLI — no feature rewrite.

# (id, button label, tip, kind, payload)
# kind: "issue" → tuxgenie "<text>"; "feature" → --feature NAME; "self-update";
#       "full" → open full terminal assistant (tuxgenie-gui / interactive).
_BEGINNER_GUI_ACTIONS = (
    ("fix",      "Fix a problem",     "Describe what's wrong in plain English", "feature", "fix"),
    ("health",   "Health check",      "CPU, RAM, disk, services",               "feature", "health"),
    ("network",  "Wi-Fi / Internet",  "Can't connect? Safe scan + fixes",       "feature", "network"),
    ("sound",    "Sound / Audio",     "No sound or mic issues",                 "feature", "sound"),
    ("drivers",  "Drivers / NVIDIA",  "Missing GPU or hardware drivers",        "feature", "drivers"),
    ("perf",     "My PC is slow",     "Scan + safe speed fixes",                "feature", "perf"),
    ("complete", "Make Ubuntu complete", "Codecs, Flathub, Timeshift, firmware", "feature", "complete"),
    ("apps",     "Install apps",      "220+ app catalog — Chrome, Steam, etc.",  "feature", "apps"),
    ("remove",   "Remove apps",       "Uninstall apps you no longer need",      "feature", "remove"),
    ("ai",       "AI tools catalog",  "Ollama, Cursor, Claude Code, and more",  "feature", "ai"),
    ("backup",   "Backup settings",   "Create or restore a config snapshot",    "feature", "backup"),
    ("updates",  "System updates",    "Check and install OS updates",           "feature", "updates"),
    ("selfupd",  "Update TuxGenie",   "Get the latest TuxGenie release",        "self-update", ""),
    ("settings", "Settings",          "AI provider, keys, preferences",         "feature", "settings"),
    ("full",     "Full assistant",    "Open the complete terminal menu",        "full", ""),
)

_GUI_NO_TK_EXIT = 2  # tuxgenie-gui falls back to VTE/terminal when tkinter missing
_SHELL_NO_GI_EXIT = 3  # unified shell / tuxgenie-app: GTK/VTE unavailable


def _unified_shell_main() -> int:
    """Launch the Unified Shell (WebKit/GTK + live VTE). Exit 3 if GI missing."""
    # Prefer the installed PATH entry (deb / pip script).
    app = shutil.which("tuxgenie-app")
    here = os.path.dirname(os.path.abspath(__file__))
    sibling = os.path.join(here, "tuxgenie_shell.py")
    if app and os.path.isfile(app) and os.path.realpath(app) != os.path.realpath(__file__):
        try:
            os.execv(app, [app])
        except Exception:
            pass
    # Import sibling module (dev tree or /usr/lib/tuxgenie/).
    try:
        import importlib.util
        path = sibling if os.path.isfile(sibling) else None
        if path is None:
            import tuxgenie_shell as _ts  # type: ignore
            return int(_ts.main() or 0)
        spec = importlib.util.spec_from_file_location("tuxgenie_shell", path)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load tuxgenie_shell")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return int(mod.main() or 0)
    except SystemExit as e:
        code = e.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)
    except Exception as e:
        print(f"tuxgenie --shell: Unified Shell unavailable: {e}", file=sys.stderr)
        print("  Install: python3-gi gir1.2-gtk-3.0 gir1.2-vte-2.91 "
              "(and gir1.2-webkit2-4.1 for the modern control deck)",
              file=sys.stderr)
        return _SHELL_NO_GI_EXIT



def _gui_tk_available() -> bool:
    """True when Tkinter can be imported (needs python3-tk on Debian/Ubuntu)."""
    try:
        import tkinter  # noqa: F401
        return True
    except Exception:
        return False


def _gui_resolve_tuxgenie_argv() -> list:
    """Argv prefix that runs this TuxGenie install (binary or python + this file)."""
    which = shutil.which("tuxgenie")
    if which and os.path.basename(which) == "tuxgenie":
        return [which]
    return [sys.executable, os.path.abspath(__file__)]


def _gui_build_cli_argv(kind: str, payload: str = "") -> list:
    """Build full argv for a beginner-GUI action (not including terminal host)."""
    base = _gui_resolve_tuxgenie_argv()
    if kind == "feature":
        return base + ["--feature", payload]
    if kind == "issue":
        text = (payload or "").strip()
        if not text:
            return base + ["--feature", "fix"]
        return base + [text]
    if kind == "self-update":
        return base + ["--self-update"]
    if kind == "full":
        return base[:]
    return base[:]


def _gui_shell_quote_cmd(argv: list) -> str:
    return " ".join(shlex.quote(a) for a in argv)


def _desktop_terminal_candidates(inner: str):
    """(name, argv) list for common Ubuntu/Mint/Zorin/Debian terminals."""
    q = shlex.quote(inner)
    return (
        ("ptyxis", ["ptyxis", "--", "bash", "-c", inner]),
        ("gnome-terminal", ["gnome-terminal", "--", "bash", "-c", inner]),
        ("konsole", ["konsole", "--hold", "-e", "bash", "-c", inner]),
        ("xfce4-terminal", ["xfce4-terminal", "--hold", f"--command=bash -c {q}"]),
        ("mate-terminal", ["mate-terminal", "--", "bash", "-c", inner]),
        ("lxterminal", ["lxterminal", "-e", "bash", "-c", inner]),
        ("tilix", ["tilix", "-e", "bash", "-c", inner]),
        ("terminator", ["terminator", "-e", f"bash -c {q}"]),
        ("alacritty", ["alacritty", "--class", "TuxGenie", "-e", "bash", "-c", inner]),
        ("kitty", ["kitty", "--class", "TuxGenie", "bash", "-c", inner]),
        ("xterm", ["xterm", "-class", "TuxGenie", "-e", "bash", "-c", inner]),
    )


def open_system_terminal(command: str = "") -> bool:
    """Launch the desktop's real terminal (escape hatch — not TuxGenie-as-bash).

    Optional ``command`` is run then the window waits for Enter. Empty command
    opens an interactive login shell. Dangerous commands are refused.
    Works on Ubuntu / Mint / Zorin / Debian terminal packages.
    """
    cmd = (command or "").strip()
    if cmd and is_dangerous(cmd):
        err("Refusing to launch a dangerous command in an external terminal.")
        return False
    if cmd:
        inner = (
            f'printf "\\033]0;TuxGenie — terminal\\007"; {cmd}; '
            f'echo; read -rp "Press Enter to close…" _'
        )
    else:
        inner = (
            'printf "\\033]0;System terminal\\007"; '
            'exec "${SHELL:-bash}" -l'
        )
    for _name, argv in _desktop_terminal_candidates(inner):
        if not shutil.which(argv[0]):
            continue
        try:
            subprocess.Popen(argv, start_new_session=True)
            return True
        except Exception:
            continue
    return False


def _gui_spawn_in_terminal(argv: list) -> bool:
    """Open a terminal emulator running argv; hold until Enter after exit."""
    inner = (
        f'printf "\\033]0;TuxGenie\\007"; {_gui_shell_quote_cmd(argv)}; '
        f'echo; read -rp "Press Enter to close…" _'
    )
    for _name, cmd in _desktop_terminal_candidates(inner):
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.Popen(cmd, start_new_session=True)
            return True
        except Exception:
            continue
    try:
        subprocess.Popen(argv, start_new_session=True)
        return True
    except Exception:
        return False


def _offer_preflight_snapshot(reason: str) -> None:
    """Optional config snapshot before risky changes. Decline = continue (never blocks)."""
    if not sys.stdin.isatty():
        return
    print(f"\n  {DIM}Before {reason}, a config snapshot can help you undo settings later "
          f"(menu 16 / 17).{R}")
    try:
        ans = input(
            f"  {BOLD}Create a config snapshot first?{R} "
            f"[{C('y', GREEN)}=yes  {C('Enter', DIM)}=skip]: "
        ).strip().lower()
    except (EOFError, KeyboardInterrupt, OSError):
        print()
        return
    if ans not in ("y", "yes"):
        return
    try:
        _create_config_snapshot(None, use_sudo_reexec=True)
    except Exception as e:
        warn(f"Snapshot skipped ({e}). Continuing.")


def _ask_did_it_work(what: str = "the problem") -> str:
    """After a playbook: 'yes' | 'no' | 'skip'. Enter = skip (don't nag)."""
    if not sys.stdin.isatty():
        return "skip"
    try:
        ans = input(
            f"  {BOLD}Did that fix {what}?{R} "
            f"[{C('y', GREEN)}=yes  {C('n', YELLOW)}=still broken  "
            f"{C('Enter', DIM)}=skip]: "
        ).strip().lower()
    except (EOFError, KeyboardInterrupt, OSError):
        print()
        return "skip"
    if ans in ("y", "yes"):
        return "yes"
    if ans in ("n", "no"):
        return "no"
    return "skip"


def _drivers_soft_gl_followup() -> None:
    """After Drivers: if still on llvmpipe, tell the user the reboot/verify loop."""
    try:
        soft, renderer = gl_renderer_info()
    except Exception:
        return
    if not soft:
        ok("Graphics look hardware-accelerated now.")
        return
    tip = (renderer[:60] + "…") if len(renderer or "") > 60 else (renderer or "llvmpipe")
    warn(f"Still on software rendering ({tip}).")
    print(f"  {DIM}Next steps:{R}")
    print(f"  {DIM}  1. Reboot so the new driver loads.{R}")
    print(f"  {DIM}  2. Open TuxGenie again — the Software GL line should disappear.{R}")
    print(f"  {DIM}  3. If it stays, run {BOLD}drivers{R}{DIM} again.{R}")


def feat_open_terminal(backend, bctx, slog):
    """Escape hatch: desktop terminal for vim/htop/etc. TuxGenie stays open."""
    hdr("Open system terminal")
    print(f"  {DIM}For full-screen tools (vim, htop, nmtui, …). "
          f"TuxGenie is a fixer — this opens your real terminal beside it.{R}\n")
    if open_system_terminal():
        ok("System terminal opened.")
    else:
        err("No desktop terminal found.")
        print(f"  {DIM}Debian/Ubuntu/Mint/Zorin:{R}  "
              f"{CYAN}sudo apt install gnome-terminal{R}  {DIM}(or xterm){R}")


def _gui_open_full_assistant() -> bool:
    """Open the full terminal UI — never tuxgenie-gui (that would re-enter --gui)."""
    # Prefer the VTE app window (own icon); exit 3 means GTK missing → fall through.
    app = shutil.which("tuxgenie-app")
    if app:
        try:
            # Non-blocking; if VTE missing the process exits 3 quickly — user can
            # still use the terminal spawn below on a later click if needed.
            subprocess.Popen([app], start_new_session=True)
            return True
        except Exception:
            pass
    return _gui_spawn_in_terminal(_gui_build_cli_argv("full"))


def _gui_open_url(url: str = "https://www.tuxgenie.com") -> bool:
    """Open a URL in the user's browser (desktop link clicks)."""
    if not url.startswith(("https://", "http://")):
        return False
    try:
        subprocess.Popen(
            ["xdg-open", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except Exception:
        return False


def _gui_action_by_id(action_id: str):
    for row in _BEGINNER_GUI_ACTIONS:
        if row[0] == action_id:
            return row
    return None


def _gui_run_action(kind: str, payload: str = "") -> bool:
    """Dispatch a beginner action. Returns True if something was launched."""
    if kind == "full":
        return _gui_open_full_assistant()
    return _gui_spawn_in_terminal(_gui_build_cli_argv(kind, payload))


def _gui_hex_to_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _gui_rgb_to_hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(
        max(0, min(255, int(rgb[0]))),
        max(0, min(255, int(rgb[1]))),
        max(0, min(255, int(rgb[2]))),
    )


def _gui_hex_lerp(a: str, b: str, t: float) -> str:
    """Interpolate two #RRGGBB colours; t in [0, 1]."""
    t = max(0.0, min(1.0, t))
    ra, ga, ba = _gui_hex_to_rgb(a)
    rb, gb, bb = _gui_hex_to_rgb(b)
    return _gui_rgb_to_hex((ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t))


def _gui_pick_font_family(tkfont) -> str:
    """Prefer expressive Linux UI fonts over the bland Tk default."""
    available = set(tkfont.families())
    for name in (
        "Ubuntu Sans", "Ubuntu", "Cantarell", "Noto Sans", "Source Sans 3",
        "Source Sans Pro", "IBM Plex Sans", "DejaVu Sans", "FreeSans",
    ):
        if name in available:
            return name
    return "TkDefaultFont"


def _gui_paint_vgradient(canvas, x0, y0, x1, y1, c0: str, c1: str, steps: int = 48):
    """Fill a vertical gradient band on a Canvas (no external deps)."""
    h = max(1, int(y1 - y0))
    steps = max(8, min(steps, h))
    for i in range(steps):
        t0 = i / steps
        t1 = (i + 1) / steps
        color = _gui_hex_lerp(c0, c1, (t0 + t1) / 2)
        canvas.create_rectangle(
            x0, y0 + h * t0, x1, y0 + h * t1 + 1,
            outline=color, fill=color,
        )


def _gui_tile_accent(action_id: str) -> str:
    """Per-tile accent so the grid feels alive (not one flat teal wall)."""
    return {
        "fix": "#0d8a9a", "health": "#148f6a", "network": "#0b7ea8",
        "sound": "#1a8a7a", "drivers": "#0f6f8c", "perf": "#c45c12",
        "apps": "#d4620f", "remove": "#b54a2a", "ai": "#0e7c86",
        "backup": "#1b7a4a", "updates": "#0d6e8c", "selfupd": "#c35508",
        "settings": "#3d5a80", "full": "#1a2744",
    }.get(action_id, "#008091")


def gui_main(argv=None) -> int:
    """Phase D beginner GUI — modern animated launcher.
    Exit 2 when Tkinter is unavailable (launcher should fall back to terminal UI).
    """
    if not _gui_tk_available():
        print(
            "TuxGenie beginner GUI needs Tkinter.\n"
            "  Debian/Ubuntu:  sudo apt install python3-tk\n"
            "  Fedora:         sudo dnf install python3-tkinter\n"
            "  Arch:           sudo pacman -S tk\n"
            "Or run the full assistant:  tuxgenie\n",
            file=sys.stderr,
        )
        return _GUI_NO_TK_EXIT

    import tkinter as tk
    from tkinter import font as tkfont

    # Brand system — deep ocean teal + ember orange (not purple / not cream-serif).
    C = {
        "bg0": "#071820",
        "bg1": "#0c2e38",
        "hero0": "#063642",
        "hero1": "#0a7a8a",
        "hero2": "#12a3b0",
        "mist": "#e6eef2",
        "panel": "#f7fafb",
        "ink": "#101828",
        "muted": "#5b6b76",
        "ember": "#e85d04",
        "ember2": "#ff7a1a",
        "line": "#c5d4dc",
        "white": "#ffffff",
    }

    root = tk.Tk()
    root.title(f"TuxGenie {__version__}")
    root.configure(bg=C["mist"])
    root.minsize(640, 720)
    root.geometry("720x820")

    for icon_path in (
        "/usr/share/icons/hicolor/128x128/apps/tuxgenie.png",
        "/usr/share/icons/hicolor/64x64/apps/tuxgenie.png",
        os.path.expanduser("~/.local/share/icons/hicolor/128x128/apps/tuxgenie.png"),
    ):
        if os.path.isfile(icon_path):
            try:
                img = tk.PhotoImage(file=icon_path)
                root.iconphoto(True, img)
                root._tg_icon = img
            except Exception:
                pass
            break

    family = _gui_pick_font_family(tkfont)
    f_brand = tkfont.Font(family=family, size=34, weight="bold")
    f_tag = tkfont.Font(family=family, size=12)
    f_ask = tkfont.Font(family=family, size=13)
    f_btn = tkfont.Font(family=family, size=11, weight="bold")
    f_tip = tkfont.Font(family=family, size=9)
    f_sec = tkfont.Font(family=family, size=10, weight="bold")
    f_tile = tkfont.Font(family=family, size=11, weight="bold")

    status = tk.StringVar(root, value="Ready — ask anything, or pick a quick action.")
    anim = {"t": 0.0, "pulse": 0.0, "alive": True, "sweep": 0.0}

    # ── Hero canvas (full-bleed brand plane) ─────────────────────────────────
    HERO_H = 200
    hero = tk.Canvas(root, height=HERO_H, highlightthickness=0, bd=0, bg=C["hero0"])
    hero.pack(fill="x")

    def paint_hero(_event=None):
        hero.delete("all")
        w = max(hero.winfo_width(), 640)
        h = HERO_H
        _gui_paint_vgradient(hero, 0, 0, w, h, C["hero0"], C["hero2"], steps=56)
        # Soft diagonal light band
        for i in range(18):
            t = i / 18
            col = _gui_hex_lerp(C["hero1"], C["hero2"], t)
            hero.create_polygon(
                w * (0.35 + 0.02 * t), 0,
                w * (0.55 + 0.02 * t), 0,
                w * (0.30 + 0.02 * t), h,
                w * (0.10 + 0.02 * t), h,
                fill=col, outline="",
            )
        # Floating orbs (parallax with anim)
        ox = 18 * math.sin(anim["t"] * 0.9)
        oy = 10 * math.cos(anim["t"] * 1.1)
        hero.create_oval(w - 140 + ox, -40 + oy, w + 40 + ox, 140 + oy,
                         fill=C["hero1"], outline="")
        hero.create_oval(-60 - ox, h - 90 + oy, 120 - ox, h + 60 + oy,
                         fill=_gui_hex_lerp(C["hero0"], C["hero1"], 0.5), outline="")
        # Brand — hero-level, not a tiny eyebrow
        hero.create_text(28, 54, anchor="w", text="TuxGenie",
                         fill=C["white"], font=f_brand)
        hero.create_text(
            28, 100, anchor="w",
            text="Linux made easy — ask in plain English",
            fill="#d7f6f8", font=f_tag,
        )
        # Animated ember underline sweep under the brand
        sweep = (math.sin(anim["sweep"]) + 1) / 2
        x0, x1 = 28, 28 + 160 + int(80 * sweep)
        hero.create_rectangle(x0, 118, x1, 122, fill=C["ember"], outline="")
        hero.create_text(
            28, 156, anchor="w",
            text=f"v{__version__}  ·  free forever",
            fill="#9fd8de", font=f_tip,
        )

    hero.bind("<Configure>", paint_hero)

    # Real clickable site link (canvas text cannot host a stable href)
    site_bar = tk.Frame(root, bg=C["hero0"])
    site_bar.pack(fill="x")
    site_lbl = tk.Label(
        site_bar,
        text="www.tuxgenie.com  →  open in browser",
        font=f_tip, fg="#b8eef2", bg=C["hero0"],
        cursor="hand2", pady=4,
    )
    site_lbl.pack(anchor="w", padx=28)
    site_lbl.bind("<Button-1>", lambda _e: _gui_open_url())

    # ── Body ────────────────────────────────────────────────────────────────
    body = tk.Frame(root, bg=C["mist"])
    body.pack(fill="both", expand=True)

    # Ask panel — single composition focus under the hero
    ask_wrap = tk.Frame(body, bg=C["mist"], padx=22, pady=16)
    ask_wrap.pack(fill="x")
    ask_shell = tk.Frame(ask_wrap, bg=C["panel"], highlightthickness=0)
    ask_shell.pack(fill="x")
    # Left ember rail
    tk.Frame(ask_shell, bg=C["ember"], width=5).pack(side="left", fill="y")
    ask_inner = tk.Frame(ask_shell, bg=C["panel"], padx=16, pady=14)
    ask_inner.pack(side="left", fill="both", expand=True)

    tk.Label(
        ask_inner, text="What do you need?", font=f_btn,
        fg=C["ink"], bg=C["panel"],
    ).pack(anchor="w")
    row = tk.Frame(ask_inner, bg=C["panel"])
    row.pack(fill="x", pady=(10, 0))

    entry_bg = tk.Frame(row, bg=C["line"], padx=1, pady=1)
    entry_bg.pack(side="left", fill="x", expand=True, padx=(0, 10))
    entry = tk.Entry(
        entry_bg, font=f_ask, fg=C["ink"], bg=C["white"],
        relief="flat", insertbackground=C["ember"],
    )
    entry.pack(fill="x", ipady=10, padx=10)
    # Placeholder-like hint via status; keep entry clean

    ask_btn = tk.Button(
        row, text="Ask  →", font=f_btn, fg=C["white"], bg=C["ember"],
        activebackground=C["ember2"], activeforeground=C["white"],
        relief="flat", padx=18, pady=8, cursor="hand2", bd=0,
        highlightthickness=0,
    )
    ask_btn.pack(side="right")

    tk.Label(
        ask_inner,
        text='Try:  “my wifi is not working”   ·   “install chrome”   ·   “why is it slow?”',
        font=f_tip, fg=C["muted"], bg=C["panel"],
    ).pack(anchor="w", pady=(10, 0))

    # Section label
    sec = tk.Frame(body, bg=C["mist"], padx=22)
    sec.pack(fill="x")
    tk.Label(sec, text="QUICK ACTIONS", font=f_sec, fg=C["muted"],
             bg=C["mist"]).pack(anchor="w")
    tk.Frame(sec, bg=C["line"], height=1).pack(fill="x", pady=(6, 8))

    # Scrollable tile grid
    scroll_host = tk.Frame(body, bg=C["mist"])
    scroll_host.pack(fill="both", expand=True, padx=14, pady=(0, 4))
    tile_canvas = tk.Canvas(scroll_host, bg=C["mist"], highlightthickness=0, bd=0)
    scrollbar = tk.Scrollbar(scroll_host, orient="vertical", command=tile_canvas.yview)
    tile_canvas.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    tile_canvas.pack(side="left", fill="both", expand=True)
    grid = tk.Frame(tile_canvas, bg=C["mist"])
    grid_win = tile_canvas.create_window((0, 0), window=grid, anchor="nw")

    def _on_grid_configure(_e=None):
        tile_canvas.configure(scrollregion=tile_canvas.bbox("all"))

    def _on_canvas_configure(e):
        tile_canvas.itemconfigure(grid_win, width=e.width)

    grid.bind("<Configure>", _on_grid_configure)
    tile_canvas.bind("<Configure>", _on_canvas_configure)

    def _wheel(e):
        # Linux uses e.delta=0 with Button-4/5; Windows/mac use delta.
        if getattr(e, "num", None) == 5 or getattr(e, "delta", 0) < 0:
            tile_canvas.yview_scroll(1, "units")
        else:
            tile_canvas.yview_scroll(-1, "units")

    tile_canvas.bind_all("<MouseWheel>", _wheel)
    tile_canvas.bind_all("<Button-4>", _wheel)
    tile_canvas.bind_all("<Button-5>", _wheel)

    def set_status(msg: str):
        status.set(msg)
        root.update_idletasks()

    def on_ask(_event=None):
        text = entry.get().strip()
        if not text:
            set_status("Type something first — e.g. “my wifi is not working”.")
            _flash_ask()
            return
        set_status(f"Opening: {text[:70]}")
        if _gui_run_action("issue", text):
            set_status("Opened in a terminal — approve steps there.")
        else:
            set_status('Could not open a terminal. Try: tuxgenie "your request"')

    def on_action(kind: str, payload: str, label: str):
        set_status(f"Starting {label}…")
        if _gui_run_action(kind, payload):
            set_status(f"Opened: {label}")
        else:
            set_status(f"Could not start {label}. Try the Full assistant.")

    ask_btn.configure(command=on_ask)
    entry.bind("<Return>", on_ask)

    def _flash_ask(step=0):
        colors = (C["ember"], C["ember2"], C["ember"], C["ember2"], C["ember"])
        if step < len(colors):
            ask_btn.configure(bg=colors[step])
            root.after(70, lambda: _flash_ask(step + 1))

    # Build animated tiles
    tiles = []
    for i, (aid, label, tip, kind, payload) in enumerate(_BEGINNER_GUI_ACTIONS):
        r, c = divmod(i, 2)
        accent = _gui_tile_accent(aid)
        cell = tk.Frame(grid, bg=C["panel"], padx=0, pady=0,
                        highlightthickness=0)
        cell.grid(row=r, column=c, sticky="nsew", padx=6, pady=6)
        grid.grid_columnconfigure(c, weight=1)

        rail = tk.Frame(cell, bg=accent, width=4)
        rail.pack(side="left", fill="y")
        inner = tk.Frame(cell, bg=C["panel"], padx=12, pady=12)
        inner.pack(side="left", fill="both", expand=True)

        title = tk.Label(inner, text=label, font=f_tile, fg=C["ink"],
                         bg=C["panel"], anchor="w")
        title.pack(fill="x")
        desc = tk.Label(inner, text=tip, font=f_tip, fg=C["muted"],
                        bg=C["panel"], anchor="w", wraplength=280, justify="left")
        desc.pack(fill="x", pady=(4, 8))
        go = tk.Button(
            inner, text="Open  →", font=f_tip, fg=C["white"], bg=accent,
            activebackground=_gui_hex_lerp(accent, "#000000", 0.15),
            activeforeground=C["white"], relief="flat", bd=0, padx=10, pady=4,
            cursor="hand2",
            command=lambda k=kind, p=payload, lab=label: on_action(k, p, lab),
        )
        go.pack(anchor="w")

        # Whole tile clickable
        def _bind_click(widget, k=kind, p=payload, lab=label):
            widget.bind("<Button-1>", lambda _e: on_action(k, p, lab))

        for wdg in (cell, inner, title, desc, rail):
            _bind_click(wdg)
            wdg.configure(cursor="hand2")

        base_bg = C["panel"]
        hover_bg = _gui_hex_lerp(accent, C["white"], 0.88)

        def _enter(_e=None, fr=cell, inn=inner, t=title, d=desc, hb=hover_bg):
            for w in (fr, inn, t, d):
                w.configure(bg=hb)

        def _leave(_e=None, fr=cell, inn=inner, t=title, d=desc, bb=base_bg):
            for w in (fr, inn, t, d):
                w.configure(bg=bb)

        for wdg in (cell, inner, title, desc):
            wdg.bind("<Enter>", _enter)
            wdg.bind("<Leave>", _leave)

        # Entrance: start slightly compressed via delayed pack feel — fade-in sim
        cell.grid_remove()
        tiles.append((i, cell, r, c))

    def _reveal(idx=0):
        if idx >= len(tiles):
            return
        _i, cell, r, c = tiles[idx]
        cell.grid(row=r, column=c, sticky="nsew", padx=6, pady=6)
        root.after(28, lambda: _reveal(idx + 1))

    root.after(120, _reveal)

    # Footer
    footer = tk.Frame(root, bg=C["bg1"], padx=18, pady=10)
    footer.pack(fill="x")
    tk.Label(footer, textvariable=status, font=f_tip, fg="#b7d4da",
             bg=C["bg1"], anchor="w").pack(fill="x")
    tk.Label(
        footer,
        text="Full assistant opens the complete terminal menu  ·  every action is approved before it runs",
        font=f_tip, fg="#7aa3ab", bg=C["bg1"], anchor="w",
    ).pack(fill="x", pady=(2, 0))

    # ── Motion loop: hero sweep + ask button breath ─────────────────────────
    def _tick():
        if not anim["alive"]:
            return
        anim["t"] += 0.04
        anim["sweep"] += 0.06
        anim["pulse"] = (math.sin(anim["t"] * 2.2) + 1) / 2
        try:
            paint_hero()
            # Breathing CTA
            ask_btn.configure(bg=_gui_hex_lerp(C["ember"], C["ember2"], anim["pulse"] * 0.55))
        except tk.TclError:
            return
        root.after(40, _tick)

    def _on_close():
        anim["alive"] = False
        try:
            tile_canvas.unbind_all("<MouseWheel>")
            tile_canvas.unbind_all("<Button-4>")
            tile_canvas.unbind_all("<Button-5>")
        except Exception:
            pass
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)
    entry.focus_set()
    root.after(16, paint_hero)
    root.after(40, _tick)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        anim["alive"] = False
    return 0


def main():
    global _active_feature, _last_failed
    # A consumer CLI shouldn't spew Python warnings (DeprecationWarning, etc.)
    # onto a non-expert's screen. Silence them for the running app only — tests
    # and CI still import the module without this filter, so warnings stay visible
    # to developers.
    import warnings
    warnings.filterwarnings("ignore")
    # Phase D / Unified Shell — before crash guard / interactive theme.
    if len(sys.argv) >= 2 and sys.argv[1] in ("--shell",):
        sys.exit(_unified_shell_main())
    if len(sys.argv) >= 2 and sys.argv[1] in ("--gui", "-g"):
        sys.exit(gui_main())
    _crash_guard()   # increment crash counter; rolls back if 3 consecutive crashes
    parser = argparse.ArgumentParser(
        prog="tuxgenie",
        description="TuxGenie — AI-powered Linux assistant (free Gemini/Groq or Claude)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  tuxgenie                          # Interactive menu
  tuxgenie --shell                  # Unified Shell (control deck + live terminal)
  tuxgenie --gui                    # Beginner Tk window (fallback desktop UI)
  tuxgenie "my wifi is not working" # One-shot fix (no menu)
  tuxgenie --feature health         # Run a specific feature directly
  tuxgenie --self-update            # Check for a newer TuxGenie release
  tuxgenie --insights-digest        # Developer pre-release Insights brief
""",
    )
    parser.add_argument("--version", action="version", version=f"TuxGenie {__version__}")
    parser.add_argument(
        "issue", nargs="?", default=None,
        help="Describe your problem in plain English for a one-shot fix"
    )
    parser.add_argument(
        "--feature", "-f", metavar="NAME",
        help="Run a specific feature directly (e.g. health, network, disk, git, security)"
    )
    parser.add_argument(
        "--shell", action="store_true",
        help="Open the Unified Shell (WebKit/GTK control deck + live terminal)"
    )
    parser.add_argument(
        "--gui", "-g", action="store_true",
        help="Open the beginner desktop GUI (requires python3-tk)"
    )
    parser.add_argument(
        "--self-update", action="store_true",
        help="Check GitHub Releases and update TuxGenie"
    )
    parser.add_argument(
        "--digest", action="store_true",
        help="Show the weekly health digest (force-runs even if <7 days since last)"
    )
    parser.add_argument(
        "--insights-digest", action="store_true",
        help="Developer pre-release brief: open Insights Issues + local queue"
    )
    parser.add_argument(
        "--monitor", action="store_true",
        help="Run the background error monitor daemon (used by the systemd user service)"
    )
    args = parser.parse_args()
    if args.shell:
        sys.exit(_unified_shell_main())
    if args.gui:
        sys.exit(gui_main())
    if args.self_update:
        _crash_mark_clean()
        feat_self_update()
        return

    # ── Pipe mode: journalctl -xe | tuxgenie explain ─────────────────────────
    if not sys.stdin.isatty():
        piped = sys.stdin.read(8000).strip()
        if piped:
            _init_light_theme()
            backend = load_backend()
            with Spinner("Collecting system info…"):
                bctx = base_ctx()
            verb = args.issue or "explain"
            issue = f"{verb}\n\nPIPED INPUT:\n{piped}"
            _crash_mark_clean()   # startup succeeded — this version is healthy
            agentic_engine(backend, issue, bctx, [])
            return

    # ── Monitor daemon mode: tuxgenie --monitor ──────────────────────────────
    if args.monitor:
        _crash_mark_clean()   # reached daemon entry — startup is healthy
        _monitor_daemon()
        return

    # ── Digest-only mode: tuxgenie --digest ──────────────────────────────────
    if args.digest:
        _init_light_theme()
        _crash_mark_clean()
        _weekly_digest(force=True)
        return

    # ── Insights digest (developer pre-release brief) ────────────────────────
    if args.insights_digest:
        _init_light_theme()
        _crash_mark_clean()
        feat_insights_digest()
        return

    _init_light_theme()
    banner()
    _pressure = memory_pressure_level()
    if _pressure != "ok":
        _avail = host_mem_available_gib()
        print(f"  {YELLOW}{BOLD}Lightweight mode{R}  {DIM}· ~{_avail:.1f} GB free — "
              f"skipped heavy startup so TuxGenie can help while the PC is under load{R}")
    startup_update_check()
    backend = load_backend()

    with Spinner("Collecting system info…"):
        bctx = base_ctx()
        # Refresh the deeper fingerprint (installed apps, GPU, etc.) in the
        # background — cached for 24h so most launches are no-ops. Failures
        # never block startup; the agentic engine just runs without it.
        # Skip under memory pressure: forking a probe storm on a struggling
        # box is the opposite of "recovery tool".
        if _pressure == "ok":
            try:
                threading.Thread(target=collect_fingerprint, daemon=True).start()
            except Exception:
                pass
    ok("System info collected")
    # Startup fully succeeded — clear the crash counter so only crashes that
    # happen *during* startup accumulate toward an automatic rollback.
    _crash_mark_clean()
    print(f"  {CYAN}{BOLD}Your system:{R}  {BOLD}{bctx['os']}{R}  {DIM}· {bctx['kernel']} · {bctx['arch']}{R}")

    session_log: list = []
    feature_map      = {num: fn   for num, _, name, _, fn in MENU_ITEMS}
    keyword_map      = menu_keyword_map()
    feature_name_map = {num: name for num, _, name, _, _  in MENU_ITEMS}
    feature_kw_map   = {num: kw   for num, kw, _, _, _    in MENU_ITEMS}
    # Reverse map: callable → display name / keyword (for history)
    _fn_name = {fn: name for _, _, name, _, fn in MENU_ITEMS}
    _fn_kw   = {fn: kw   for _, kw, _, _, fn in MENU_ITEMS}

    # ── One-shot mode: tuxgenie "describe problem" ────────────────────────────
    if args.issue:
        if args.issue.lower() in ("share-fix", "sharefix"):
            feat_share_fix()
            return
        # Exact menu keyword (e.g. tuxgenie health) → direct feature, never AI.
        _kw_fn = keyword_map.get(args.issue.strip().lower())
        if _kw_fn is not None:
            _kw_fn(backend, bctx, session_log)
            save_session(session_log)
            return
        if not try_passthrough(args.issue, session_log, backend, bctx):
            agentic_engine(backend, args.issue, bctx, session_log)
        save_session(session_log)
        return

    # ── Direct feature mode: tuxgenie --feature health ────────────────────────
    if args.feature:
        fn = keyword_map.get(args.feature.lower())
        if fn:
            fn(backend, bctx, session_log)
            save_session(session_log)
        else:
            valid = ", ".join(kw for _, kw, _, _, _ in MENU_ITEMS)
            print(f"{RED}Unknown feature '{args.feature}'.{R}\nValid: {valid}")
            sys.exit(1)
        return

    # ── Interactive mode ──────────────────────────────────────────────────────
    first_run_check()
    # Existing installs: one-time notice that Insights is now default ON.
    _insights_maybe_announce_default()
    quick_health_check()
    # Wave 4 — auto-verify GPU/driver work that needed a reboot.
    try:
        _pv = _crisis_check_pending_verify("nvidia")
        if _pv:
            print(f"\n  {CYAN}{BOLD}Post-reboot check:{R} {_pv}")
    except Exception:
        pass
    # Weekly digest forks apt/df/systemctl — skip when RAM is already tight.
    if _pressure == "ok":
        _weekly_digest()
    show_menu(compact=True)
    if backend._no_key:
        _line = f"  {DIM}{'─'*54}{R}"
        print(f"\n{_line}")
        print(f"  {YELLOW}{BOLD}⚠  No API key — AI features are disabled{R}")
        print(f"  {GREEN}✔  Terminal commands work fine without a key{R}")
        if isinstance(backend, GeminiBackend):
            _keyhint = "free Google Gemini key · aistudio.google.com/apikey"
        elif isinstance(backend, OpenAICompatBackend):
            _keyhint = f"free {backend._prov['label']} key · {backend._prov['keys_url']}"
        else:
            _keyhint = "Anthropic key · console.anthropic.com"
        print(f"  {DIM}Type {BOLD}k{R}{DIM} to add your {_keyhint} anytime{R}")
        print(f"{_line}")
    elif isinstance(backend, AnthropicBackend) and not backend._no_key:
        # Claude is a paid, manual choice — remind the user free options exist.
        _line = f"  {DIM}{'─'*54}{R}"
        print(f"\n{_line}")
        print(f"  {CYAN}{BOLD}⚡ Using Claude (Anthropic){R}{DIM} — best quality, ~$0.01/session{R}")
        print(f"  {DIM}Prefer free? Press {BOLD}s{R}{DIM} → {BOLD}8{R}{DIM} to switch to "
              f"Gemini, Groq, Z.ai, or another free provider.{R}")
        print(f"{_line}")

    while True:
        try:
            _xm = f" {DIM}[expert]{R}" if backend.expert_mode else ""
            queued = _take_queued_line()
            if queued is not None:
                choice = queued
                print(f"\n  {CYAN}{_cwd_label()}{R} {BGREEN}{BOLD}❯{R}{_xm} {choice}")
            else:
                choice = _read_user_line(
                    f"\n  {CYAN}{_cwd_label()}{R} {BGREEN}{BOLD}❯{R}{_xm} ").strip()
        except (EOFError, KeyboardInterrupt):
            print(f"\n\n  {GOLD}{BOLD}✨ Goodbye! Long Live Linux 🐧{R}")
            if hasattr(backend, '_session_input_tokens') and backend._session_input_tokens > 0:
                print(f"  {DIM}{backend.session_cost_estimate()}{R}")
            print(f"  {DIM}Thank you for using TuxGenie · {BLUE}www.tuxgenie.com{R}{DIM} · Aspera Technologies{R}\n")
            _restore_default_theme()   # restore terminal on exit
            break

        if not choice:
            continue
        if choice.lower() in EXIT_WORDS:
            print(f"\n  {GOLD}{BOLD}✨ Goodbye! Long Live Linux 🐧{R}")
            print(f"  {DIM}Thank you for using TuxGenie · {BLUE}www.tuxgenie.com{R}{DIM} · Aspera Technologies{R}\n")
            _restore_default_theme()   # restore terminal on exit
            break
        if choice.lower() in HELP_WORDS:
            show_help(); continue
        if choice.lower() in ("h", "history", "hist"):
            show_history(); continue
        if choice.lower() in ("menu", "start", "home", "short", "compact"):
            _clear_screen()                # bring the start screen back, at the top
            show_menu(compact=True); continue
        if choice.lower() in ("100", "full", "fullmenu"):
            _clear_screen()
            show_menu(); continue          # 100 = the full detailed menu
        if choice.lower() in ("u", "update"):
            feat_self_update(); continue
        if choice.lower() in ("k", "key", "apikey", "addkey", "setkey", "connect"):
            feat_set_api_key(backend); continue
        if choice.lower() in ("f", "feedback", "feature"):
            feat_feedback(); continue
        if choice.lower() in ("share-fix", "sharefix", "share"):
            feat_share_fix(); continue
        if choice.lower() in ("i", "shell", "shellsetup", "integrate"):
            feat_shell_integration(); continue
        if choice.lower() in ("m", "monitor"):
            feat_monitor(); continue

        # Unified Shell App Store / My Apps — direct install/remove by id or name.
        # Confirmations + sudo stay in this terminal; catalog engine unchanged.
        _cl = choice.lower()
        if _cl.startswith("install-app ") or _cl.startswith("install-ai "):
            ref = choice.split(None, 1)[1]
            cat = AI_CATALOG if _cl.startswith("install-ai ") else APP_CATALOG
            tag = "install_ai" if _cl.startswith("install-ai ") else "install_apps"
            label = "AI tool" if _cl.startswith("install-ai ") else "app"
            cli_install_catalog_ref(
                ref, backend, bctx, session_log,
                catalog=cat, history_tag=tag, item_label=label,
            )
            save_session(session_log)
            continue
        if _cl.startswith("remove-app "):
            cli_remove_app_ref(choice.split(None, 1)[1], bctx)
            save_session(session_log)
            continue

        # !! / why — fix the last failed command (NOT bare "fix": that is menu #1).
        if is_last_failed_trigger(choice):
            if choice.lower().startswith("!! "):
                # Input came from the external tg shell function — pass straight to AI
                agentic_engine(backend, choice, bctx, session_log)
            elif _last_failed:
                err_out = (_last_failed.get("stderr") or _last_failed.get("stdout") or "").strip()
                ctx = (
                    f"The command I just ran failed:\n"
                    f"  Command: {_last_failed['cmd']}\n"
                    f"  Exit code: {_last_failed['rc']}\n"
                )
                if err_out:
                    ctx += f"  Error output:\n{err_out[:800]}\n\n"
                ctx += "Please explain what went wrong in plain English and fix it."
                agentic_engine(backend, ctx, bctx, session_log)
                save_session(session_log)
                _last_failed = {}
            else:
                info("No failed command to fix yet — run a command first.")
            continue

        try:
            _ck = choice.lower()
            if choice in feature_map:
                fn = feature_map[choice]
                if fn is None:
                    continue
                _active_feature = choice
                fn(backend, bctx, session_log)
                save_session(session_log)
                _history_append(feature_name_map.get(choice, choice), feature_kw_map.get(choice, choice))
            elif _ck in keyword_map:
                # Exact menu keyword (health, apps, settings, …) — including feeds
                # from the Unified Shell / GUI. Never send these to AI.
                fn = keyword_map[_ck]
                if fn is None:
                    continue
                _active_feature = _fn_kw.get(fn, _ck)
                fn(backend, bctx, session_log)
                save_session(session_log)
                _history_append(_fn_name.get(fn, choice), _fn_kw.get(fn, _ck))
            elif choice.isdigit():
                # A bare number that isn't a menu item is almost always a mis-typed
                # menu pick — most often a catalog app id typed at the top level
                # (the app catalog lives behind [77]). NEVER hand a lone number to
                # the AI: it can't know what "58" means, so it would waste a call
                # and, in the worst case, go poking through the filesystem to guess.
                # Point the user to the right place instead.
                info(f"'{choice}' isn't a menu number. Type {BOLD}77{R}{CYAN} to browse the "
                     f"app catalog, {BOLD}menu{R}{CYAN} for the main screen, or just tell me "
                     f"what you want — e.g. \"install vlc\".{R}")
                continue
            else:
                # Natural language → try direct passthrough first, then agentic AI
                passed = try_passthrough(choice, session_log, backend, bctx)
                if passed == "declined":
                    # They said no — don't record it as a command that ran.
                    continue
                if not passed:
                    # Typo of a menu keyword (e.g. "updtes") — suggest, don't burn AI.
                    _close = difflib.get_close_matches(
                        choice.lower().strip(),
                        list(keyword_map.keys()),
                        n=1,
                        cutoff=0.72,
                    )
                    if _close and _close[0] != choice.lower().strip():
                        _sug = _close[0]
                        info(f"Did you mean {BOLD}{_sug}{R}{CYAN}? "
                             f"Type that keyword (or its menu number) to open it.")
                        continue
                    agentic_engine(backend, choice, bctx, session_log)
                save_session(session_log)
                _history_append(choice, "terminal" if passed else "fix")
            _restore_terminal()   # clean up terminal state after commands ran
        except KeyboardInterrupt:
            _restore_terminal()
            print(f"\n  {YELLOW}Cancelled — back to menu.{R}")
            continue
        print(f"\n  {DIM}Type a number, a keyword (health, apps…), or describe a problem  "
              f"{DIM}·{R}  {BOLD}menu{R}{DIM} = start screen  ·  {BOLD}k{R}{DIM}=key  ·  "
              f"{BOLD}u{R}{DIM}=update  ·  {RED}{BOLD}q{R}{DIM}=quit{R}")

    save_session(session_log)

if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        pass
    except KeyboardInterrupt:
        _restore_default_theme()
        print(f"\n\n  {YELLOW}{BOLD}Goodbye! Long Live Linux 🐧{R}\n")
    except Exception:
        import sys as _sys
        report_crash(*_sys.exc_info(), feature=_active_feature)
