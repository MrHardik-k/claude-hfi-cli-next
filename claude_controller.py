"""
ClaudeController — Opens Claude Code in a visible console window,
sends commands via pyautogui clipboard paste, monitors result files.

Based on the working pattern from autoeval/claude_pty.py.
"""

import os
import shutil
import subprocess
import time

import ctypes
import ctypes.wintypes
import pyautogui

# Windows API
user32 = ctypes.windll.user32

# Disable pyautogui failsafe
pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0.05

# Terminal window class names
TERMINAL_CLASSES = {
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "PseudoConsoleWindow",
    "mintty",
    "VirtualConsoleClass",
}

# How long to wait for Claude REPL to initialize (seconds)
CLAUDE_INIT_WAIT = 15

# ── Claude CLI Resolution ────────────────────────────────────────────────────

_CLAUDE_PACKAGE = "@anthropic-ai/claude-code"
_CLAUDE_SCRIPT = "cli.js"


def find_claude_cli() -> str:
    """Find the Claude CLI js file (bypasses the .cmd wrapper)."""
    exe_path = shutil.which("claude")
    if exe_path:
        npm_dir = os.path.dirname(exe_path)
        # Standard npm global layout
        candidate = os.path.join(
            npm_dir, "node_modules", _CLAUDE_PACKAGE, _CLAUDE_SCRIPT
        )
        if os.path.exists(candidate):
            return candidate
        # Alternative layout
        candidate2 = os.path.normpath(
            os.path.join(npm_dir, "..", "node_modules", _CLAUDE_PACKAGE, _CLAUDE_SCRIPT)
        )
        if os.path.exists(candidate2):
            return candidate2

    # Fallback: npm root -g
    try:
        result = subprocess.run(
            "npm root -g", capture_output=True, text=True, timeout=10, shell=True
        )
        if result.returncode == 0:
            cli = os.path.join(
                result.stdout.strip(), _CLAUDE_PACKAGE, _CLAUDE_SCRIPT
            )
            if os.path.exists(cli):
                return cli
    except Exception:
        pass

    raise FileNotFoundError(
        "Claude CLI not found. Install with: npm install -g @anthropic-ai/claude-code"
    )


# ── Window Helpers ───────────────────────────────────────────────────────────

def _get_all_visible_windows():
    """Get all visible top-level windows as (hwnd, title, class_name)."""
    windows = []

    def callback(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            class_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, class_buf, 256)
            title_len = user32.GetWindowTextLengthW(hwnd)
            title_buf = ctypes.create_unicode_buffer(max(title_len + 1, 1))
            user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
            if title_buf.value:
                windows.append((hwnd, title_buf.value, class_buf.value))
        return True

    WNDENUMPROC = ctypes.WINFUNCTYPE(
        ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p
    )
    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return windows


def _bring_window_to_front(hwnd):
    """Bring a window to the foreground."""
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    time.sleep(0.2)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.3)
    if user32.GetForegroundWindow() != hwnd:
        pyautogui.press("alt")
        time.sleep(0.1)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.3)


def _send_text_via_clipboard(hwnd, text: str):
    """Bring window to front and paste text via clipboard + Ctrl-V + Enter."""
    _bring_window_to_front(hwnd)
    time.sleep(0.5)

    try:
        subprocess.run(
            ["clip"], input=text.encode("utf-8"), check=True, timeout=5
        )
    except Exception:
        pyautogui.typewrite(text, interval=0.02)
        pyautogui.press("enter")
        return

    time.sleep(0.3)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.3)
    pyautogui.press("enter")
    time.sleep(0.3)


# ── Controller ───────────────────────────────────────────────────────────────

class ClaudeController:
    """Launches Claude in a visible console and sends commands via pyautogui."""

    def __init__(self, cwd: str):
        self.cwd = cwd
        self.process = None
        self.hwnd = None

    # ── lifecycle ────────────────────────────────────────────────────────

    def start(self) -> bool:
        """Launch Claude Code in a new visible console window.
        Returns True if the window was found."""
        cli_js = find_claude_cli()
        print(f"     [Claude] Using CLI: {cli_js}")

        git_bash = shutil.which("bash")
        env = os.environ.copy()
        if git_bash:
            env["CLAUDE_CODE_GIT_BASH_PATH"] = git_bash

        # Snapshot existing windows
        existing = {h for h, _, _ in _get_all_visible_windows()}

        # Launch claude via node directly (bypasses .cmd wrapper issues)
        self.process = subprocess.Popen(
            ["node", cli_js, "--dangerously-skip-permissions"],
            cwd=self.cwd,
            env=env,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        print(f"     [Claude] Launched (PID: {self.process.pid})")

        # Find the NEW terminal window
        print("     [Claude] Waiting for terminal window...")
        for i in range(60):
            time.sleep(1)
            current = _get_all_visible_windows()
            new_wins = [(h, t, c) for h, t, c in current if h not in existing]

            if new_wins:
                terminals = [(h, t, c) for h, t, c in new_wins if c in TERMINAL_CLASSES]
                chosen = terminals[0] if terminals else new_wins[0]
                self.hwnd = chosen[0]
                print(
                    f"     [Claude] Window found after {i+1}s: "
                    f"'{chosen[1][:50]}' (class={chosen[2]})"
                )
                break

            if i % 10 == 9:
                print(f"     [Claude] Still waiting... ({i+1}s)")

        if not self.hwnd:
            print("     [Claude] WARNING: no window found")
            return False

        # Wait for REPL to initialize
        print(f"     [Claude] Waiting {CLAUDE_INIT_WAIT}s for REPL init...")
        time.sleep(CLAUDE_INIT_WAIT)
        print(f"     [Claude] Ready (PID: {self.process.pid})")
        return True

    def send(self, text: str):
        """Send a command to the Claude console window."""
        if not self.hwnd:
            print("     [Claude] ERROR: no window handle")
            return
        print(f"     [Claude →] {text[:80]}...")
        _send_text_via_clipboard(self.hwnd, text)

    def wait_for_exit(self, timeout: int = 900) -> int:
        """Wait for the Claude process to exit. Returns exit code."""
        if self.process:
            try:
                self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                print(f"     [Claude] Timeout ({timeout}s), killing...")
                self.process.kill()
            return self.process.returncode or 0
        return -1

    def wait_for_result_file(
        self, result_path: str, timeout: int = 600, poll: int = 10
    ) -> str | None:
        """Poll for a result file. Returns its content or None on timeout."""
        print(f"     [Claude] Watching for {result_path} ...")
        start = time.time()
        while time.time() - start < timeout:
            if self.process and self.process.poll() is not None:
                # Process exited — check file one last time
                if os.path.exists(result_path):
                    return open(result_path, encoding="utf-8").read().strip()
                return None

            if os.path.exists(result_path):
                content = open(result_path, encoding="utf-8").read().strip()
                if content:
                    elapsed = time.time() - start
                    print(f"     [Claude] Result found ({elapsed:.0f}s)")
                    return content

            time.sleep(poll)

        print(f"     [Claude] Timeout waiting for result ({timeout}s)")
        return None

    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self):
        """Stop Claude."""
        if self.process:
            try:
                self.process.terminate()
                self.process.wait(timeout=10)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
        print("     [Claude] Stopped")
