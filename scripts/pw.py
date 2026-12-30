# -*- coding: utf-8 -*-
"""Drive a browser through the global playwright-cli (the npm package @playwright/cli).

Reusable on its own: name a session and give it a profile directory, and it opens, drives
and closes a Chrome that keeps its login between runs. Page work is written as JavaScript
functions (``async page => {...}``) that return JSON; ``run_code()`` sends one with
``run-code --filename`` and hands its result back as a Python value.

Two conveniences beyond plain playwright-cli, both ported from the any-agent-orchestrator
driver (src/orchestrator/web.py) where they are in production use:

- **Named tabs**: the browser may be shared by several tools; ``run_code(tab_name=...)``
  runs the function in a tab of its own (found by ``window.name`` or its CDP target id,
  opened in the background when missing), so the shared browser's active tab is never
  touched and other tools' tabs are left alone.
- **Cross-process ticket lock**: ``lock_dir`` points at a FIFO ticket queue (the same file
  format any-agent-orchestrator uses under ~/.aao/browser-locks/<login>), so two processes
  driving the same browser serialize their UI actions instead of interleaving them.

    cli = PlaywrightCLI("aao-web-chatgpt", "~/.aao/browser-profiles/chatgpt",
                        lock_dir="~/.aao/browser-locks")
    cli.open("https://chatgpt.com/")
    result = cli.run_code('async page => JSON.stringify({ title: await page.title() })',
                          tab_name="chatgpt-import")
    cli.close()

Requirements: Python 3.9+ (standard library only) and ``playwright-cli`` on PATH
(``npm install -g @playwright/cli``). Windows is handled: npm installs the command as a
.cmd shim, which ``subprocess`` resolves through ``shutil.which`` without a shell.
"""

from __future__ import annotations

import contextvars
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class PlaywrightError(RuntimeError):
    """A playwright-cli command failed, or returned something that is not JSON."""


def parse_result(out: str):
    """The value a page function returned. Functions return a JSON string (or an object);
    some results arrive as a JSON string inside a JSON string, so strings are unwrapped."""
    text = (out or "").strip()
    if not text:
        raise PlaywrightError("playwright-cli returned nothing")
    for _ in range(3):
        try:
            data = json.loads(text)
        except ValueError:
            break
        if not isinstance(data, str):
            return data
        text = data.strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                continue
    return {"raw": text[-2000:]}


def parse_sessions(out: str) -> dict:
    """Sessions as ``playwright-cli list`` prints them: {name: status}."""
    sessions, current = {}, None
    for line in (out or "").splitlines():
        name = re.match(r"^\s*-\s+(\S+):\s*$", line)
        if name:
            current = name.group(1)
            sessions.setdefault(current, "unknown")
            continue
        status = re.match(r"^\s*-\s+status:\s*(\S+)\s*$", line)
        if status and current:
            sessions[current] = status.group(1)
    return sessions


