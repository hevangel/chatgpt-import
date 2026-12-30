#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""chatgpt-import — pull finished articles out of a ChatGPT project into the scratchpad.

A chat counts as finished when its title carries the done marker from the repo config
(.agents/chatgpt-import.json). Importing saves the Deep Research report as markdown and the
generated cover image into scratchpad/chatgpt_import/<slug>/, and a ledger remembers which
chats were already imported and which are already published on the site. It never writes
outside the scratch directory — promoting an import into the site's articles/ stays the
site's own workflow.

Listing runs on the any-agent-orchestrator CLI (`aao chats chatgpt ...`, which owns the
signed-in ChatGPT browser); reading runs in a tab of that same browser through
playwright-cli. Both are read-only on ChatGPT: nothing is sent, renamed, moved or deleted.

    py -3 scripts/chatgpt_import.py init
    py -3 scripts/chatgpt_import.py login            # open the browser; you sign in
    py -3 scripts/chatgpt_import.py status           # list the project's chats, classified
    py -3 scripts/chatgpt_import.py import --chat <id-or-title> [--image N] [--yes]
    py -3 scripts/chatgpt_import.py probe <chat>     # diagnostics when the page changed
    py -3 scripts/chatgpt_import.py mark <chat> published <slug>   # or: not-published | skip | ready
    py -3 scripts/chatgpt_import.py close

Add --json for machine-readable output. The agent invoking this skill runs status, shows
the ready list to the user, and only then imports with --chat ... --yes.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from aao import AaoCLI, AaoError                     # noqa: E402
from chatgpt_web import ChatGPTError, ChatGPTSessionError, ChatGPTWeb, DEFAULT_BROWSER, ORIGIN  # noqa: E402
from md_convert import (clean_markdown, ensure_title, html_to_markdown, image_format,  # noqa: E402
                        image_size, word_count)
from pw import PlaywrightCLI                         # noqa: E402

CONFIG_REL = ".agents/chatgpt-import.json"
PUBLISHED_MIN, PUBLISHED_MAYBE = 0.92, 0.75
MARKER_HINTS = ("✅", "✔", "☑", "[done]", "[ready]", "(done)", "done:", "✓")


# ---------------------------------------------------------------- repo, config, ledger
def repo_root() -> Path:
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, encoding="utf-8", timeout=15)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return Path.cwd()


def config_path(root: Path) -> Path:
    return root / CONFIG_REL


def load_config(root: Path) -> dict:
    path = config_path(root)
    if not path.is_file():
        sys.exit(f"no config at {path} — run: py -3 .agents/skills/chatgpt-import/scripts/chatgpt_import.py init")
    config = json.loads(path.read_text(encoding="utf-8"))
    config["_path"] = str(path)
    config["_root"] = str(root)
    return config


def default_config(root: Path) -> dict:
    return {
        "chatgpt_project": root.name.replace("_", " ").replace("-", " ").strip().title(),
        "scratch_dir": "scratchpad/chatgpt_import",
        "published": {"path": "content.json", "section": "articles"},
        "marker": {"text": "", "position": "prefix"},
        "aao": {"session": "chatgpt-import"},
        "browser": dict(DEFAULT_BROWSER),
        "selectors": {},
    }


def write_config(root: Path) -> Path:
    path = config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(default_config(root), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def scratch_root(config) -> Path:
    scratch = Path(config.get("scratch_dir") or "scratchpad/chatgpt_import")
    return scratch if scratch.is_absolute() else Path(config["_root"]) / scratch


def load_ledger(config) -> dict:
    path = scratch_root(config) / "ledger.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("chats"), dict):
                return data
        except ValueError:
            pass
    return {"updated": None, "chats": {}}


def save_ledger(config, ledger: dict) -> Path:
    path = scratch_root(config) / "ledger.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path.write_text(json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def load_published_titles(config):
    """The titles of the site's published articles: [(slug, title)]."""
    published = config.get("published") or {}
    path = Path(published.get("path") or "content.json")
    path = path if path.is_absolute() else Path(config["_root"]) / path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"warning: cannot read the published index {path}: {exc}", file=sys.stderr)
        return []
    section = published.get("section") or "articles"
    for sec in data.get("sections", []):
        if sec.get("id") == section:
            return [(item.get("slug"), item.get("title") or "") for item in sec.get("items", [])]
    print(f"warning: no section {section!r} in {path}", file=sys.stderr)
    return []


