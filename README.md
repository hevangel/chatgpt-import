# chatgpt-import

A shared [agent skill](SKILL.md): pulls finished articles (Deep Research report + generated
cover) out of a named ChatGPT project into the host repo's scratchpad, with a ledger that
tracks which chats are already imported and which are already published on the host site.
Works identically in every repo that installs it — the ChatGPT project name, done marker,
paths and published index are the host repo's config, never hardcoded.

Listing runs on the **any-agent-orchestrator CLI** (`aao chats chatgpt …`, which owns the
signed-in ChatGPT browser); reading a chat runs through **playwright-cli** in a tab of that
same browser, behind aao's cross-process ticket lock. Read-only on ChatGPT.

## Layout

    SKILL.md                     the agent-facing skill (frontmatter, hard rules, procedure)
    README.md                    this file — install, config, sharing
    scripts/pw.py                reusable playwright-cli control (sessions, named tabs, ticket lock)
    scripts/aao.py               the aao CLI as a Python interface (projects, chat lists, login/close)
    scripts/chatgpt_web.py       ChatGPT reads through playwright-cli (state, chat, copy, image, probe)
    scripts/js/*.js              the page functions sent through run-code (one file per operation)
    scripts/md_convert.py        ChatGPT HTML → markdown; chat-export artifact cleanup; image sniffing
    scripts/chatgpt_import.py    the CLI: init | login | status | import | probe | mark | close
    scripts/tests/test_offline.py  offline unit tests (no browser needed)

Nothing repo-specific lives inside this folder, so `git subtree pull` never conflicts.

## Install into a repo (git subtree)

From the host repo's root:

    git subtree add --prefix=.agents/skills/chatgpt-import https://github.com/hevangel/chatgpt-import.git main

Then create the host config:

    py -3 .agents/skills/chatgpt-import/scripts/chatgpt_import.py init
    # → .agents/chatgpt-import.json  (set chatgpt_project and marker)
    # → scratchpad/chatgpt_import/ledger.json

## Update / contribute back

    git subtree pull  --prefix=.agents/skills/chatgpt-import https://github.com/hevangel/chatgpt-import.git main
    git subtree push  --prefix=.agents/skills/chatgpt-import https://github.com/hevangel/chatgpt-import.git main

Plain merges (no `--squash`), so pushes round-trip cleanly. Work on the skill in the host
repo, run the tests, then `subtree push`; a change made directly in the standalone clone is
brought into a host with `subtree pull`. Committing in the host repo usually looks like
`chatgpt-import: what changed and why`.

## Host-repo config (`.agents/chatgpt-import.json`)

```json
{
  "chatgpt_project": "Philosophy",
  "scratch_dir": "scratchpad/chatgpt_import",
  "published": { "path": "content.json", "section": "articles" },
  "marker": { "text": "✅ ", "position": "prefix" },
  "aao": { "repo": "", "session": "chatgpt-import" },
  "browser": { "session": "aao-web-chatgpt", "profile": "~/.aao/browser-profiles/chatgpt",
               "channel": "chrome", "headed": true, "lock_dir": "~/.aao/browser-locks",
               "tab": "chatgpt-import" },
  "selectors": {}
}
```

| Key | Meaning |
|---|---|
| `chatgpt_project` | exact ChatGPT project name (or `g-p-…` id) the articles live in |
| `scratch_dir` | where imports land; also holds `ledger.json` and `probes/` |
| `published` | which file/section lists the site's articles (for title matching) |
| `marker` | the title text that marks a chat done; `position`: `prefix`, `suffix`, `contains` |
| `aao.repo` | empty = auto-detect the any-agent-orchestrator checkout; set it when it lives elsewhere |
| `browser` | the playwright session, profile, ticket-lock dir and tab name; defaults are aao's own ChatGPT browser |
| `selectors` | per-selector overrides for the studied ChatGPT page (see `references/chatgpt-dom.md` in the host copy of the skill) |

The **ledger** (`<scratch_dir>/ledger.json`) is runtime state: one row per known chat
(title, status `downloaded`/`published`/`skipped`, slug, folder, chat URL, dates).

## Requirements

- `playwright-cli` on PATH (`npm install -g @playwright/cli`) and Google Chrome.
- The aao checkout (`any-agent-orchestrator`) for listing/login/close; its ChatGPT profile
  must be signed in once by a human (`aao web login chatgpt` or the skill's `login`).
- Python 3.9+, standard library only. Tests: `py -3 -m unittest discover -s scripts/tests`.

## Provenance notes

The ChatGPT page knowledge (project routes, sidebar selectors, turn/message/image markup,
Radix menus, the ChatGPT-vs-Codex rail) was first studied in any-agent-orchestrator
(`src/orchestrator/web_chats_chatgpt.py`, `spec/web_interfaces.md`, 2026-11/12) and is
restated here with dates in `references/chatgpt-dom.md`. ChatGPT's own markdown/copy export
is known to lose or mangle citations (`citeturn…` tokens); that is why the import captures
the Copy button in-page and always runs the HTML conversion as the second route.
