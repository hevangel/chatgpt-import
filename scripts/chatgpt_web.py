# -*- coding: utf-8 -*-
"""ChatGPT pages through playwright-cli: session state and the contents of one chat —
reading a chat (report text and generated images), the message's Copy button, image
downloads, and page diagnostics.

Listing projects and their chats is NOT here: that runs on the any-agent-orchestrator CLI
(scripts/aao.py), which owns the signed-in browser. This module shares that browser — the
session name, profile and ticket lock come from the config — and works in a named tab of
its own, so the two never collide. Each method sends one page function from scripts/js/
and returns what it returned, as a Python value; the page functions document their result.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

from pw import PlaywrightCLI, PlaywrightError

ORIGIN = "https://chatgpt.com"
JS_DIR = Path(__file__).resolve().parent / "js"

# browser defaults when the config gives none: aao's own ChatGPT browser. The lock dir is
# aao's per-login ticket queue (its lock root is ~/.aao/browser-locks, the chatgpt login's
# queue lives one level down).
DEFAULT_BROWSER = {
    "session": "aao-web-chatgpt",
    "profile": "~/.aao/browser-profiles/chatgpt",
    "channel": "chrome",
    "headed": True,
    "lock_dir": "~/.aao/browser-locks/chatgpt",
    "tab": "chatgpt-import",
}


class ChatGPTError(RuntimeError):
    """A page function reported a failure."""


class ChatGPTSessionError(ChatGPTError):
    """The browser is not signed in to ChatGPT, or is stuck at a security check."""

    HINTS = {
        "logged-out": "sign in first: run `chatgpt_import.py login` (or `uv run aao web login chatgpt`) and sign in by hand in the window it opens",
        "cloudflare": "ChatGPT is showing a security check: clear it by hand in the browser window, then run again",
        "content-timeout": "ChatGPT kept failing to render the conversation (its 'Could not load this ChatGPT conversation' card did not clear); wait a minute and try again, and if it persists open the chat by hand in the browser",
        "unknown": "the page did not settle into a signed-in state; run `chatgpt_import.py probe <chat>` and compare with references/chatgpt-dom.md",
    }

    def __init__(self, state, reason=""):
        self.state = state
        super().__init__(f"ChatGPT session is {state} ({reason}). {self.HINTS.get(state, '')}".strip())


def build(name, cfg=None, selectors=None) -> str:
    """A page function with its config and the shared helpers filled in."""
    text = (JS_DIR / f"{name}.js").read_text(encoding="utf-8")
    core = (JS_DIR / "_core.js").read_text(encoding="utf-8")
    payload = json.dumps(dict(cfg or {}, origin=ORIGIN, selectors=selectors or {}), ensure_ascii=False)
    return text.replace("__CFG__", payload, 1).replace("__CORE__", core, 1)


class ChatGPTWeb:
    def __init__(self, cli: PlaywrightCLI, *, selectors=None, timeout=240, tab=None):
        self.cli = cli
        self.selectors = selectors
        self.timeout = timeout
        self.tab = tab or DEFAULT_BROWSER["tab"]

    def call(self, name, cfg=None, timeout=None):
        result = self.cli.run_code(build(name, cfg, self.selectors), timeout or self.timeout, tab_name=self.tab)
        if not isinstance(result, dict):
            raise ChatGPTError(f"{name}: unexpected result: {str(result)[:300]}")
        if result.get("ok") is False:
            if result.get("state"):
                raise ChatGPTSessionError(result["state"], result.get("reason", ""))
            raise ChatGPTError(f"{name}: {result.get('reason', 'failed')}")
        return result

    def state(self) -> dict:
        """{state, url, title}; state is "ok", "logged-out", "cloudflare" or "unknown"."""
        return self.call("state")

    def read_chat(self, chat_id, min_html_chars=2000) -> dict:
        """{msgs: [{order, key, chars, head, headings, state, html}], imgs: [{order, key, ...}], busy, url}."""
        return self.call("read_chat", {"id": chat_id, "minHtmlChars": min_html_chars}, timeout=max(self.timeout, 300))

    def copy_report(self, chat_id, key) -> dict:
        """{ok, copied: [text, ...], button}; never raises, because the HTML conversion is the fallback."""
        try:
            return self.call("copy_report", {"id": chat_id, "key": key}, timeout=max(self.timeout, 300))
        except ChatGPTSessionError:
            raise
        except (ChatGPTError, PlaywrightError) as exc:
            return {"ok": False, "copied": [], "button": None, "reason": str(exc)}

    def download_image(self, chat_id, order, dest) -> dict:
        """Downloads generated image `order` to `dest`; a fetched picture comes back as `data`."""
        result = self.call("download_image", {"id": chat_id, "order": order, "dest": Path(dest).resolve().as_posix()},
                           timeout=max(self.timeout, 300))
        if result.get("base64"):
            result["data"] = base64.b64decode(result.pop("base64"))
        return result

    def probe(self, chat_id, out_dir) -> dict:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        return self.call("probe", {"id": chat_id, "dir": out.resolve().as_posix()}, timeout=max(self.timeout, 300))