# ---------------------------------------------------------------- marker and titles
def marker_of(config) -> dict:
    marker = config.get("marker") or {}
    return {"text": str(marker.get("text") or ""), "position": marker.get("position") or "prefix"}


def has_marker(title: str, marker: dict) -> bool:
    if not marker["text"]:
        return False
    where = marker["position"]
    if where == "prefix":
        return title.startswith(marker["text"])
    if where == "suffix":
        return title.rstrip().endswith(marker["text"])
    return marker["text"] in title


def strip_marker(title: str, marker: dict) -> str:
    text = title
    if marker["text"]:
        if marker["position"] == "prefix" and text.startswith(marker["text"]):
            text = text[len(marker["text"]):]
        elif marker["position"] == "suffix" and text.rstrip().endswith(marker["text"]):
            text = text.rstrip()[: -len(marker["text"])]
        elif marker["position"] == "contains":
            text = text.replace(marker["text"], "", 1)
    return re.sub(r"\s+", " ", text).strip(" \t-–—:·.,|*")


def normalize_title(title: str) -> str:
    table = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"})
    text = (title or "").translate(table).lower()
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def title_variants(title: str):
    """The whole title, and its main part before a colon or dash (subtitle)."""
    seen, out = set(), []
    for candidate in [title, re.split(r"[:：]", title)[0], re.split(r"\s[—–-]\s", title)[0]]:
        norm = normalize_title(candidate)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def title_similarity(a: str, b: str) -> float:
    return max(difflib.SequenceMatcher(None, x, y).ratio()
               for x in title_variants(a) for y in title_variants(b))


def find_published(title: str, published):
    """Best (slug, ratio) over the index; main titles only in the variants."""
    best_slug, best = None, 0.0
    for slug, known in published:
        ratio = title_similarity(title, known)
        if ratio > best:
            best_slug, best = slug, ratio
    return best_slug, best


def slugify(title: str, chat_id: str) -> str:
    slug = re.sub(r"_+", "_", re.sub(r"[^\w]+", "_", (title or "").lower(), flags=re.UNICODE)).strip("_")
    return (slug or f"chat-{chat_id[:8]}")[:80]


def detect_markers(titles):
    """Marker candidates for a first run: what the titles commonly start or end with."""
    counts = {}
    for title in titles:
        for hint in MARKER_HINTS:
            if title.startswith(hint):
                counts.setdefault("prefix", {}).setdefault(hint, 0)
                counts["prefix"][hint] += 1
            if title.rstrip().endswith(hint):
                counts.setdefault("suffix", {}).setdefault(hint, 0)
                counts["suffix"][hint] += 1
    return counts


# ---------------------------------------------------------------- wiring
def make_aao(config):
    aao_cfg = config.get("aao") or {}
    return AaoCLI.detect(session=aao_cfg.get("session") or "chatgpt-import",
                         config=aao_cfg.get("repo"))


def make_web(config):
    browser = dict(DEFAULT_BROWSER)
    browser.update(config.get("browser") or {})
    cli = PlaywrightCLI(browser["session"], browser["profile"], channel=browser.get("channel") or "chrome",
                        headed=bool(browser.get("headed", True)), lock_dir=browser.get("lock_dir"))
    cli.open(ORIGIN)
    return ChatGPTWeb(cli, selectors=config.get("selectors") or {}), browser


