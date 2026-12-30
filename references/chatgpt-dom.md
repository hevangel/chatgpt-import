# ChatGPT page knowledge (chatgpt.com, desktop web)

Every selector carries the date it was last verified against the live page. When a page
function fails or `probe` shows a mismatch, re-verify the selector here first, then change
it either per-repo (`"selectors"` in `.agents/chatgpt-import.json` overrides any key) or in
`scripts/js/_core.js` (the shared default), and push the fix back to the skill repo.

Much of this was first studied for any-agent-orchestrator (`web_chats_chatgpt.py`,
`web.py`, `spec/web_interfaces.md`, studied 2026-11-11, re-checked 2026-12-01); this file
restates what the import path uses.

## Modes on one page

- chatgpt.com shows **ChatGPT or Codex in the same page and remembers the last one shown**,
  across `/` and even `/c/<id>` loads (the chat opens, the sidebar stays Codex).
- Since 2026-11-30 the mode menu is gone; an app rail `nav[data-app-navigation-rail]` holds
  Home (`button[data-sidebar-destination='builtin:home']`), which is `data-selected` and
  `aria-current="page"` while ChatGPT is shown. **Right after a load it reads selected for
  ~3 s even in Codex** — trust the state only once it has held for 4 s (implemented in
  `modeShown`, `_core.js`).
- Older page (still handled): `button[aria-label^='Switch mode, current mode: ']`.
- **Reading does not switch modes** — a chat's content renders in either mode; only `probe`
  reports which is shown. A new chat additionally has a Chat | Work composer toggle
  (`[role=group][aria-label='Composer mode']`), irrelevant when only reading.

## Session state

- Signed in: `button[aria-label='Open profile menu']` visible.
- Logged out: a visible "Log in"/"Sign up" button (exact text, one of log in / sign in /
  login / sign up / get started / continue with …), or the URL under `/auth`, `/login`,
  `/sign-in`.
- Cloudflare check: `document.title` starts with "Just a moment" — stop and let a human
  clear it.

## Chat pages (`/c/<uuid>`)

- Verified 2026-11-11 (aao). A turn sits in `[data-talvt-turn-state]` — `complete` when
  done; any other value, or a visible `button[aria-label^='Stop']` /
  `[data-testid='stop-button']`, means it is still writing.
- The user's message bubble: `[data-user-message-bubble='true']`.
- **The assistant reply: `[data-markdown-text-style='assistant-message']`** — one per
  assistant turn; the report is the longest *completed* one (the last turn of an article
  chat is usually the cover image, not the report).
- Generated images: `[data-testid='generated-image-preview']` (may be the `<img>` itself or
  a wrapper). Clicking one opens a viewer `[role='dialog']` with a **Download** button;
  `page.waitForEvent('download')` around the click yields the file. Without the button, the
  dialog's largest `<img>` URL can be fetched with the page's own session
  (`tab.request.get`).
- Long chats virtualize: only turns near the viewport are in the DOM, and scrolling up
  loads earlier history. The read path scrolls to the top until the history stops growing,
  then back down collecting assistant messages and image previews (`walk`/`snap`/`finder`
  in `_core.js`). Movement is polled through every scrollable element because the scroller
  is not a stable element.
- The message's **Copy button**: rendered near the message (usually under its turn) on
  hover; identified by `data-testid` or `aria-label` containing "copy", preferring the
  closest button below the message inside the same turn. Not yet verified live (2026-12-28)
  — `probe` reports `copyButtons` with their attributes; if ChatGPT renames them, adjust the
  `isCopy` matcher in `_core.js`.
- Copy writes to the clipboard; the capture arms `navigator.clipboard.writeText`/`write`
  and a `copy` event listener first, so neither window focus nor the OS clipboard is needed.
- Images host under a signed media host (`*.blob.core.windows.net` / oaiusercontent-style
  URLs, short-lived); download through the page session, not by re-fetching later.

## Projects (listing runs on aao, kept here for probe/diagnostics)

- A conversation in a project lives at `/g/g-p-<32 hex>[-slug]/c/<uuid>`; the same chat is
  always reachable at `/c/<uuid>`; a project's home page is `/g/<id>/project` and lists all
  its chats (`main a[href]`), loading more as it scrolls.
- Sidebar `nav[aria-label='Chat history']`; sections start at
  `[data-app-action-sidebar-section-toggle]` (Pinned / Projects / Recents); a project row is
  `[data-app-action-sidebar-project-row]` with `data-app-action-sidebar-project-id|label|
  collapsed`; a chat row is `[data-sidebar-cycle-item]` (`aria-label` = title).
- **Menus are Radix menus: focus the button and press Enter** (no hover, no click).
  Chat actions: Rename, Pin/Unpin, Lock, Share, Archive, Delete, Move to project (submenu
  via ArrowRight), Remove from project. Project actions: Share, Rename, Settings, Project
  home, Pin/Unpin, Delete project.
- **Deleting a project permanently deletes its chats.** This skill never moves, renames or
  deletes anything.

## Export realities (why two markdown routes)

- The built-in markdown/copy path mangles Deep Research reports: citation tokens
  (`citeturn0search0`, `【cite: turn0searchN】`) survive as text and clickable citations are
  lost; Word/PDF export keeps them but is a different artifact. Hence: capture the Copy
  button in-page AND convert the message HTML, prefer the copied text when lengths agree
  (0.8–1.2×), record the method in `source.json`.
- Chat-export artifacts are stripped afterwards (the same tokens this repo's other skills
  strip): `\bciteturn\w*`, `\bturn\d[a-z0-9]*\b`, `【cite: …】` wrappers, private-use
  characters U+E000–F8FF.
