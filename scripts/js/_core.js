async (page, cfg) => {
  // Selectors and their dates: references/chatgpt-dom.md. A repo may override any of them
  // through the config key "selectors" without editing this file.
  const sel = Object.assign({
    profileButton: "button[aria-label='Open profile menu']",
    railHome: "[data-app-navigation-rail] button[data-sidebar-destination='builtin:home']",
    modeMenu: "button[aria-label^='Switch mode, current mode: ']",
    modePrefix: "Switch mode, current mode: ",
    turn: "[data-talvt-turn-state]",
    turnState: "data-talvt-turn-state",
    user: "[data-user-message-bubble='true']",
    assistant: "[data-markdown-text-style='assistant-message']",
    busy: ["[data-talvt-turn-state]:not([data-talvt-turn-state='complete'])",
           "button[aria-label^='Stop']", "[data-testid='stop-button']"],
    imagePreview: "[data-testid='generated-image-preview']",
    dialog: "[role='dialog']",
    chatRow: "[data-sidebar-cycle-item]",
    projectRow: "[data-app-action-sidebar-project-row]"
  }, cfg.selectors || {});

  const ORIGIN = cfg.origin || "https://chatgpt.com";
  const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
  const wait = ms => page.waitForTimeout(ms);
  const fail = (reason, extra) => Object.assign(
    { ok: false, reason: String(reason && reason.message || reason).split("\n")[0] }, extra || {});
  const pathOf = url => url.replace(/^https?:\/\/[^/]+/, "").split(/[?#]/)[0];
  const LOGIN = /^\s*(log in|sign in|login|sign up|get started|continue with google|continue with microsoft account|continue with apple)\s*$/i;

  // ---- signed in, logged out, or behind a security check? (passive: never navigates or clicks)
  const sessionState = async tab => {
    const title = await tab.title().catch(() => "");
    if (/^just a moment/i.test(title || "")) return "cloudflare";
    if (/\/(auth|login|sign[-_]?in)(\/|$|\?)/i.test(pathOf(tab.url()))) return "logged-out";
    if (await tab.locator(sel.profileButton).first().isVisible().catch(() => false)) return "ok";
    if (await tab.getByRole("button", { name: LOGIN }).first().isVisible().catch(() => false)) return "logged-out";
    return "unknown";
  };

  // Every operation works in a tab of its own (the named tab hosts it) and closes it after,
  // so a browser shared with other tools keeps its own tabs.
  const inTab = async fn => {
    const tab = await page.context().newPage();
    try {
      await tab.setViewportSize({ width: 1366, height: 900 }).catch(() => {});  // narrow windows get the mobile layout
      return await fn(tab);
    } finally {
      await tab.close().catch(() => {});
    }
  };

  // Bring a tab to `url` and wait until the account is signed in AND `content` is on screen
  // (the conversation takes several seconds to render; the session alone is ready in ~1 s).
  // Returns null, or the session state / "content-timeout" that stopped it.
  const waitContent = async (tab, content, polls) => {
    for (let i = 0; i < (polls || 30); i++) {
      await wait(500);
      if (await tab.locator(content).first().isVisible().catch(() => false)) return true;
    }
    return false;
  };

  const ready = async (tab, url, content) => {
    if (!tab.url().startsWith(ORIGIN + "/") && tab.url() !== url) await tab.goto(url || ORIGIN + "/", { waitUntil: "domcontentloaded" });
    let state = "unknown";
    for (let i = 0; i < 30; i++) {
      await wait(500);
      state = await sessionState(tab);
      if (state === "ok" || state === "cloudflare") break;
      if (state === "logged-out") { if (i >= 3) break; continue; }
      if (content && await tab.locator(content).first().isVisible().catch(() => false)) return null;
    }
    if (state !== "ok") return state;
    if (content) return (await waitContent(tab, content, 30)) ? null : "content-timeout";
    return null;
  };

  const pageState = () => inTab(async tab => {
    await tab.goto(ORIGIN + "/", { waitUntil: "domcontentloaded" });
    let state = "unknown";
    for (let i = 0; i < 30; i++) {
      await wait(500);
      state = await sessionState(tab);
      if (state === "ok") break;
      if (state === "logged-out" && i >= 5) break;   // the account is restored while the page loads
      if (state === "cloudflare") break;
    }
    return { state, url: tab.url(), title: await tab.title().catch(() => "") };
  });

  // chatgpt.com shows ChatGPT or Codex in one page and remembers the last one shown; a chat
  // renders in either, so reading never switches modes — only probe reports which is shown.
  // (How the modes are told apart: references/chatgpt-dom.md.)
  const modeShown = async tab => {
    const home = tab.locator(sel.railHome).first();
    for (let i = 0; i < 20 && !await home.count() && !await tab.locator(sel.modeMenu).count(); i++) await wait(500);
    if (await home.count()) {
      // right after a load Home reads selected for about 3 s even in Codex: trust it once it has held for 4 s
      const shown = () => home.evaluate(e => e.hasAttribute("data-selected") || e.getAttribute("aria-current") === "page").catch(() => false);
      let last = await shown(), since = Date.now();
      for (const end = Date.now() + 20000; Date.now() < end && Date.now() - since < 4000;) {
        await wait(300);
        const now = await shown();
        if (now !== last) { last = now; since = Date.now(); }
      }
      return (await shown()) ? "chatgpt" : "codex";
    }
    const menu = tab.locator(sel.modeMenu).filter({ visible: true }).first();
    if (await menu.count()) {
      const label = (await menu.getAttribute("aria-label").catch(() => "")) || "";
      return label.slice(sel.modePrefix.length) === "ChatGPT" ? "chatgpt" : "codex";
    }
    return "unknown";
  };

  // Scroll every scrollable element (and the window) by most of a viewport. Returns how far the
  // one that moved most moved, which is 0 once the end is reached.
  const scrollBy = (tab, dir) => tab.evaluate(dir => {
    let moved = 0;
    for (const el of document.querySelectorAll("*")) {
      if (el.scrollHeight <= el.clientHeight + 40 || el.clientHeight < 150 || !el.getClientRects().length) continue;
      const oy = getComputedStyle(el).overflowY;
      if (oy === "visible" || oy === "hidden" || oy === "clip") continue;
      const step = Math.max(300, el.clientHeight * 0.8), before = el.scrollTop;
      el.scrollTop = dir < 0 ? Math.max(0, before - step) : Math.min(el.scrollHeight, before + step);
      moved = Math.max(moved, Math.abs(el.scrollTop - before));
    }
    const root = document.scrollingElement;
    if (root && root.scrollHeight > root.clientHeight + 40) {
      const before = root.scrollTop;
      root.scrollTop = dir < 0 ? Math.max(0, before - 300) : Math.min(root.scrollHeight, before + 300);
      moved = Math.max(moved, Math.abs(root.scrollTop - before));
    }
    return moved;
  }, dir);

  // A long chat renders only the turns near the viewport and loads earlier ones when it is
  // scrolled up. So: up until the history stops growing, then down from the top to the end.
  // `onDown` runs after every downward step and may return a truthy verdict to stop early.
  const walk = async (tab, onDown, steps) => {
    const max = steps || 80;
    // "still" = four polls in a row without movement, so a history request slower than one poll is not mistaken for the end
    for (let i = 0, still = 0; i < max; i++) {
      const moved = await scrollBy(tab, -1);
      await wait(450);
      still = moved < 2 ? still + 1 : 0;
      if (still >= 4) break;
    }
    for (let i = 0, still = 0; i < max; i++) {
      const moved = await scrollBy(tab, 1);
      await wait(450);
      still = moved < 2 ? still + 1 : 0;
      const verdict = onDown ? await onDown() : null;
      if (verdict) return verdict;
      if (still >= 4) break;
    }
    return null;
  };

  // Keep every assistant message and generated image the downward pass meets, in the order met.
  // A message is identified by its length and its first and last characters; an image by its URL.
  const snap = (tab, opts) => tab.evaluate(a => {
    const r = a.r, o = a.o;
    const S = window.__cgptImport || (window.__cgptImport = { msgs: [], imgs: [] });
    const has = (list, key) => list.some(x => x.key === key);
    for (const el of document.querySelectorAll(r.assistant)) {
      const text = el.innerText || "";
      if (!text.trim()) continue;
      const key = text.length + ":" + text.slice(0, 60) + ":" + text.slice(-30);
      if (has(S.msgs, key)) continue;
      const turn = el.closest(r.turn);
      S.msgs.push({ order: S.msgs.length, key, chars: text.length, head: text.slice(0, 200),
        headings: el.querySelectorAll("h1,h2,h3,h4,h5,h6").length,
        state: turn ? turn.getAttribute(r.turnState) : null,
        html: text.length >= o.minHtmlChars ? el.innerHTML : "" });
    }
    for (const el of document.querySelectorAll(r.imagePreview)) {
      const img = el.tagName === "IMG" ? el : el.querySelector("img");
      const src = (img && (img.currentSrc || img.getAttribute("src"))) || el.getAttribute("src") || "";
      const key = src || "img#" + S.imgs.length;
      if (has(S.imgs, key)) continue;
      const turn = el.closest(r.turn);
      S.imgs.push({ order: S.imgs.length, key, src, alt: el.getAttribute("alt") || (img && img.getAttribute("alt")) || "",
        width: img ? img.naturalWidth : 0, height: img ? img.naturalHeight : 0,
        state: turn ? turn.getAttribute(r.turnState) : null });
    }
    return S;
  }, { r: sel, o: opts || { minHtmlChars: 0 } });

  const loadChat = async (tab, opts) => {
    await walk(tab, null);
    return tab.evaluate(() => {
      const S = window.__cgptImport || { msgs: [], imgs: [] };
      return { msgs: S.msgs, imgs: S.imgs };
    });
  };

  const busy = async tab => {
    for (const s of [].concat(sel.busy || [])) if (await tab.locator(s).first().isVisible().catch(() => false)) return true;
    return false;
  };

  const openChat = async (tab, id, content) => {
    const why = await ready(tab, ORIGIN + "/c/" + id, null);
    if (why) throw Object.assign(new Error(why), { state: why });
    // Be patient: a Deep Research chat can take tens of seconds to render, and reloads
    // while the load is in flight keep failing (verified 2026-12-30). Wait for the content,
    // press the "Could not load this ChatGPT conversation" card's Try again whenever it
    // shows, and only reload once as a last resort.
    const there = () => tab.locator(content).first().isVisible().catch(() => false);
    const errCard = () => tab.getByText("Could not load this ChatGPT conversation").first().isVisible().catch(() => false);
    const pressTryAgain = async () => {
      if (await errCard()) await tab.getByText("Try again", { exact: true }).first().click({ timeout: 3000 }).catch(() => {});
    };
    for (let i = 0; i < 90 && !await there(); i++) {
      await wait(500);
      await pressTryAgain();
    }
    if (!await there()) {           // last resort: one reload, patient again
      await tab.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      for (let i = 0; i < 60 && !await there(); i++) {
        await wait(500);
        await pressTryAgain();
      }
    }
    if (!await there()) throw Object.assign(new Error("content-timeout"), { state: "content-timeout" });
    await wait(800);
  };

  // During the downward pass, tag the message whose key is `key`, or the image with position
  // `order` among the images met, and stop there.
  const finder = (tab, what, wanted, attr) => () => tab.evaluate(a => {
    const r = a.r, q = a.q;
    const S = window.__cgptImport || (window.__cgptImport = { msgs: [], imgs: [] });
    const has = (list, key) => list.some(x => x.key === key);
    if (q.what === "msg") {
      for (const el of document.querySelectorAll(r.assistant)) {
        const text = el.innerText || "";
        const key = text.length + ":" + text.slice(0, 60) + ":" + text.slice(-30);
        if (!text.trim() || has(S.msgs, key)) continue;
        S.msgs.push({ key });
        if (key === q.wanted) { el.setAttribute(q.attr, "1"); return { done: true }; }
      }
    } else {
      for (const el of document.querySelectorAll(r.imagePreview)) {
        const img = el.tagName === "IMG" ? el : el.querySelector("img");
        const key = (img && (img.currentSrc || img.getAttribute("src"))) || el.getAttribute("src") || "img#" + S.imgs.length;
        if (has(S.imgs, key)) continue;
        const order = S.imgs.length;
        S.imgs.push({ key });
        if (order === q.wanted) { el.setAttribute(q.attr, "1"); return { done: true }; }
      }
    }
    return null;
  }, { r: sel, q: { what, wanted, attr } });

  // What the message's Copy button writes, captured in the page: the clipboard writers are
  // wrapped first, so neither a focused window nor the OS clipboard is needed.
  const copyReport = (id, key) => inTab(async tab => {
    let stage = "open the chat";
    try {
      await openChat(tab, id, sel.assistant);
      stage = "find the message";
      const verdict = await walk(tab, finder(tab, "msg", key, "data-cgpt-import-target"));
      if (!verdict) return fail("the message is no longer in this chat");
      stage = "arm the clipboard";
      await tab.evaluate(() => {
        const S = window.__cgptCopy = { text: [], html: [] };
        const keep = (t, h) => { if (t && String(t).trim()) S.text.push(String(t)); if (h) S.html.push(String(h).slice(0, 400000)); };
        const clip = navigator.clipboard;
        if (clip && clip.writeText) {
          const writeText = clip.writeText.bind(clip);
          clip.writeText = t => { keep(t); return writeText(t).catch(() => {}); };
        }
        if (clip && clip.write) {
          const write = clip.write.bind(clip);
          clip.write = async items => {
            try { for (const item of items || []) if (item && item.getText) keep(await item.getText()); } catch (e) {}
            return write(items).catch(() => {});
          };
        }
        document.addEventListener("copy", e => {
          try { const data = e.clipboardData; if (data) keep(data.getData("text/plain"), data.getData("text/html")); } catch (err) {}
        });
      });
      stage = "find the Copy button";
      const message = tab.locator(sel.assistant + "[data-cgpt-import-target]").first();
      await message.scrollIntoViewIfNeeded({ timeout: 3000 }).catch(() => {});
      await message.hover({ timeout: 5000 }).catch(() => {});
      await wait(400);
      const button = await tab.evaluate(r => {
        const msg = document.querySelector(r.assistant + "[data-cgpt-import-target]");
        if (!msg) return null;
        const rect = msg.getBoundingClientRect();
        const isCopy = b => /copy/i.test(b.getAttribute("data-testid") || "") || /^copy(\s|$)/i.test(b.getAttribute("aria-label") || "");
        const pick = scope => {
          let best = null, distance = Infinity;
          for (const b of scope.querySelectorAll("button")) {
            if (!isCopy(b) || !b.getClientRects().length) continue;
            const top = b.getBoundingClientRect().top;
            const d = top >= rect.bottom - 24 ? top - rect.bottom : 1e6 + rect.top - top;   // below the message first
            if (d < distance) { distance = d; best = b; }
          }
          return best;
        };
        const turn = msg.closest(r.turn);
        const found = (turn && pick(turn)) || pick(document);
        if (found) found.setAttribute("data-cgpt-import-copy", "1");
        return found ? { testid: found.getAttribute("data-testid"), label: found.getAttribute("aria-label") } : null;
      }, sel);
      if (!button) return { ok: true, copied: [], button: null };
      stage = "click Copy";
      await tab.locator("button[data-cgpt-import-copy]").first().click({ timeout: 5000, force: true });
      await wait(1200);
      const captured = await tab.evaluate(() => window.__cgptCopy || { text: [], html: [] });
      return { ok: true, copied: captured.text, button };
    } catch (error) {
      return fail(stage + ": " + (error && error.message || error), error && error.state ? { state: error.state } : null);
    }
  });

  // Save generated image number `order` (0-based, in the order met from the top) as `dest`,
  // an absolute path: through the image dialog's Download button, else by fetching the picture.
  const downloadImage = (id, order, dest) => inTab(async tab => {
    let stage = "open the chat";
    try {
      await openChat(tab, id, sel.imagePreview);
      stage = "find the image";
      const verdict = await walk(tab, finder(tab, "img", order, "data-cgpt-import-target"));
      if (!verdict) return fail("image " + order + " is no longer in this chat");
      stage = "open the image";
      await tab.locator(sel.imagePreview + "[data-cgpt-import-target]").first().click({ timeout: 15000 });
      stage = "download the image";
      const dialog = tab.locator(sel.dialog).last();
      await dialog.waitFor({ timeout: 15000 });
      const download = dialog.getByRole("button", { name: /^download$/i }).first();
      if (await download.isVisible().catch(() => false)) {
        const [file] = await Promise.all([tab.waitForEvent("download", { timeout: 60000 }), download.click()]);
        const suggested = file.suggestedFilename();
        await file.saveAs(dest);
        return { ok: true, path: dest, suggested, how: "download-button" };
      }
      stage = "fetch the image";
      const src = await dialog.locator("img").evaluateAll(imgs => imgs
        .map(i => ({ src: i.currentSrc || i.getAttribute("src") || "", area: i.naturalWidth * i.naturalHeight }))
        .sort((a, b) => b.area - a.area).map(i => i.src)[0] || "");
      if (!src) return fail("the image dialog has neither a Download button nor a picture");
      const response = await tab.request.get(src);
      if (!response.ok()) return fail("the image request returned HTTP " + response.status());
      const body = await response.body();
      if (body.length > 40 * 1024 * 1024) return fail("the image is larger than 40 MB");
      return { ok: true, base64: body.toString("base64"), suggested: "", how: "fetch" };
    } catch (error) {
      return fail(stage + ": " + (error && error.message || error), error && error.state ? { state: error.state } : null);
    }
  });

  // Diagnostics for one chat, for the day ChatGPT changes its page: what the known selectors
  // match, what sits around the messages, and two screenshots.
  const probe = (id, dir) => inTab(async tab => {
    let stage = "open the chat";
    try {
      const state = await sessionState(tab);
      await tab.goto(ORIGIN + "/c/" + id, { waitUntil: "domcontentloaded" });
      stage = "wait for the chat";
      for (let i = 0; i < 30; i++) { await wait(500); if (await tab.locator(sel.assistant).first().isVisible().catch(() => false)) break; }
      await wait(1500);
      await tab.screenshot({ path: dir + "/01-opened.png" });
      await walk(tab, null);
      await tab.screenshot({ path: dir + "/02-end.png" });
      stage = "read the structure";
      const info = await tab.evaluate(r => {
        const count = s => document.querySelectorAll(s).length;
        const attrs = el => ({ tag: el.tagName.toLowerCase(), testid: el.getAttribute("data-testid"), label: el.getAttribute("aria-label"), cls: (el.getAttribute("class") || "").slice(0, 80) });
        const turns = [...document.querySelectorAll(r.turn)].map(t => ({
          state: t.getAttribute(r.turnState),
          chars: (t.innerText || "").length,
          user: t.querySelectorAll(r.user).length,
          assistant: t.querySelectorAll(r.assistant).length,
          images: t.querySelectorAll(r.imagePreview).length,
          buttons: [...t.querySelectorAll("button")].slice(0, 12).map(attrs) }));
        const images = [...document.querySelectorAll("img")].filter(i => i.naturalWidth > 200)
          .map(i => ({ ...attrs(i), alt: i.getAttribute("alt"), width: i.naturalWidth, height: i.naturalHeight, src: (i.currentSrc || "").slice(0, 90) }));
        const copyButtons = [...document.querySelectorAll("button")].filter(b => /copy/i.test((b.getAttribute("data-testid") || "") + (b.getAttribute("aria-label") || ""))).map(attrs);
        const scrollers = [...document.querySelectorAll("*")].filter(el => el.scrollHeight > el.clientHeight + 40 && el.clientHeight > 150 && el.getClientRects().length && !/^(visible|hidden|clip)$/.test(getComputedStyle(el).overflowY))
          .map(attrs);
        return { counts: Object.fromEntries(["turn", "user", "assistant", "imagePreview", "chatRow", "projectRow"].map(k => [k, count(r[k])])), profileButton: count(r.profileButton),
                 turns, images, copyButtons, scrollers, textStart: (document.body.innerText || "").slice(0, 1500) };
      }, sel);
      const mode = await modeShown(tab);
      return { ok: true, state, mode, url: tab.url(), title: await tab.title(), ...info };
    } catch (error) {
      return fail(stage + ": " + (error && error.message || error));
    }
  });

  return { sel, ORIGIN, UUID, wait, fail, pathOf, sessionState, inTab, ready, pageState, modeShown,
    walk, snap, loadChat, busy, openChat, copyReport, downloadImage, probe };
}