# ---------------------------------------------------------------- classification
def classify(chat, ledger_entry, published, marker):
    """-> (status, detail). One of ready / not-ready / downloaded / published / skipped."""
    entry = ledger_entry or {}
    status = entry.get("status")
    if status == "published":
        slugs = {slug for slug, _ in published}
        if entry.get("slug") in slugs:
            return "published", entry.get("slug")
        return "ready", "the ledger says published, but the slug is not in the index any more"
    if status == "downloaded":
        if entry.get("folder") and Path(entry["folder"]).is_dir():
            return "downloaded", entry.get("folder")
        return "ready", "the import folder is gone"
    if status == "skipped":
        return "skipped", entry.get("note") or ""
    title = chat.get("title") or ""
    slug, ratio = find_published(strip_marker(title, marker), published)
    if ratio >= PUBLISHED_MIN:
        return "published", slug
    if ratio >= PUBLISHED_MAYBE and has_marker(title, marker):
        return "maybe-published", f"{ratio:.2f} like {slug}"
    if has_marker(title, marker):
        return "ready", ""
    return "not-ready", ""


def summarize_chat(web, chat):
    """What a ready chat contains: the report candidate and its images (one page load)."""
    data = web.read_chat(chat["id"], min_html_chars=10 ** 9)     # never carry html in status
    msgs = data.get("msgs") or []
    report = max(msgs, key=lambda m: m.get("chars", 0), default=None)
    return {"msgs": len(msgs), "report_chars": (report or {}).get("chars", 0),
            "report_head": (report or {}).get("head", "")[:160].replace("\n", " "),
            "images": len(data.get("imgs") or []), "busy": data.get("busy", False)}


# ---------------------------------------------------------------- import
def report_markdown(web, chat_id, read, title):
    """(markdown, method, stats): the Copy button's text when it agrees with the HTML
    conversion, else the conversion."""
    msgs = read.get("msgs") or []
    report = max((m for m in msgs if (m.get("state") in (None, "complete"))), key=lambda m: m.get("chars", 0))
    converted, conv_stats = clean_markdown(html_to_markdown(report.get("html") or ""))
    copied_text = ""
    if report.get("html"):
        capture = web.copy_report(chat_id, report["key"])
        best = max((t for t in capture.get("copied") or []), key=len, default="")
        copied_text, _ = clean_markdown(best)
    if copied_text:
        low, high = sorted((len(copied_text.strip()), len(converted.strip())))
        if low >= 0.8 * high:
            return copied_text, "copy-button", {"capture": capture.get("button"), "convert_stats": conv_stats}
    return converted, "html-convert", {"convert_stats": conv_stats}


