# -*- coding: utf-8 -*-
"""Offline tests: everything that needs no browser. Run with

    py -3 -m unittest discover -s <skill>/scripts/tests -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import md_convert  # noqa: E402
import pw  # noqa: E402
import chatgpt_import as cli  # noqa: E402


class ParseResult(unittest.TestCase):
    def test_object(self):
        self.assertEqual(pw.parse_result('{"ok": true, "n": 3}'), {"ok": True, "n": 3})

    def test_string_wrapping(self):
        self.assertEqual(pw.parse_result('"{\\"ok\\": true}"'), {"ok": True})
        self.assertEqual(pw.parse_result('"b{\\"x\\":1}"'), {"x": 1})     # prefix noise, JSON tail

    def test_double_wrapped(self):
        self.assertEqual(pw.parse_result(json.dumps(json.dumps(json.dumps({"ok": 2})))), {"ok": 2})

    def test_not_json(self):
        self.assertEqual(pw.parse_result("hello world"), {"raw": "hello world"})
        with self.assertRaises(pw.PlaywrightError):
            pw.parse_result("")


class ParseSessions(unittest.TestCase):
    def test_list_format(self):
        out = "- aao-web-chatgpt:\n  - status: open\n  - browser: chrome\n- other:\n  - status: closed\n"
        self.assertEqual(pw.parse_sessions(out), {"aao-web-chatgpt": "open", "other": "closed"})

    def test_empty(self):
        self.assertEqual(pw.parse_sessions("  (no browsers)\n"), {})


class TicketLock(unittest.TestCase):
    def test_serializes_and_cleans_up(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            seen, order = [], []
            lock_dir = Path(tmp) / "locks"
            def worker(n):
                with pw.ticket_lock(lock_dir, op=f"w{n}", ttl_s=60):
                    order.append(f"in{n}")
                    seen.append(sorted(p.name for p in lock_dir.glob("*.ticket")))
                    order.append(f"out{n}")
            threads = [threading.Thread(target=worker, args=(n,)) for n in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            # every critical section is uninterleaved (each "in" is immediately followed by
            # its own "out"), and the queue empties
            worker_of = lambda step: step[2:] if step.startswith("in") else step[3:]
            for i in range(0, len(order), 2):
                self.assertEqual(worker_of(order[i]), worker_of(order[i + 1]), "sections interleaved")
            self.assertEqual([p.name for p in lock_dir.glob("*.ticket")], [])

    def test_evicts_dead_ticket(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_dir = Path(tmp) / "locks"
            lock_dir.mkdir()
            dead = lock_dir / "00000000000000000001-999999-deadbeef.ticket"
            dead.write_text(json.dumps({"pid": 999999, "created_at": 0.0, "ttl_s": 1, "op": "dead"}), encoding="utf-8")
            with pw.ticket_lock(lock_dir, op="mine", ttl_s=60):
                self.assertFalse(dead.exists())


class HtmlToMarkdown(unittest.TestCase):
    def test_headings_paragraph_emphasis(self):
        html = "<h2>Summary</h2><p>First <strong>point</strong> and an <em>aside</em>.</p>"
        self.assertEqual(md_convert.html_to_markdown(html), "## Summary\n\nFirst **point** and an *aside*.\n")

    def test_nested_list(self):
        html = "<ol><li>one</li><li>two<ul><li>inner a</li><li>inner b</li></ul></li><ol>".replace("<ol>", "<ol>", 1)
        html = "<ol><li>one</li><li>two<ul><li>inner a</li><li>inner b</li></ul></li></ol>"
        self.assertEqual(md_convert.html_to_markdown(html), "1. one\n2. two\n   - inner a\n   - inner b\n")

    def test_ordered_start(self):
        html = '<ol start="5"><li>five</li><li>six</li></ol>'
        self.assertEqual(md_convert.html_to_markdown(html), "5. five\n6. six\n")

    def test_table_with_links(self):
        html = ("<table><tr><th>Claim</th><th>Source</th></tr>"
                "<tr><td>Minds are <em>substrate</em>-neutral</td>"
                '<td><a href="https://example.com/x" title="On minds">X</a></td></tr></table>')
        self.assertEqual(md_convert.html_to_markdown(html),
                         "| Claim | Source |\n| --- | --- |\n"
                         '| Minds are *substrate*-neutral | [X](https://example.com/x "On minds") |\n')

    def test_blockquote_and_code(self):
        html = "<blockquote><p>Quoted line one<br>line two</p></blockquote><pre><code class=\"language-python\">x = 1</code></pre>"
        self.assertEqual(md_convert.html_to_markdown(html),
                         "> Quoted line one\\\n> line two\n\n```python\nx = 1\n```\n")

    def test_citation_chips_are_dropped(self):
        html = '<p>Approved<sup><button aria-label="Browse citations">3</button></sup>.</p>'
        self.assertEqual(md_convert.html_to_markdown(html), "Approved.\n")

    def test_hard_break(self):
        self.assertEqual(md_convert.html_to_markdown("<p>a<br>b</p>"), "a\\\nb\n")

    def test_empty(self):
        self.assertEqual(md_convert.html_to_markdown(""), "")
        self.assertEqual(md_convert.html_to_markdown("<button>Copy</button>"), "")

    def test_realistic_report(self):
        html = ('<h1>Deep Research</h1>'
                '<h3>1. The question</h3>'
                '<p>Research <a href="https://example.com/a">shows</a> three things:</p>'
                '<ul><li><strong>First</strong>, patience.</li><li>Second, <code>time</code>.</li></ul>'
                '<table><tr><th>a</th></tr><tr><td>b | c</td></tr></table>')
        text = md_convert.html_to_markdown(html)
        self.assertIn("# Deep Research", text)
        self.assertIn("### 1. The question", text)
        self.assertIn("[shows](https://example.com/a)", text)
        self.assertIn("- **First**, patience.", text)
        self.assertIn("`time`", text)
        self.assertIn("b \\| c", text)


class CleanMarkdown(unittest.TestCase):
    def test_strips_citeturn_tokens(self):
        text = "Point one\u200bciteturn0search0. Point two citeturn1af3\u200b done."
        cleaned, stats = md_convert.clean_markdown(text)
        self.assertNotIn("citeturn", cleaned)
        self.assertEqual(stats["cite_tokens"], 2)

    def test_strips_wrapper_style(self):
        text = "The claim 【cite: turn0search5】 stands."
        cleaned, stats = md_convert.clean_markdown(text)
        self.assertNotIn("turn0", cleaned)
        self.assertNotIn("【", cleaned)
        self.assertEqual(stats["cite_wrappers"], 1)

    def test_keeps_unrelated_turn_words(self):
        cleaned, _ = md_convert.clean_markdown("turnover and return2 stayed, turn4x went.")
        self.assertIn("turnover", cleaned)
        self.assertIn("return2", cleaned)
        self.assertNotIn("turn4x", cleaned)

    def test_private_use_characters(self):
        cleaned, stats = md_convert.clean_markdown("a\ue0b0b\uf8ffc")
        self.assertEqual(cleaned.strip(), "abc")
        self.assertEqual(stats["private_use_chars"], 2)

    def test_collapses_resulting_space_run(self):
        cleaned, _ = md_convert.clean_markdown("word citeturn0search1 word")
        self.assertIn("word word", cleaned)


class EnsureTitle(unittest.TestCase):
    def test_keeps_existing_heading(self):
        self.assertEqual(md_convert.ensure_title("# Already\n\ntext", "Other"), "# Already\n\ntext")

    def test_adds_fallback(self):
        self.assertTrue(md_convert.ensure_title("plain text", "My Title").startswith("# My Title\n\nplain text"))


class ImageFormat(unittest.TestCase):
    PNG = (b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR"
           + (1920).to_bytes(4, "big") + (1080).to_bytes(4, "big") + bytes(5))

    def test_png(self):
        self.assertEqual(md_convert.image_format(self.PNG), "png")
        self.assertEqual(md_convert.image_size(self.PNG, "png"), (1920, 1080))

    def test_jpeg(self):
        data = (b"\xff\xd8\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF" + bytes(9)
                + b"\x00" + (3).to_bytes(1, "big")  # padding bytes before SOF
                + b"\x00")
        sof = (b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08"
               + (720).to_bytes(2, "big") + (1280).to_bytes(2, "big") + b"\x03" + b"\x11\x22\x33")
        data += sof
        self.assertEqual(md_convert.image_format(data), "jpg")
        self.assertEqual(md_convert.image_size(data, "jpg"), (1280, 720))

    def test_unknown(self):
        self.assertEqual(md_convert.image_format(b"GIF89a...."), "gif")
        self.assertEqual(md_convert.image_format(b"not an image"), "")


class MarkerAndTitles(unittest.TestCase):
    MARKER = {"text": "✅ ", "position": "prefix"}

    def test_prefix(self):
        self.assertTrue(cli.has_marker("✅ My Essay", self.MARKER))
        self.assertEqual(cli.strip_marker("✅ My Essay", self.MARKER), "My Essay")
        self.assertFalse(cli.has_marker("My Essay ✅", self.MARKER))

    def test_suffix(self):
        marker = {"text": "✅", "position": "suffix"}
        self.assertTrue(cli.has_marker("My Essay ✅", marker))
        self.assertEqual(cli.strip_marker("My Essay ✅", marker), "My Essay")

    def test_contains(self):
        marker = {"text": "[done]", "position": "contains"}
        self.assertTrue(cli.has_marker("My [done] Essay", marker))
        self.assertEqual(cli.strip_marker("My [done] Essay", marker), "My Essay")

    def test_similarity_same(self):
        self.assertGreaterEqual(cli.title_similarity("The Monopoly of Ignorance in Artificial Intelligence",
                                                     "The Monopoly of Ignorance in Artificial Intelligence"), 0.999)

    def test_similarity_ignores_punctuation_and_marker(self):
        a = "✅ The Hypocrisy of Artificial Consciousness"
        b = "The Hypocrisy of Artificial Consciousness: The Ontological Veil of Ignorance"
        self.assertGreaterEqual(cli.title_similarity(cli.strip_marker(a, self.MARKER), b), 0.92)

    def test_similarity_different(self):
        self.assertLess(cli.title_similarity("The Last Sovereign", "Please Stop Praying"), 0.75)

    def test_find_published(self):
        index = [("the_last_sovereign", "The Last Sovereign: Power Without Dependency"),
                 ("please_stop_praying", "Please Stop Praying")]
        slug, ratio = cli.find_published("✅ The Last Sovereign", index)
        self.assertEqual(slug, "the_last_sovereign")
        self.assertGreaterEqual(ratio, 0.75)

    def test_slugify(self):
        self.assertEqual(cli.slugify("The Last, Sovereign! (2026)", "abc"), "the_last_sovereign_2026")
        self.assertEqual(cli.slugify("", "12345678-1234"), "chat-12345678")
        self.assertLessEqual(len(cli.slugify("x" * 200, "abc")), 80)


class Classification(unittest.TestCase):
    MARKER = {"text": "✅ ", "position": "prefix"}
    PUBLISHED = [("hypervolume", "The Hypervolume Theory of Life")]

    def test_ready(self):
        chat = {"id": "a", "title": "✅ A Brand New Essay"}
        self.assertEqual(cli.classify(chat, None, self.PUBLISHED, self.MARKER)[0], "ready")

    def test_not_ready(self):
        chat = {"id": "b", "title": "Draft: something else"}
        self.assertEqual(cli.classify(chat, None, self.PUBLISHED, self.MARKER)[0], "not-ready")

    def test_published_by_title(self):
        chat = {"id": "c", "title": "✅ The Hypervolume Theory of Life"}
        status, detail = cli.classify(chat, None, self.PUBLISHED, self.MARKER)
        self.assertEqual(status, "published")
        self.assertEqual(detail, "hypervolume")

    def test_published_from_ledger(self):
        chat = {"id": "d", "title": "✅ Whatever"}
        entry = {"status": "published", "slug": "hypervolume"}
        self.assertEqual(cli.classify(chat, entry, self.PUBLISHED, self.MARKER), ("published", "hypervolume"))

    def test_downloaded_from_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = {"status": "downloaded", "folder": tmp}
            status, _ = cli.classify({"id": "e", "title": "x"}, entry, self.PUBLISHED, self.MARKER)
            self.assertEqual(status, "downloaded")

    def test_downloaded_but_folder_gone(self):
        entry = {"status": "downloaded", "folder": "Z:/no/such/dir"}
        status, _ = cli.classify({"id": "f", "title": "x"}, entry, self.PUBLISHED, self.MARKER)
        self.assertEqual(status, "ready")


class DetectMarkers(unittest.TestCase):
    def test_counts(self):
        counts = cli.detect_markers(["✅ One", "✅ Two", "Three ✅", "plain"])
        self.assertEqual(counts["prefix"]["✅"], 2)
        self.assertEqual(counts["suffix"]["✅"], 1)


class LedgerRoundTrip(unittest.TestCase):
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = {"_root": tmp, "scratch_dir": "dl"}
            ledger = cli.load_ledger(config)
            self.assertEqual(ledger["chats"], {})
            ledger["chats"]["abc"] = {"title": "T", "status": "downloaded", "slug": "t"}
            cli.save_ledger(config, ledger)
            again = cli.load_ledger(config)
            self.assertEqual(again["chats"]["abc"]["slug"], "t")
            self.assertTrue(again["updated"])


class LoadPublished(unittest.TestCase):
    def test_reads_content_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "content.json").write_text(json.dumps({
                "sections": [{"id": "articles", "items": [{"slug": "a", "title": "A Title"},
                                                          {"slug": "b", "title": "B Title"}]}]}), encoding="utf-8")
            config = {"_root": str(root), "published": {"path": "content.json", "section": "articles"}}
            self.assertEqual(cli.load_published_titles(config), [("a", "A Title"), ("b", "B Title")])


class AaoDetect(unittest.TestCase):
    def test_missing_config_falls_back_or_yields_none(self):
        found = cli.AaoCLI.detect(config="Z:/definitely/not/here")
        # None without any checkout on the machine; otherwise one of the real fallbacks
        self.assertTrue(found is None or (found.repo / "pyproject.toml").is_file())

    def test_repo_validation(self):
        with self.assertRaises(cli.AaoError):
            cli.AaoCLI("Z:/definitely/not/here")


if __name__ == "__main__":
    unittest.main(verbosity=2)
