"""Runs Claude Sonnet 5.5 through the GitHub Copilot CLI for the conversational layer (the model is fixed).

The CLI is started per request in a locked-down way: no tools, no custom instructions, no MCP servers and plugins, an empty
working folder and its own configuration folder, so nothing from the engineer's Copilot setup is loaded or changed. It uses the
engineer's existing Copilot sign-in (no keys). Set PROMETHEUS_GUIDE_AI=off to disable it.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

DEFAULT_MODEL = "claude-sonnet-5.5"
DEFAULT_EFFORT = "low"
TIMEOUT = 120
MAX_PROMPT = 28000  # the Windows command line is limited to about 32,000 characters
_WORK = Path(tempfile.gettempdir()) / "prometheus-guide-copilot"

_lock = threading.Lock()
_last_error = ""
_off = False


def model() -> str:
    """The guide always uses Claude Sonnet 5.5."""
    return DEFAULT_MODEL


def switch(on: bool) -> None:
    """Turns the AI on or off for the next requests (off means the built-in rule-based conversation)."""
    global _off, _last_error
    _off = not on
    if on:
        _last_error = ""


def available() -> bool:
    """True when the AI can be used at all (the Copilot CLI is installed and PROMETHEUS_GUIDE_AI does not switch it off)."""
    return os.environ.get("PROMETHEUS_GUIDE_AI", "").strip().lower() not in ("off", "0", "false", "no") and _executable() is not None


def _executable() -> str | None:
    return shutil.which("copilot")


def enabled() -> bool:
    return available() and not _off


def status() -> dict:
    return {"enabled": enabled(), "available": available(), "off": _off, "model": model(), "lastError": _last_error}


def _environment(home: Path) -> dict:
    env = dict(os.environ)
    env.update({"COPILOT_HOME": str(home), "COPILOT_PLUGIN_DIR_ONLY": "true", "COPILOT_DISABLE_LOGIN_SHELL_ENV": "1",
                "COPILOT_DISABLE_DESKTOP_NOTIFICATIONS": "1", "COPILOT_AUTO_UPDATE": "false"})
    return env


def work_dir() -> Path:
    path = _WORK / "work"
    path.mkdir(parents=True, exist_ok=True)
    return path


def complete(prompt: str, attachments: tuple | list = ()) -> str | None:
    """The model's answer to the prompt (with optional image files attached), or None when the model cannot be reached
    (the caller then falls back to the built-in guide)."""
    global _last_error
    executable = _executable()
    if executable is None or len(prompt) > MAX_PROMPT:
        _last_error = "the Copilot CLI was not found" if executable is None else "the prompt is too long"
        return None
    home, work = _WORK / "home", work_dir()
    home.mkdir(parents=True, exist_ok=True)
    command = [executable, "-p", prompt, "--model", model(), "-s", "--no-custom-instructions", "--disable-builtin-mcps", "--no-ask-user",
               "--no-auto-update", "--no-color", "--disable-client-telemetry", "--available-tools",
               "--reasoning-effort", os.environ.get("PROMETHEUS_GUIDE_EFFORT", "").strip() or DEFAULT_EFFORT, "-C", str(work)]
    for attachment in attachments:
        command += ["--attachment", str(attachment)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with _lock:
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
                                    env=_environment(home), creationflags=flags, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError) as error:
        _last_error = f"the model did not answer ({type(error).__name__})"
        return None
    answer = (result.stdout or "").strip()
    if result.returncode != 0 or not answer:
        _last_error = "the Copilot CLI failed; run `copilot login` and check that your account can use Claude Sonnet 5.5"
        return None
    _last_error = ""
    return answer