def import_chat(web, config, chat, ledger, *, image_index=None, force=False):
    """One chat -> scratch_root/<slug>/{index.md, cover.<ext>, source.json}; ledger updated."""
    marker = marker_of(config)
    title = strip_marker(chat.get("title") or "", marker) or (chat.get("title") or "").strip()
    slug = slugify(title, chat["id"])
    folder = scratch_root(config) / slug
    if folder.exists() and not force:
        raise ChatGPTError(f"{folder} already exists (pass --force to overwrite)")
    print(f"reading {chat['title']!r} ...", flush=True)
    read = web.read_chat(chat["id"])
    if not read.get("msgs"):
        raise ChatGPTError("the chat has no assistant messages")
    markdown, method, stats = report_markdown(web, chat["id"], read, title)
    markdown = ensure_title(markdown, title)
    if len(markdown) < 2000:
        raise ChatGPTError(f"the report came out implausibly short ({len(markdown)} chars); "
                           "run probe on this chat and compare references/chatgpt-dom.md")

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.md").write_text(markdown, encoding="utf-8")

    images = read.get("imgs") or []
    cover_note, cover_source = "", None
    if images:
        pick = len(images) - 1 if image_index is None else image_index
        if not 0 <= pick < len(images):
            raise ChatGPTError(f"--image {pick} is out of range: this chat has {len(images)} image(s)")
        raw = folder / "cover-download.bin"
        result = web.download_image(chat["id"], pick, raw.resolve().as_posix())
        data = result.get("data")
        if data is None:
            data = raw.read_bytes()
        kind = image_format(data)
        if not kind:
            raise ChatGPTError(f"the downloaded cover is not a recognised image ({len(data)} bytes)")
        if image_size(data, kind) and image_size(data, kind)[0] < 400:
            print(f"warning: the cover is only {image_size(data, kind)[0]}px wide", file=sys.stderr)
        cover = folder / f"cover.{kind}"
        cover.write_bytes(data)
        if raw.exists() and raw.resolve() != cover.resolve():
            raw.unlink(missing_ok=True)
        cover_note, cover_source = f"cover.{kind}", {"image_order": pick, "how": result.get("how"),
                                                     "suggested_name": result.get("suggested")}
    else:
        print("warning: this chat has no generated images; no cover was saved", file=sys.stderr)

    source = {
        "chat": {"id": chat["id"], "url": chat.get("url") or f"{ORIGIN}/c/{chat['id']}",
                 "title": chat.get("title"), "project": config.get("chatgpt_project")},
        "article": {"slug": slug, "title": title, "words": word_count(markdown), "chars": len(markdown)},
        "import": {"date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "markdown_method": method,
                   "report_chars": max((m.get("chars", 0) for m in read.get("msgs") or []), default=0),
                   "image_index": (cover_source or {}).get("image_order"), "images_in_chat": len(images),
                   "cover": cover_note or None},
    }
    (folder / "source.json").write_text(json.dumps(source, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    ledger["chats"][chat["id"]] = {
        "title": chat.get("title"), "status": "downloaded", "slug": slug,
        "folder": folder.resolve().as_posix(), "chat_url": source["chat"]["url"],
        "imported_at": source["import"]["date"], "markdown_method": method,
    }
    return source


# ---------------------------------------------------------------- commands
def cmd_init(args, root):
    path = write_config(root)
    config = load_config(root)
    save_ledger(config, load_ledger(config))
    print(f"wrote {path}\nwrote {scratch_root(config) / 'ledger.json'}\n"
          f"next: set \"chatgpt_project\" and \"marker\".\"text\" in {path}, then run status")


def cmd_login(args, config):
    aao = make_aao(config)
    if aao:
        aao.login()
        return
    browser = dict(DEFAULT_BROWSER)
    browser.update(config.get("browser") or {})
    cli = PlaywrightCLI(browser["session"], browser["profile"], channel=browser.get("channel") or "chrome",
                        headed=bool(browser.get("headed", True)), lock_dir=browser.get("lock_dir"))
    cli.open(ORIGIN)
    print(f"log in to ChatGPT in the browser window (profile {browser['profile']}); waiting up to 15 minutes ...")
    web = ChatGPTWeb(cli, selectors=config.get("selectors") or {})
    deadline = time.time() + 900
    while time.time() < deadline:
        state = web.state().get("state")
        if state == "ok":
            print("logged in")
            return
        time.sleep(5)
    raise ChatGPTError("timed out waiting for the login")


def cmd_status(args, config):
    aao = make_aao(config)
    if not aao:
        raise AaoError("the any-agent-orchestrator checkout was not found (set \"aao\".\"repo\" in the config); "
                       "listing needs it — reading a single chat still works: import --chat <id>")
    marker = marker_of(config)
    ledger = load_ledger(config)
    published = load_published_titles(config)
    listing = aao.chats(config.get("chatgpt_project"))
    web = None
    rows = []
    for chat in listing["chats"]:
        entry = ledger["chats"].get(chat["id"]) or {}
        status, detail = classify(chat, entry, published, marker)
        rows.append({"id": chat["id"], "title": chat.get("title"), "status": status, "detail": detail,
                     "url": chat.get("url")})
    if not marker["text"]:
        counts = detect_markers([r["title"] for r in rows])
        print('no done marker is configured (.agents/chatgpt-import.json -> "marker").')
        for where, hits in counts.items():
            for text, count in sorted(hits.items(), key=lambda kv: -kv[1]):
                print(f'  {count:3d} chat title(s) have {text!r} at the {where}')
        print("set \"marker\" to the text and position you use, then run status again; "
              "until then nothing counts as ready.")
    for row in rows:
        if row["status"] == "ready" and not args.json:
            if web is None:
                web, _ = make_web(config)
            row["contents"] = summarize_chat(web, row)
            ledger["chats"].setdefault(row["id"], {"title": row["title"]})
            ledger["chats"][row["id"]].setdefault("status", None)
    ledger["chats"] = {k: v for k, v in ledger["chats"].items() if v.get("status")}
    save_ledger(config, ledger)
    project = listing.get("project") or {}
    if args.json:
        print(json.dumps({"ok": True, "project": project, "complete": listing.get("complete"), "chats": rows},
                         indent=2, ensure_ascii=False))
        return
    print(f"ChatGPT project {project.get('name')!r} ({project.get('id')}): {len(rows)} chat(s)"
          + ("" if listing.get("complete") else " — only the newest few (the project page did not load fully)"))
    for row in sorted(rows, key=lambda r: (r["status"] != "ready", r["status"] != "maybe-published", r["title"] or "")):
        line = f"  {row['status']:>16}  {row['title']}"
        if row.get("detail"):
            line += f"  [{row['detail']}]"
        print(line)
        contents = row.get("contents")
        if contents:
            print(f"{'':>20}report ≈{contents['report_chars']:,} chars, {contents['images']} image(s)"
                  + (", still generating" if contents["busy"] else ""))
    ready = [r for r in rows if r["status"] == "ready"]
    if ready:
        print(f"\nready to import: {', '.join(r['id'][:8] for r in ready)}\n"
              "import one:      import --chat <id-or-title-prefix> [--image N] --yes")


def cmd_import(args, config):
    marker = marker_of(config)
    ledger = load_ledger(config)
    published = load_published_titles(config)
    aao = make_aao(config)
    listing = None
    if aao:
        try:
            listing = aao.chats(config.get("chatgpt_project"))
        except AaoError as exc:
            print(f"warning: {exc}", file=sys.stderr)
    chats = (listing or {}).get("chats") or []
    wanted = []
    for ref in args.chat:
        hit = next((c for c in chats if c["id"] == ref or c["id"].startswith(ref)), None)
        if not hit:
            needle = normalize_title(ref)
            hits = [c for c in chats if normalize_title(c.get("title") or "").startswith(needle)] if needle else []
            hit = hits[0] if len(hits) == 1 else None
        if not hit and ledger["chats"].get(ref):
            entry = ledger["chats"][ref]
            hit = {"id": ref, "title": entry.get("title") or ref, "url": entry.get("chat_url")}
        if not hit:
            raise ChatGPTError(f'no chat matches "{ref}" (listed: {len(chats)}; use an id or an exact title prefix)')
        wanted.append(hit)
    if not wanted:
        sys.exit("nothing to import: pass --chat <id-or-title> (run status first)")
    plan = []
    for chat in wanted:
        entry = ledger["chats"].get(chat["id"]) or {}
        status, detail = classify(chat, entry, published, marker)
        plan.append((chat, status))
        if status in ("published", "skipped") and not args.force:
            print(f"skip {chat['title']!r}: {status} ({detail}) — pass --force to import anyway")
    wanted = [chat for chat, status in plan if status not in ("published", "skipped") or args.force]
    if not wanted:
        return
    for chat, status in plan:
        if status == "maybe-published":
            print(f"note: {chat['title']!r} looks already published — use mark <chat> published <slug> instead, or --force")
    if not args.yes and sys.stdin.isatty():
        answer = input(f"import {len(wanted)} chat(s) into {scratch_root(config)}? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("cancelled")
            return
    web, _ = make_web(config)
    results = []
    try:
        for chat in wanted:
            source = import_chat(web, config, chat, ledger, image_index=args.image, force=args.force)
            save_ledger(config, ledger)
            results.append(source)
            print(f"imported {source['article']['slug']}: {source['article']['words']:,} words, "
                  f"{source['import']['cover'] or 'no cover'}, via {source['import']['markdown_method']}")
    finally:
        if args.json:
            print(json.dumps({"ok": True, "imported": results}, indent=2, ensure_ascii=False))


def cmd_probe(args, config):
    web, _ = make_web(config)
    out = Path(args.dir) if args.dir else scratch_root(config) / "probes" / f"{args.chat[:8]}-{datetime.now():%Y%m%d-%H%M%S}"
    data = web.probe(args.chat, out.resolve().as_posix())
    print(json.dumps(data, indent=2, ensure_ascii=False))
    print(f"\nscreenshots in {out}")


def cmd_mark(args, config):
    aao = make_aao(config)
    ledger = load_ledger(config)
    chat = None
    if aao:
        try:
            chats = aao.chats(config.get("chatgpt_project")).get("chats") or []
            chat = next((c for c in chats if c["id"] == args.chat or c["id"].startswith(args.chat)
                         or normalize_title(c.get("title") or "") == normalize_title(args.chat)), None)
        except AaoError:
            pass
    entry = ledger["chats"].get(args.chat) or (dict(chat) if chat else {})
    key = (chat or {}).get("id") or (args.chat if args.chat in ledger["chats"] else None)
    if not key:
        sys.exit(f'unknown chat "{args.chat}" (run status, or pass the full chat id)')
    entry = ledger["chats"].setdefault(key, {"title": (chat or {}).get("title")})
    if args.status == "published":
        if not args.slug:
            sys.exit("mark published needs --slug <article-slug>")
        entry.update({"status": "published", "slug": args.slug})
    elif args.status == "skip":
        entry.update({"status": "skipped", "note": args.note or ""})
    else:
        entry.update({"status": None})
        ledger["chats"].pop(key)
    save_ledger(config, ledger)
    print(f"{key}: {args.status}" + (f" -> {args.slug}" if args.slug else ""))


def cmd_close(args, config):
    aao = make_aao(config)
    if aao:
        aao.close()
        return
    browser = dict(DEFAULT_BROWSER)
    browser.update(config.get("browser") or {})
    PlaywrightCLI(browser["session"], browser["profile"], channel=browser.get("channel") or "chrome",
                  headed=bool(browser.get("headed", True)), lock_dir=browser.get("lock_dir")).close()
    print("closed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="path to the repo config (default .agents/chatgpt-import.json)")
    parser.add_argument("--json", action="store_true", help="machine-readable output where supported")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="write the starter config and an empty ledger")
    sub.add_parser("login", help="open the ChatGPT browser; you sign in by hand")
    status = sub.add_parser("status", help="list the project's chats, classified")
    imp = sub.add_parser("import", help="download a chat's report and cover into the scratchpad")
    imp.add_argument("--chat", action="append", required=True, help="chat id, id prefix, or exact title (repeatable)")
    imp.add_argument("--image", type=int, default=None, help="which generated image is the cover (default: the last)")
    imp.add_argument("--yes", action="store_true", help="skip the confirmation prompt (the agent passes this after the user chose)")
    imp.add_argument("--force", action="store_true", help="overwrite an existing folder / re-import a published chat")
    probe = sub.add_parser("probe", help="diagnostics for one chat (screenshots + selector report)")
    probe.add_argument("chat", help="chat id or id prefix")
    probe.add_argument("--dir", help="where to write the screenshots")
    mark = sub.add_parser("mark", help="manual override of a chat's classification")
    mark.add_argument("chat", help="chat id, id prefix, or exact title")
    mark.add_argument("status", choices=["published", "not-published", "skip", "ready"])
    mark.add_argument("--slug", help="the site slug, for: mark <chat> published")
    mark.add_argument("--note", help="why it was skipped")
    sub.add_parser("close", help="close this skill's browser tab (and the browser when nothing else uses it)")
    args = parser.parse_args(argv)
    root = Path(args.config).resolve().parent.parent if args.config else repo_root()
    try:
        if args.command == "init":
            cmd_init(args, root)
            return 0
        config = load_config(root)
        {"login": cmd_login, "status": cmd_status, "import": cmd_import,
         "probe": cmd_probe, "mark": cmd_mark, "close": cmd_close}[args.command](args, config)
        return 0
    except (AaoError, ChatGPTError, ChatGPTSessionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
