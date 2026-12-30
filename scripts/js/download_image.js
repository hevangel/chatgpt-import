// Save generated image number `order` of a chat as `dest` (an absolute path)
// -> { ok, path, suggested, how: "download-button" } or { ok, base64, how: "fetch" }
async page => {
  const cfg = __CFG__, core = await (__CORE__)(page, cfg);
  return JSON.stringify(await core.downloadImage(cfg.id, cfg.order, cfg.dest));
}
