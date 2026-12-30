// Diagnostics for one chat (for the day ChatGPT changes its page): screenshots in `dir`
// plus what the known selectors match -> { ok, state, url, title, counts, turns, images, ... }
async page => {
  const cfg = __CFG__, core = await (__CORE__)(page, cfg);
  return JSON.stringify(await core.probe(cfg.id, cfg.dir));
}
