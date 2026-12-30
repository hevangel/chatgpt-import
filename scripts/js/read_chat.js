// One chat, read from top to end
// -> { ok, id, url, busy, msgs: [{ order, key, chars, head, headings, state, html }],
//      imgs: [{ order, key, src, alt, width, height, state }] }
// `html` is kept only for messages of at least `minHtmlChars` characters.
async page => {
  const cfg = __CFG__, core = await (__CORE__)(page, cfg);
  try {
    return JSON.stringify(await core.inTab(async tab => {
      try {
        await core.openChat(tab, cfg.id, core.sel.assistant);
      } catch (error) {
        return { ok: false, state: error.state, reason: "ChatGPT is not ready: " + error.state };
      }
      await core.wait(800);
      const data = await core.loadChat(tab, { minHtmlChars: cfg.minHtmlChars });
      return { ok: true, id: cfg.id, url: tab.url(), busy: await core.busy(tab), ...data };
    }));
  } catch (error) {
    return JSON.stringify(core.fail(error));
  }
}
