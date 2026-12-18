"""Playwright runtime for Teams Live (personal account web client).

Unofficial automation of the logged-in web client at teams.live.com:
the user signs in interactively in a headed browser (the script never
sees credentials), the Chromium profile persists locally, a
MutationObserver bridges new chat messages to a Python callback, and
replies are typed into the compose box.

Selectors are configuration points: Teams Live is a React SPA whose DOM
changes without notice, so expect to adjust them in DevTools over time.
The profile directory contains session cookies and must be treated as
credential material: keep it local, outside repositories, mode 0700.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from .teams_live import DomMessage
from .teams_live_watcher import ChatListItem

TEAMS_LIVE_URL = "https://teams.live.com/v2/"
DEFAULT_PROFILE_DIR = Path.home() / ".local" / "state" / "rag-obsidian" / "teams-live-profile"

SHELL_SELECTOR = "[data-testid='app-shell'], [data-tid='app-shell'], div[role='main']"
COMPOSE_SELECTOR = "[contenteditable='true'][role='textbox'], div[contenteditable='true']"
SEARCH_SELECTOR = "input[type='search'], [role='searchbox']"
HEADER_SELECTOR = "[data-testid*='chat-header'], [data-tid*='chat-header']"
COMPOSE_NAME_RE = re.compile(r"(type a message|escribe|mensaje|message)", re.IGNORECASE)

LISTENER_JS = r"""
() => {
  if (window.__ragObserver) window.__ragObserver.disconnect();
  const seen = new Set();
  let timer = null;
  const meBtn = document.querySelector('[data-testid="profile"], button[aria-label*="account" i], button[aria-label*="cuenta" i], [role="button"][aria-label*="profile" i]');
  window.__ragMeName = meBtn ? (meBtn.getAttribute('aria-label') || '') : '';
  const senderOf = (node) => {
    // Real Teams Live markup (observed in PoC): author name element.
    const authorEl = node.querySelector('[data-tid="message-author-name"]');
    if (authorEl && authorEl.textContent.trim()) return authorEl.textContent.trim();
    const host = node.closest('[data-author],[data-sender],[data-author-name],[data-sender-name]') || node;
    const fromDataset = host && host.dataset && (host.dataset.author || host.dataset.sender || host.dataset.authorName || host.dataset.senderName);
    if (fromDataset) return fromDataset;
    const labelled = node.closest('[aria-label]');
    return labelled ? (labelled.getAttribute('aria-label') || '') : '';
  };
  const textOf = (node, sender) => {
    // Body lives in the content-<mid> element referenced by aria-labelledby.
    const contentEl = node.querySelector('[id^="content-"]');
    const contentText = contentEl ? (contentEl.innerText || contentEl.textContent || '').trim() : '';
    if (contentText && contentText.length <= 2000) return contentText;
    const lines = (node.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    if (sender) {
      const idx = lines.indexOf(sender);
      if (idx >= 0) return lines.slice(idx + 1).join('\n').trim();
    }
    return lines.join('\n').trim();
  };
  const normName = (s) => (s || '').toLowerCase().replace(/[^a-z\u00c0-\u017f0-9 ]/g, ' ').replace(/\s+/g, ' ').trim();
  const hasMyMessageClass = (el) => (el.className ? String(el.className) : '').split(/\s+/)
    .some(t => t === 'fui-ChatMyMessage' || t.startsWith('fui-ChatMyMessage__'));
  const ownOf = (node) => {
    // Structural markers only trusted for privilege decisions. Real Teams
    // Live markup: own messages render a fui-ChatMyMessage subtree.
    if (hasMyMessageClass(node) || [...node.querySelectorAll('*')].some(hasMyMessageClass)) {
      return {is_own: true, own_source: 'structural'};
    }
    let el = node;
    for (let i = 0; i < 5 && el; i++) {
      const d = el.dataset || {};
      if (d.isOwn === 'true' || d.self === 'true' || d.me === 'true') return {is_own: true, own_source: 'structural'};
      const cls = el.className ? String(el.className) : '';
      if (/(^|\s)(own|self|outgoing|message-out)(\s|$)/.test(cls)) return {is_own: true, own_source: 'structural'};
      el = el.parentElement;
    }
    // Display-name similarity is NOT proof of ownership: it may only
    // suppress loops (is_own for ignoring), never authorize /aprende.
    // Exact normalized equality only — no substring matching.
    const me = normName(window.__ragMeName || '');
    const sender = normName(senderOf(node));
    if (me && sender && me === sender) return {is_own: true, own_source: 'name'};
    return {is_own: false, own_source: 'none'};
  };
  const collect = (mutations) => {
    const batch = [];
    for (const mutation of mutations) {
      for (const node of mutation.addedNodes) {
        if (!(node instanceof Element)) continue;
        if (node.closest('[contenteditable="true"]')) continue;
        // Expand added wrappers to individual message items so one batch
        // containing both own and others' messages cannot mix provenance.
        const itemNodes = node.querySelectorAll('[data-tid="chat-pane-item"]');
        const targets = itemNodes.length ? [...itemNodes] : [node];
        for (const target of targets) {
          const sender = senderOf(target);
          const text = textOf(target, sender);
          if (!text || text.length > 2000) continue;
          const midEl = target.querySelector('[data-mid]');
          const id = (midEl && midEl.getAttribute('data-mid')) || (target.dataset && target.dataset.mid) || target.id || '';
          const key = id || text;
          if (seen.has(key)) continue;
          seen.add(key);
          const own = ownOf(target);
          batch.push({sender: sender, text: text, message_id: id || null, is_own: own.is_own, own_source: own.own_source});
        }
      }
    }
    if (batch.length) {
      clearTimeout(timer);
      timer = setTimeout(() => {
        for (const item of batch) {
          try { window.ragOnTeamsMessage(item); } catch (e) { /* page-side handler errors are the caller's problem to surface */ }
        }
      }, 300);
    }
  };
  const target = document.querySelector('[data-testid="message-list"]') || document.body;
  window.__ragObserver = new MutationObserver(collect);
  window.__ragObserver.observe(target, {childList: true, subtree: true});
}
"""


def validate_profile_dir(profile_dir: Path, allow_in_repo: bool = False) -> Path:
    """Resolve a profile dir and refuse in-repository locations by default.

    A browser profile is credential material; keeping it inside the repo
    risks committing session cookies. Returns the resolved path.
    """
    resolved = Path(profile_dir).expanduser().resolve()
    if not allow_in_repo:
        cwd = Path.cwd().resolve()
        if resolved == cwd or cwd in resolved.parents:
            raise ValueError(
                f"el perfil {resolved} está dentro del repositorio; "
                "usa una ruta fuera del repo o --allow-profile-in-repo"
            )
    return resolved


class TeamsLiveBrowser:
    """Thin Playwright wrapper around one logged-in Teams Live page."""

    def __init__(self, profile_dir: Path | None = None, headless: bool = False):
        self.profile_dir = Path(profile_dir) if profile_dir else DEFAULT_PROFILE_DIR
        self.headless = headless
        self._playwright = None
        self._context = None
        self._page = None

    @property
    def page(self):
        return self._page

    async def launch(self):
        if self._page is not None:
            return self._page
        from playwright.async_api import async_playwright

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        for candidate in (self.profile_dir, self.profile_dir.parent):
            try:
                candidate.chmod(0o700)
            except OSError as exc:
                print(f"AVISO: no pude aplicar permisos 0700 a {candidate}: {exc}")
        self._playwright = await async_playwright().start()
        self._context = await self._playwright.chromium.launch_persistent_context(
            str(self.profile_dir),
            headless=self.headless,
        )
        self._page = self._context.pages[0] if self._context.pages else await self._context.new_page()
        await self._page.goto(TEAMS_LIVE_URL, wait_until="domcontentloaded", timeout=60_000)
        return self._page

    async def wait_for_login(self, timeout_seconds: int = 300) -> bool:
        """Poll until the Teams shell is visible and we left the login flow."""
        if self._page is None:
            return False
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            url = self._page.url or ""
            if "login.microsoftonline.com" not in url and "login.live.com" not in url:
                # Teams Live's shell markup varies; accept any strong signal
                # of the logged-in app (shell, search box, or chat list).
                for selector in (
                    SHELL_SELECTOR,
                    SEARCH_SELECTOR,
                    "[data-tid='chat-list'], [data-testid*='chat-list' i]",
                ):
                    try:
                        if await self._page.locator(selector).count() > 0:
                            return True
                    except Exception:
                        continue
            await asyncio.sleep(2)
        return False

    async def find_chat(self, name: str) -> bool:
        if self._page is None:
            raise RuntimeError("browser not launched")
        try:
            option = self._page.get_by_text(name, exact=False).first
            await option.wait_for(timeout=5_000)
            await option.click()
            return True
        except Exception:
            pass
        search = self._page.locator(SEARCH_SELECTOR).first
        await search.wait_for(timeout=5_000)
        await search.click()
        await search.fill(name)
        await search.press("Enter")
        await asyncio.sleep(1)
        option = self._page.get_by_text(name, exact=False).first
        await option.wait_for(timeout=10_000)
        await option.click()
        return True

    async def list_chats(self) -> list[ChatListItem]:
        """Snapshot the left-pane chat list (name, preview, unread flag).

        Best-effort DOM extraction: Teams Live list markup changes without
        notice, so empty results are possible after UI updates.
        """
        if self._page is None:
            return []
        raw = await self._page.evaluate(
            r"""/* chat-list-extract */ () => {
              const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
              const NAV = new Set(['chat','chats','reunirse','contactos','copilot','comunidades','calendario','actividad','aplicaciones','meet','contacts','calendar','activity','apps']);
              const runPass = (selector) => {
                const byName = new Map();
                for (const e of document.querySelectorAll(selector)) {
                  const r = e.getBoundingClientRect();
                  if (r.width === 0 || r.left > innerWidth * 0.42 || r.top < 70 || r.height < 28 || r.height > 160) continue;
                  const rawText = e.innerText || e.textContent || '';
                  const lines = rawText.split('\n').map(clean).filter(Boolean);
                  if (!lines.length) continue;
                  const name = lines[0];
                  if (name.length > 50 || NAV.has(name.toLowerCase())) continue;
                  const aria = e.getAttribute('aria-label') || '';
                  const unread = /no leído|unread|sin leer/i.test(aria) || /no leído|unread|sin leer/i.test(rawText);
                  const preview = lines.slice(1).join(' ').trim() || name;
                  const prev = byName.get(name);
                  if (!prev || r.height < prev._h) byName.set(name, {chat_name: name, preview, unread, _h: r.height});
                }
                return [...byName.values()].map(({_h, ...item}) => item);
              };
              // Real Teams Live markup (observed in PoC): each chat row has a
              // span[id^="title-chat-list-item_"] with the name and an
              // ancestor [data-testid="list-item"] with lines [name, date, preview].
              const titled = [];
              const seenTitles = new Set();
              for (const titleEl of document.querySelectorAll('span[id^="title-chat-list-item_"]')) {
                const name = clean(titleEl.textContent);
                if (!name || seenTitles.has(name)) continue;
                seenTitles.add(name);
                const root = titleEl.closest('[data-testid="list-item"]') || titleEl.closest('[role="treeitem"]');
                let preview = name;
                let unread = false;
                if (root) {
                  const lines = (root.innerText || '').split('\n').map(clean).filter(Boolean);
                  preview = lines.slice(1).join(' ').trim() || name;
                  unread = /no leído|unread|sin leer/i.test(root.getAttribute('aria-label') || '')
                    || !!root.querySelector('[aria-label*="no leído" i],[aria-label*="unread" i],[data-testid*="unread" i]');
                }
                titled.push({chat_name: name, preview, unread});
              }
              if (titled.length) return titled.slice(0, 60);
              const primary = runPass('a,button,[role="option"],[role="listitem"]');
              const items = primary.length ? primary : runPass('[data-tid*="chat" i],[data-testid*="chat" i]');
              return items.slice(0, 60);
            }"""
        )
        if not raw:
            return []
        return [
            ChatListItem(
                chat_name=str(item.get("chat_name") or ""),
                preview=str(item.get("preview") or ""),
                unread=bool(item.get("unread")),
            )
            for item in raw
            if item.get("chat_name")
        ]

    async def open_chat_by_name(self, name: str) -> bool:
        """Click the left-pane item whose first line is this chat, else search."""
        if self._page is None:
            return False
        try:
            clicked = await self._page.evaluate(
                r"""/* open-chat-by-name */ (name) => {
                  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
                  const wanted = clean(name).toLowerCase();
                  for (const titleEl of document.querySelectorAll('span[id^="title-chat-list-item_"]')) {
                    if (clean(titleEl.textContent).toLowerCase() === wanted) {
                      const root = titleEl.closest('[data-testid="list-item"]') || titleEl.closest('[role="treeitem"]') || titleEl;
                      root.click();
                      return true;
                    }
                  }
                  for (const e of document.querySelectorAll('a,button,[role="option"],[role="listitem"],[data-tid*="chat" i],[data-testid*="chat" i]')) {
                    const r = e.getBoundingClientRect();
                    if (r.width === 0 || r.left > innerWidth * 0.42 || r.top < 70) continue;
                    const firstLine = clean((e.innerText || '').split('\n')[0] || '');
                    if (firstLine.toLowerCase() === wanted) { e.click(); return true; }
                  }
                  return false;
                }""",
                name,
            )
            if clicked:
                return True
        except Exception:
            pass
        return await self.find_chat(name)

    async def latest_message(self, chat_name: str) -> DomMessage | None:
        """Extract the newest message of the currently open chat, if any."""
        if self._page is None:
            return None
        raw = await self._page.evaluate(
            r"""/* latest-message-extract */ () => {
              let items = [...document.querySelectorAll('[data-tid="chat-pane-item"]')];
              if (!items.length) items = [...document.querySelectorAll('[data-testid="message-wrapper"]')];
              if (!items.length) return null;
              const node = items[items.length - 1];
              const authorEl = node.querySelector('[data-tid="message-author-name"]');
              const sender = authorEl ? authorEl.textContent.trim() : '';
              const contentEl = node.querySelector('[id^="content-"]');
              let text = contentEl ? (contentEl.innerText || contentEl.textContent || '').trim() : '';
              if (!text) {
                const lines = (node.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
                const idx = sender ? lines.indexOf(sender) : -1;
                text = idx >= 0 ? lines.slice(idx + 1).join('\n').trim() : lines.join('\n').trim();
              }
              const hasMy = (el) => (el.className ? String(el.className) : '').split(/\s+/)
                .some(t => t === 'fui-ChatMyMessage' || t.startsWith('fui-ChatMyMessage__'));
              const structural = hasMy(node) || [...node.querySelectorAll('*')].some(hasMy);
              const midEl = node.querySelector('[data-mid]');
              const timeEl = node.querySelector('time[datetime]');
              return {
                sender, text,
                message_id: midEl ? midEl.getAttribute('data-mid') : null,
                is_own: structural,
                own_source: structural ? 'structural' : 'none',
                timestamp: timeEl ? timeEl.getAttribute('datetime') : null,
              };
            }"""
        )
        if not raw or not (raw.get("text") or "").strip():
            return None
        return DomMessage(
            chat_name=chat_name,
            sender=str(raw.get("sender") or ""),
            text=str(raw.get("text") or ""),
            is_own=bool(raw.get("is_own")),
            message_id=raw.get("message_id"),
            own_source=str(raw.get("own_source") or "none"),
            timestamp=raw.get("timestamp"),
        )

    async def scroll_to_latest(self) -> None:
        """Scroll the message pane to the bottom so virtualized lists
        actually render the newest message before extraction."""
        if self._page is None:
            return
        try:
            await self._page.evaluate(
                r"""/* scroll-to-latest */ () => {
                  let best = null;
                  for (const el of document.querySelectorAll('*')) {
                    const style = getComputedStyle(el);
                    if ((style.overflowY === 'auto' || style.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 40) {
                      if (!best || el.scrollHeight > best.scrollHeight) best = el;
                    }
                  }
                  if (best) best.scrollTop = best.scrollHeight;
                  return !!best;
                }"""
            )
        except Exception:
            pass

    async def send_message(self, text: str) -> None:
        if self._page is None:
            raise RuntimeError("browser not launched")
        compose = None
        try:
            candidate = self._page.get_by_role("textbox", name=COMPOSE_NAME_RE).first
            await candidate.wait_for(timeout=3_000)
            compose = candidate
        except Exception:
            compose = self._page.locator(COMPOSE_SELECTOR).first
            await compose.wait_for(timeout=10_000)
        await compose.click()
        try:
            await compose.fill(text)
        except Exception:
            await compose.press("Control+A")
            await compose.press("Backspace")
            await self._page.keyboard.type(text)
        await compose.press("Enter")

    async def chat_header_matches(self, name: str) -> bool | None:
        """Best-effort check that the open chat is the expected one.

        Returns True/False when a chat header is found, None when the DOM
        offers no readable header (caller decides whether to proceed).
        """
        if self._page is None:
            return None
        try:
            text = await self._page.locator(HEADER_SELECTOR).first.inner_text(timeout=2_000)
        except Exception:
            return None
        text = (text or "").strip()
        if not text:
            return None
        return name.strip().lower() in text.lower()

    async def listen(self, on_payload) -> None:
        """Bridge new DOM message nodes to on_payload via MutationObserver."""
        if self._page is None:
            raise RuntimeError("browser not launched")
        await self._page.expose_function("ragOnTeamsMessage", on_payload)
        await self._inject_listener()

        def _reinject_on_navigation(frame) -> None:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._inject_listener())
            except RuntimeError:
                pass

        self._page.on("framenavigated", _reinject_on_navigation)

    async def _inject_listener(self) -> None:
        if self._page is not None:
            await self._page.evaluate(LISTENER_JS)

    async def close(self) -> None:
        try:
            if self._context is not None:
                await self._context.close()
        finally:
            if self._playwright is not None:
                await self._playwright.stop()
            self._context = None
            self._playwright = None
            self._page = None
