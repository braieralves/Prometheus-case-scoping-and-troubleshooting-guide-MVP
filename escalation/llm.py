"""Runs the selected model (Claude Sonnet 5.5 by default) through the GitHub Copilot CLI for the conversational layer.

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

# The models offered in the UI menu. Which of them can be used depends on the engineer's Copilot account; PROMETHEUS_GUIDE_MODELS
# (comma-separated ids) replaces this list.
MODELS = (("claude-sonnet-5.5", "Claude Sonnet 5.5"), ("claude-sonnet-5", "Claude Sonnet 5"), ("claude-haiku-5.5", "Claude Haiku 5.5"),
          ("gpt-5.6-sol", "GPT-5.6 Sol"), ("gpt-5.6-luna", "GPT-5.6 Luna"), ("gpt-6-sol", "GPT-6 Sol"), ("gpt-6.1-sol", "GPT-6.1 Sol"), ("gemini-4-neon", "Gemini 4 Neon"))

_lock = threading.Lock()
_last_error = ""
_selected = ""
_off = False


def _label(model_id: str) -> str:
    return next((label for key, label in MODELS if key == model_id), model_id)


def model() -> str:
    return _selected or os.environ.get("PROMETHEUS_GUIDE_MODEL", "").strip() or DEFAULT_MODEL


def choices() -> list[dict]:
    """The models the menu offers (always including the one in use)."""
    custom = [item.strip() for item in os.environ.get("PROMETHEUS_GUIDE_MODELS", "").split(",") if item.strip()]
    ids = custom or [key for key, _label_ in MODELS]
    if model() not in ids:
        ids.insert(0, model())
    return [{"id": key, "label": _label(key)} for key in ids]


def select(choice: str) -> bool:
    """Switches the model (or turns the AI off with 'off') for the next requests; False when the choice is not in the menu."""
    global _selected, _off, _last_error
    if choice == "off":
        _off = True
        return True
    if choice not in {item["id"] for item in choices()}:
        return False
    _selected, _off, _last_error = choice, False, ""
    return True


def available() -> bool:
    """True when the AI can be used at all (the Copilot CLI is installed and PROMETHEUS_GUIDE_AI does not switch it off)."""
    return unavailable_reason() == ""


def unavailable_reason() -> str:
    if os.environ.get("PROMETHEUS_GUIDE_AI", "").strip().lower() in ("off", "0", "false", "no"):
        return "AI is switched off (--no-ai or PROMETHEUS_GUIDE_AI=off)"
    return "" if _executable() is not None else "the GitHub Copilot CLI was not found"


def _executable() -> str | None:
    return shutil.which("copilot")


def enabled() -> bool:
    return available() and not _off


def status() -> dict:
    return {"enabled": enabled(), "available": available(), "reason": unavailable_reason(), "off": _off, "model": model(), "models": choices(), "lastError": _last_error}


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
        _last_error = f"the Copilot CLI failed; run `copilot login` and check that your account can use {_label(model())}, or pick another model"
        return None
    _last_error = ""
    return answer
