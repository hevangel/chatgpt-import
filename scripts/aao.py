# -*- coding: utf-8 -*-
"""The any-agent-orchestrator CLI (``aao``) as a Python interface.

The skill's listing layer runs on aao: it owns the signed-in ChatGPT browser profile, the
playwright session, and a studied recipe for ChatGPT projects and their chats
(``uv run aao chats --json chatgpt ...``). This module runs those commands and parses the
JSON; reading a chat's contents is NOT here — aao's ``read`` operation is Gemini-only, so
that stays with chatgpt_web.py.

    aao = AaoCLI.detect()                 # or AaoCLI(repo="B:/any-agent-orchestrator")
    aao.groups()                           # [{id, name, pinned, collapsed, ...}]
    aao.chats("Philosophy")                # {"project": {...}, "complete": bool, "chats": [...]}

Everything goes through one named tab of the shared Chrome: every command passes
``--session <name>``, so the skill's pages never take over another tool's tab.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

# aao prints progress lines around the JSON (and some steps print none at all); take the
# last JSON object in the output.
_JSON_TAIL = re.compile(r"(\{.*\})\s*$", re.S)

LOGIN_URL = "https://chatgpt.com/"


class AaoError(RuntimeError):
    """The aao CLI failed or is not usable."""


class AaoCLI:
    def __init__(self, repo, *, command=("uv", "run", "aao"), session="chatgpt-import", timeout=300):
        self.repo = Path(os.path.expanduser(str(repo)))
        if not (self.repo / "pyproject.toml").is_file():
            raise AaoError(f"{self.repo} does not look like the any-agent-orchestrator repo (no pyproject.toml)")
        self.command = list(command)
        self.session = session
        self.timeout = timeout

    @classmethod
    def detect(cls, *, session="chatgpt-import", config=None):
        """Find the aao checkout: the config's "aao"."repo", else the usual clones on this
        machine (B:\\any-agent-orchestrator, ~\\any-agent-orchestrator). None when absent."""
        candidates = []
        if config:
            candidates.append(config)
        candidates += [Path("B:/any-agent-orchestrator"), Path.home() / "any-agent-orchestrator",
                       Path.home() / "any-agent-orchestrator" / "any-agent-orchestrator"]
        for candidate in candidates:
            if candidate and (Path(os.path.expanduser(str(candidate))) / "pyproject.toml").is_file():
                return cls(candidate, session=session)
        return None

    def run(self, args, timeout=None, stream=False):
        """One aao command; returns the parsed JSON of its output (None for stream=True or
        when the command prints plain text, e.g. `web close`)."""
        argv = [*self.command, "--session", self.session, *args]
        if stream:
            done = subprocess.run(argv, cwd=str(self.repo), timeout=timeout or 1500)
            if done.returncode != 0:
                raise AaoError(f"{' '.join(argv)} failed with exit code {done.returncode}")
            return None
        try:
            done = subprocess.run(argv, cwd=str(self.repo), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=timeout or self.timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise AaoError(f"{' '.join(argv)} timed out after {timeout or self.timeout}s") from None
        except FileNotFoundError:
            raise AaoError(f"the aao command {' '.join(self.command)} is not available") from None
        out = (done.stdout or "").strip()
        if done.returncode != 0:
            detail = ((done.stderr or "").strip() or out)[-400:]
            raise AaoError(f"{' '.join(argv)} failed: {detail}")
        match = _JSON_TAIL.search(out)
        if not match:
            return None     # plain-text command (`web close` prints "closed shared")
        try:
            return json.loads(match.group(1))
        except ValueError as exc:
            raise AaoError(f"{' '.join(argv)} printed unparsable JSON: {exc}: {out[-300:]}") from exc

    def _ok(self, data, what):
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise AaoError(f"{what}: unexpected result: {str(data)[:400]}")
        return data

    def close(self):
        """Close this skill's tab; closes the browser too when no other tab remains."""
        self.run(["web", "close", "chatgpt"], timeout=120)

    # ---- reads
    def groups(self):
        """The sidebar's groups: [{id, name, pinned, collapsed, more, items}]."""
        data = self._ok(self.run(["chats", "--json", "chatgpt", "groups"]), "aao chats groups")
        if data.get("loggedIn") is False:
            raise AaoError("the aao ChatGPT browser is logged out — sign in: uv run aao web login chatgpt")
        return [s for s in data.get("sections", []) if s.get("kind") == "group"]

    def find_group(self, project):
        """The project whose id or (case-, space-, underscore-insensitive) name matches."""
        ident = str(project).strip()
        groups = self.groups()
        if re.fullmatch(r"g-p-[0-9a-f]{32}", ident, re.I):
            hits = [g for g in groups if str(g.get("id", "")).lower() == ident.lower()]
            needle = ident
        else:
            norm = lambda s: re.sub(r"[_\s-]+", " ", str(s or "").strip().lower())
            hits = [g for g in groups if norm(g.get("name")) == norm(ident)]
            needle = norm(ident)
        if len(hits) == 1:
            return hits[0]
        names = [g.get("name") for g in groups]
        if not hits:
            raise AaoError(f'no ChatGPT project named "{project}" (projects: {", ".join(names) or "none"}). '
                           f'Set "chatgpt_project" in .agents/chatgpt-import.json to one of these, or its id.')
        raise AaoError(f'several ChatGPT projects match "{needle}"; set "chatgpt_project" to the exact id')

    def chats(self, project):
        """Every chat of one project: {"project": {id, name}, "complete": bool,
        "chats": [{id, title, detail, url}]}. `complete` is false when only the sidebar's
        newest five chats could be read."""
        group = self.find_group(project)
        # the aao recipe matches --group by exact project NAME (not id)
        data = self._ok(self.run(["chats", "--json", "chatgpt", "list", "--group", group["name"]]),
                        f"aao chats list --group {group['name']}")
        section = next((s for s in data.get("sections", []) if s.get("id") == group["id"]), None)
        if not section:
            raise AaoError(f"aao chats list did not return the project {group['name']}")
        items, complete = list(section.get("items") or []), bool(section.get("complete"))
        chats = []
        for item in items:
            chat_id = str(item.get("id") or "")
            if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", chat_id, re.I):
                continue        # Codex cloud threads and other non-chat rows have no /c/<id> link
            chats.append({"id": chat_id.lower(),
                          "title": (item.get("title") or "").strip(),
                          "detail": (item.get("detail") or "").strip(),
                          "url": item.get("url") or f"https://chatgpt.com/c/{chat_id.lower()}"})
        return {"project": {"id": group["id"], "name": group["name"]}, "complete": complete, "chats": chats}

    def logged_in(self):
        data = self._ok(self.run(["chats", "--json", "chatgpt", "groups"]), "aao chats groups")
        return data.get("loggedIn") is not False

    # ---- actions the skill performs only on explicit user request
    def login(self):
        """Open the shared browser and wait for a human to sign in (streams aao's output)."""
        self.run(["web", "login", "chatgpt"], timeout=1500, stream=True)
