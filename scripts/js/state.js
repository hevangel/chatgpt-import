// Is the browser signed in to the site? -> { state: "ok" | "logged-out" | "cloudflare" | "unknown", url, title }
async page => {
  const cfg = __CFG__, core = await (__CORE__)(page, cfg);
  try {
    return JSON.stringify(await core.pageState());
  } catch (error) {
    return JSON.stringify(core.fail(error));
  }
}
