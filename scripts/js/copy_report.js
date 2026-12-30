// What the Copy button of the message with key `key` writes -> { ok, copied: [text, ...], button }
// `copied` is empty when no Copy button could be found: the caller then converts the
// message's HTML instead.
async page => {
  const cfg = __CFG__, core = await (__CORE__)(page, cfg);
  return JSON.stringify(await core.copyReport(cfg.id, cfg.key));
}