def _pid_alive(pid):
    """Is a process with this pid running? (a denied probe means it exists under another
    privilege level, which still counts as alive)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.GetLastError() == 5   # ERROR_ACCESS_DENIED
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True


@contextmanager
def ticket_lock(lock_dir, op="run", *, wait_timeout_s=600, ttl_s=180, tab=None):
    """A FIFO ticket queue shared with any-agent-orchestrator's browser_lock: ticket files
    named <time>-<pid>-<uuid>.ticket, the queue head holds the browser, a dead or stale
    head is evicted. Re-entrant per thread."""
    lock_dir = Path(os.path.expanduser(str(lock_dir)))
    lock_dir.mkdir(parents=True, exist_ok=True)
    depths = ticket_lock.depths
    if depths.get(str(lock_dir), 0) > 0:
        depths[str(lock_dir)] += 1
        try:
            yield
        finally:
            depths[str(lock_dir)] -= 1
        return
    ticket = lock_dir / f"{time.time_ns():020d}-{os.getpid()}-{uuid.uuid4().hex[:8]}.ticket"
    payload = json.dumps({"pid": os.getpid(), "created_at": time.time(), "ttl_s": float(ttl_s),
                          "op": op, "tab": tab})
    ticket.write_text(payload, encoding="utf-8")
    deadline = time.time() + wait_timeout_s
    acquired = False
    try:
        while True:
            tickets = sorted(lock_dir.glob("*.ticket"), key=lambda p: p.name)
            if not tickets or tickets[0].name == ticket.name:
                acquired = True
                break
            head = tickets[0]
            evicted = False
            try:
                info = json.loads(head.read_text(encoding="utf-8"))
                created = float(info.get("created_at", 0))
                head_ttl = float(info.get("ttl_s", ttl_s))
                if not _pid_alive(info.get("pid")) or (time.time() - created) > head_ttl:
                    head.unlink(missing_ok=True)
                    evicted = True
            except FileNotFoundError:
                evicted = True
            except (ValueError, OSError):
                evicted = time.time() - head.stat().st_mtime > 5
            if evicted:
                continue
            if time.time() >= deadline:
                raise PlaywrightError(f"timed out waiting for the browser queue in {lock_dir} ({op})")
            time.sleep(0.08)
        depths[str(lock_dir)] = 1
        try:
            yield
        finally:
            depths[str(lock_dir)] = 0
    finally:
        if acquired or ticket.exists():
            ticket.unlink(missing_ok=True)


ticket_lock.depths = {}

# ---- named-tab plumbing (ported from any-agent-orchestrator src/orchestrator/web.py)
# Open a background tab over CDP: ctx.newPage() would raise the window and change the
# active tab; a CDP createTarget with background=True does neither. Falls back to newPage().
_QUIET_TAB_JS = r"""async (page, strict = false) => {
  const ctx = page.context();
  try {
    const cdp = await ctx.newCDPSession(page);
    const { targetInfo } = await cdp.send('Target.getTargetInfo');
    const mark = 'about:blank#aao-quiet-' + Date.now() + '-' + Math.random().toString(36).slice(2);
    await cdp.send('Target.createTarget', { url: mark, background: true, browserContextId: targetInfo.browserContextId });
    await cdp.detach().catch(() => {});
    for (let i = 0; i < 50; i++) {
      const tab = ctx.pages().find(p => p.url() === mark);
      if (tab) return tab;
      await page.waitForTimeout(100);
    }
  } catch {}
  if (strict) throw new Error("Chrome could not open a background tab");
  return await ctx.newPage();
}"""

_TAB_WRAPPER_JS = r"""async rootPage => {
  const __tab = __TAB_CFG__;
  const ctx = rootPage.context();
  const targetIdOf = async p => {
    try {
      const cdp = await ctx.newCDPSession(p);
      try {
        const { targetInfo } = await cdp.send('Target.getTargetInfo');
        return targetInfo?.targetId || null;
      } finally { await cdp.detach().catch(() => {}); }
    } catch { return null; }
  };
  const quietOpen = __QUIET_TAB__;
  const pages = ctx.pages().filter(p => !p.isClosed());
  let target = null;
  if (__tab.targetId) {
    for (const p of pages) {
      if (await targetIdOf(p) === __tab.targetId) { target = p; break; }
    }
  }
  if (!target) {
    for (const p of pages) {
      const name = await p.evaluate(() => window.name).catch(() => '');
      if (name === __tab.tabId) { target = p; break; }
    }
  }
  if (!target) {
    target = __tab.focus ? await ctx.newPage() : await quietOpen(rootPage);
    await target.evaluate(id => { window.name = id; }, __tab.tabId).catch(() => {});
  } else if (__tab.focus) {
    await target.bringToFront().catch(() => {});
  }
  let res;
  try {
    res = await (__USER_SCRIPT__)(target);
  } finally {
    if (target && !target.isClosed()) {
      await target.evaluate(id => { window.name = id; }, __tab.tabId).catch(() => {});
    }
  }
  const finalTargetId = (target && !target.isClosed()) ? await targetIdOf(target) : null;
  return JSON.stringify({ __tab_envelope__: true, targetId: finalTargetId, result: res });
}"""


class PlaywrightCLI:
    def __init__(self, session, profile_dir, *, channel="chrome", headed=True, state_dir=None,
                 lock_dir=None, exe="playwright-cli"):
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", session or ""):
            raise ValueError(f"invalid session name {session!r}: use 1-64 characters from A-Z a-z 0-9 _ - .")
        self.session = session
        self.profile_dir = Path(os.path.expanduser(str(profile_dir)))
        self.channel = channel
        self.headed = headed
        self.exe = exe
        self.lock_dir = os.path.expanduser(str(lock_dir)) if lock_dir else None
        # playwright-cli writes its snapshots and logs into the working directory: keep them
        # in one fixed place, out of any repo (the daemon is found through its session name).
        default_state = Path.home() / ".cache" / "playwright-cli-sessions"
        self.state_dir = Path(os.path.expanduser(str(state_dir or default_state)))
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._tab_target = None       # the CDP target id of our named tab, once known
        self._tab_name = contextvars.ContextVar("pw_tab_name", default=None)

    # ---- process plumbing
    def _run(self, args, timeout):
        exe = shutil.which(self.exe)
        if not exe:
            return False, "", f"{self.exe} is not on PATH (npm install -g @playwright/cli)"
        try:
            done = subprocess.run([exe, f"-s={self.session}", *args], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout,
                                  stdin=subprocess.DEVNULL, cwd=str(self.state_dir))
        except subprocess.TimeoutExpired:
            return False, "", f"playwright-cli timed out after {timeout}s ({' '.join(args[:2])})"
        except OSError as exc:
            return False, "", str(exc)
        out, err = done.stdout or "", done.stderr or ""
        if done.returncode != 0:
            return False, out, (err.strip() or out.strip())[-600:]
        return True, out, ""

    def _locked(self, op, ttl_s, fn):
        if not self.lock_dir:
            return fn()
        with ticket_lock(self.lock_dir, op=op, ttl_s=ttl_s, tab=self._tab_name.get()):
            return fn()

    # ---- sessions
    def sessions(self) -> dict:
        ok, out, err = self._run(["list"], timeout=30)
        if not ok:
            raise PlaywrightError(err)
        return parse_sessions(out)

    def is_open(self) -> bool:
        return self.sessions().get(self.session) == "open"

    def open(self, url) -> str:
        """Open the session's browser, or reuse it when it is already open."""
        def do():
            if self.is_open():
                return "reused"
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            args = ["open", "--persistent", "--profile", str(self.profile_dir)]
            if self.channel:
                args += ["--browser", self.channel]
            if self.headed:
                args.append("--headed")
            ok, out, err = self._run([*args, url], timeout=120)
            if not ok:
                raise PlaywrightError(f"could not open the browser: {err}")
            return "opened"
        return self._locked("open", 150, do)

    def close(self):
        def do():
            if self.is_open():
                ok, _, err = self._run(["close"], timeout=60)
                if not ok:
                    raise PlaywrightError(err)
        self._locked("close", 60, do)

    # ---- page code
    def run_code(self, script: str, timeout=120, tab_name=None):
        """Run an ``async page => {...}`` function and return what it returned.

        With ``tab_name`` the function runs in that named tab of the browser (created
        quietly in the background when missing) instead of the active tab, and later calls
        with the same name reuse the tab. The timeout bounds this call only."""
        def do():
            return self._run_code(script, timeout, tab_name)
        return self._locked("script", max(timeout + 30, 120), do)

    def _run_code(self, script, timeout, tab_name):
        name = tab_name or self._tab_name.get()
        if name:
            cfg = json.dumps({"tabId": name, "targetId": self._tab_target, "focus": False})
            wrapper = (_TAB_WRAPPER_JS
                       .replace("__TAB_CFG__", cfg, 1)
                       .replace("__QUIET_TAB__", _QUIET_TAB_JS, 1)
                       .replace("__USER_SCRIPT__", script, 1))
        else:
            wrapper = script
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8",
                                         newline="\n", dir=str(self.state_dir)) as handle:
            handle.write(wrapper)
            path = handle.name
        try:
            ok, out, err = self._run(["run-code", "--filename", path, "--raw"], timeout=timeout)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if not ok:
            raise PlaywrightError(err)
        data = parse_result(out)
        if name and isinstance(data, dict) and data.get("__tab_envelope__"):
            self._tab_target = data.get("targetId") or self._tab_target
            inner = data.get("result")
            return parse_result(inner) if isinstance(inner, str) else inner
        return data

    def screenshot(self, path, timeout=60):
        target = Path(path).resolve().as_posix()
        def do():
            ok, _, err = self._run(["screenshot", f"--filename={target}"], timeout=timeout)
            if not ok:
                raise PlaywrightError(err)
        self._locked("screenshot", 90, do)
        return target

    @contextmanager
    def tab(self, name):
        """Route every run_code inside the block to the named tab."""
        token = self._tab_name.set(name)
        try:
            yield
        finally:
            self._tab_name.reset(token)
