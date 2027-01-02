"""Whether a waiting quick ask still has something to answer on the page.

A sign-in often ends without the sheet: a passkey, an approval on a phone, the person
typing in the page during their own takeover. Left alone, the sheet would ask for a
password the page does not want, for up to ten minutes. :func:`ended` looks at the page and
names the outcome that ends such an ask. It only reads, and every doubt (a read that
failed, a page still loading) keeps the ask.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from kiro_crew.browser_harness import quick_ask as qa

#: A box for a one-time code or for something else than a sign-in, by what it is called.
_OTHER = r"/subscri|newsletter|search/i"
_CODE = r"/one-?time|(?<![a-z])otp(?![a-z])|verification.?code/i"

# Shared by the page scan and the check of the original field after an in-place transition.
_STEP_JS = """
  const drawn = (el) => el.getClientRects().length > 0
    && el.checkVisibility({ visibilityProperty: true, opacityProperty: true });
  const fixed = (el) => el.readOnly || el.matches(':disabled');
  const nameOf = (el) => ['name', 'id', 'aria-label', 'placeholder', 'autocomplete']
    .map((a) => el.getAttribute(a) || '').join(' ');
  const fresh = (p) => p.tagName === 'INPUT' && p.autocomplete.split(/\\s+/).includes('new-password') && drawn(p);
  const codeStep = (el) => {
    if (!fixed(el)) return false;
    const peers = el.form ? el.form.elements : el.getRootNode().querySelectorAll('input');
    return [...peers].some((p) => p.tagName === 'INPUT' && p.form === el.form && !fixed(p)
      && ['text', 'tel', 'number', 'password'].includes(p.type) && __CODE__.test(nameOf(p)) && drawn(p));
  };
""".replace("__CODE__", _CODE)

#: Does this document show a sign-in field at all? ``field``, ``none``, or ``loading``.
#: Wider than the walk's finder on purpose: a field that is covered, scrolled off or
#: disabled while the site works is still there, and the sheet must stay for it. A box that
#: is not a password needs a reason to count: words of a sign-in on it, its form or the
#: address. The page after a sign-in often has a newsletter, a search or a contact address. A one-time code box does not count: the sheet
#: has no place for a code, and ``passed`` tells the agent to look at the page. Nor does a name
#: shown beside such a box that cannot be edited, or the old password next to a new one.
_SHOWS_SIGN_IN_JS = r"""(() => {
  // Judged once it is parsed and its scripts ran: one slow picture must not hold the sheet.
  const nav = performance.getEntriesByType('navigation')[0];
  const ran = !!nav && nav.domContentLoadedEventEnd > 0;
  if (document.readyState === 'loading' || (document.readyState === 'interactive' && !ran)) {
    return 'loading';
  }
  if (!window.innerWidth || !window.innerHeight) return 'none';
  const els = [];
  const collect = (root, depth) => {
    for (const el of root.querySelectorAll('*')) {
      els.push(el);
      if (el.shadowRoot && depth < 4) collect(el.shadowRoot, depth + 1);
    }
  };
  collect(document, 0);
  const USERISH = /user|e-?mail|login|identifier|account|phone|mobile/i;
  // A sign-in in the languages of this dashboard, and the ids the big sites use.
  const LOCAL = /connexion|connecter|continuer|anmeld|einlogg|weiter|iniciar|acceder|continuar|entrar|accedi|continua|avanti|giri[sş]|devam|войти|вход|далее|ログイン|サインイン|次へ|로그인|다음|登录|登入|下一步|继续|लॉग|साइन|লগ|সাইন/i;
  const SIGN_IN = /(?<![a-z])(log|sign)[-_\s]?(in|on)(?![a-z])|loginfmt|identifier|webauthn|(?<![a-z])(sso|oauth2?|auth|continue|next)(?![a-z])/i;
  const OTHER = __OTHER__;
  const CODE = __CODE__;
  const typeOf = (el) => String(el.type || '').toLowerCase();
  __STEP__
  const boxes = els.filter((el) => el.tagName === 'INPUT' && drawn(el)
    && ['password', 'text', 'email', 'tel'].includes(typeOf(el)));
  const loosePasswords = els.filter((p) => !p.form && fresh(p));
  const passwordChange = (el) => {
    // Never a name to type: a sign-in's own password can be marked new, against autofill.
    if (el.type !== 'password' && !fixed(el)) return false;
    if (el.form) return [...el.form.elements].some(fresh);
    if (!loosePasswords.length) return false;
    for (let group = el.parentNode; group; group = group.parentNode) {
      if (loosePasswords.some((p) => group.contains(p))) {
        return !boxes.some((p) => ['text', 'email', 'tel'].includes(p.type) && !fixed(p) && group.contains(p));
      }
      // A sign-in button below the shared group belongs to this panel.
      if ([...group.querySelectorAll('button, input[type=submit], input[type=button]')].filter(drawn).some((b) => {
        const words = [b.innerText, b.value, b.title, nameOf(b)].join(' ');
        return SIGN_IN.test(words) || LOCAL.test(words);
      })) return false;
    }
    return false;
  };
  for (const el of boxes) {
    const named = nameOf(el);
    if (codeStep(el) || passwordChange(el)) continue;
    if (CODE.test(named)) continue;
    // A box for a NEW password is on the settings page behind the sign-in.
    if (/new-password/i.test(el.getAttribute('autocomplete') || '')) continue;
    if (typeOf(el) === 'password') return 'field';
    if (typeOf(el) === 'text' && !USERISH.test(named)) continue;
    const form = el.form;
    const around = form
      ? [form.id, form.getAttribute('class'), form.getAttribute('action'), form.getAttribute('role')]
        .concat([...form.querySelectorAll('button, input[type=submit]')].map((b) => b.innerText || b.value))
      : [];
    const words = [named, ...around].join(' ');
    if (OTHER.test(words)) continue;
    const all = [words, location.hostname, location.pathname].join(' ');
    // A profile page shows the name it has; a sign-in asks for it.
    if (SIGN_IN.test(all) || LOCAL.test(all) || (!el.value && /username/i.test(named))) return 'field';
  }
  return 'none';
})()""".replace("__STEP__", _STEP_JS).replace("__CODE__", _CODE).replace("__OTHER__", _OTHER)

_CONNECTED_JS = "function () { return this.isConnected === true; }"
#: Still the field it was: some sites turn the username box into the one for the code, or
#: into a search, or leave the name standing, not to be edited, above the box for the code.
#: A sign-in may mark its own password new against autofill, or show a new password beside
#: it. Let the page scan decide only when this field itself gains that token after the ask was made.
_DRAWN_JS = """function () {
  __STEP__
  return (__SAME__).call(this) && this.isConnected === true && drawn(this) && !codeStep(this)
    && ![__CODE__, __OTHER__].some((other) => other.test(['name', 'id', 'type', 'aria-label', 'placeholder', 'autocomplete']
      .map((a) => this.getAttribute(a) || '').join(' ')));
}""".replace("__SAME__", qa.MARKED_NEW_JS).replace("__STEP__", _STEP_JS)
_DRAWN_JS = _DRAWN_JS.replace("__CODE__", _CODE).replace("__OTHER__", _OTHER)

#: A frame the page has hidden shows nothing, whatever its own document says. ``null`` from a
#: document that does not hold it.
_FRAME_SEEN_JS = """function () {
  if (this.ownerDocument !== document) return null;
  return this.checkVisibility({ visibilityProperty: true, opacityProperty: true });
}"""

#: How many looks in a row must agree before an ask ends. No field at all needs more: a
#: next screen drawn by script shows nothing at first.
LOOKS = 2
LOOKS_NO_FIELD = 4


async def _documents(
    top: qa.PageProbe, frames: Any
) -> AsyncIterator[tuple[qa.PageProbe, str, str]]:
    """``(probe, frame_id, origin)`` of every document of the tab, however deep."""
    sessions = [top.session_id]
    if frames is not None:
        sessions += [sid for _frame_id, sid, _parent in frames.all_sessions()]
    for sid in sessions:
        probe = qa.PageProbe(top.relay, sid)
        tree = (await probe._send("Page.getFrameTree", {})).get("frameTree") or {}
        todo = [(tree, "")]
        while todo:
            node, parent = todo.pop(0)
            frame = node.get("frame") or {}
            # A document with no address of its own (``srcdoc``) is its parent's.
            origin = qa.origin_of(str(frame.get("url") or "")) or parent
            todo += [(child, origin) for child in node.get("childFrames") or []]
            if frame.get("id"):
                yield probe, str(frame["id"]), origin


async def _frame_parents(probe: qa.PageProbe) -> dict[str, str]:
    """Each frame of *probe*'s process and the one around it, ``""`` for the outermost."""
    tree = (await probe._send("Page.getFrameTree", {})).get("frameTree") or {}
    parents: dict[str, str] = {}
    todo = [(tree, "")]
    while todo:
        node, parent = todo.pop()
        frame_id = str((node.get("frame") or {}).get("id") or "")
        parents[frame_id] = parent
        todo += [(child, frame_id) for child in node.get("childFrames") or []]
    return parents


async def _frame_seen(
    top: qa.PageProbe, probe: qa.PageProbe, frame_id: str, frames: Any = None
) -> bool:
    """Whether *frame_id*, a frame of *probe*'s process, is shown: it and every frame around
    it. One that cannot be asked about counts as shown."""
    homes = {} if frames is None else {sid: parent for _f, sid, parent in frames.all_sessions()}
    at = frame_id
    try:
        parents = await _frame_parents(probe)
        visited = set()
        while (probe.session_id, at) not in visited:
            visited.add((probe.session_id, at))
            around = [parents[at]] if parents.get(at) else []
            if not around:
                if probe.session_id == top.session_id or probe.session_id not in homes:
                    return True
                # Its element is in the process around it, in one of the frames there.
                probe = qa.PageProbe(top.relay, homes[probe.session_id])
                parents = await _frame_parents(probe)
                around = list(parents)
            owner = await probe.frame_owner(at)
            for holder in around:
                try:
                    seen = await probe.call(owner, await probe.world(holder), _FRAME_SEEN_JS)
                except qa.AskError:
                    continue
                if seen is False:
                    return False
                if seen is True:
                    at = holder
                    break
            else:
                return True
    except qa.AskError:
        pass
    return True


async def _sign_in_origins(top: qa.PageProbe, frames: Any) -> set[str] | None:
    """The origins whose documents show a sign-in field. ``None``: too early to tell.

    Raises ``AskError`` for a document that cannot be read.
    """
    shown: set[str] = set()
    loading = False
    async for probe, frame_id, origin in _documents(top, frames):
        seen = await probe.evaluate(await probe.world(frame_id), _SHOWS_SIGN_IN_JS)
        if seen == "none" or not await _frame_seen(top, probe, frame_id, frames):
            continue
        if seen == "field":
            shown.add(origin)
        else:
            loading = True
    return None if loading else shown


async def _asked_field_stays(top: qa.PageProbe, ask: qa.QuickAsk, frames: Any) -> bool:
    """Whether a field the ask was made for is still drawn, whatever it is called."""
    for session_id, frame_id, node in ask.seen:
        probe = qa.PageProbe(top.relay, session_id)
        try:
            drawn = await probe.call(node, await probe.world(frame_id), _DRAWN_JS) is True
            if drawn and await _frame_seen(top, probe, frame_id, frames):
                return True
        except qa.AskError:
            continue
    return False


async def _gone(probe: qa.PageProbe, node: int, frame_id: str) -> bool:
    """Whether the element *node* left its document. A document that still answers but
    does not know the node has dropped it."""
    ctx = await probe.world(frame_id)
    try:
        return await probe.call(node, ctx, _CONNECTED_JS) is False
    except qa.AskError:
        await probe.evaluate(ctx, "1")
    try:
        await probe._send("DOM.describeNode", {"backendNodeId": node})
    except qa.AskError:
        return True
    return False


async def _bound_ask_over(top: qa.PageProbe, ask: qa.QuickAsk, frames: Any) -> bool:
    """Whether what a field-bound ask points at is gone: its frame, or one of its elements."""
    if ask.frame_session not in ("", top.session_id) and frames is not None:
        # A frame that went on to the page's own site left the process it was read in.
        if ask.frame_session not in [sid for _fid, sid, _parent in frames.all_sessions()]:
            return True
    if ask.owner and await _gone(top, ask.owner, ask.top_frame_id):
        return True
    probe = qa._frame_probe(top, ask)
    if ask.owner:
        now = await qa._frame_identity(top, probe, ask.frame_id)
        if now[0] and now != (ask.frame_id, ask.loader_id, ask.origin):
            return True
    for b in ask.bindings:
        if b.node and await _gone(probe, b.node, ask.frame_id):
            return True
    return False


async def ended(top: qa.PageProbe, ask: qa.QuickAsk, frames: Any = None) -> tuple[str, int]:
    """``(outcome, looks)``: what ends *ask* given the page right now, and how many looks
    in a row must say so. ``("", 0)`` while it can be answered."""
    stays = ("", 0)
    try:
        now = await top.top_frame()
        if not now[0] or not now[2]:
            return stays  # mid-navigation: nothing committed to judge yet
        moved = now != (ask.top_frame_id, ask.top_loader_id, ask.top_origin)
        if not ask.spec.sign_in_takeover:
            # Bound to elements of one document: once either is gone, an answer could
            # only be refused.
            over = moved or await _bound_ask_over(top, ask, frames)
            return (qa.ORIGIN_CHANGED, LOOKS) if over else stays
        if not moved and await _asked_field_stays(top, ask, frames):
            return stays
        shown = await _sign_in_origins(top, frames)
        if not moved and not ask.seen and not ask.drew:
            # It showed no field yet: a form still to be drawn, or a passkey page, which is
            # done when it goes on to another address.
            href = await top.evaluate(await top.world(now[0]), qa.HREF_JS)
            ask.drew = bool(shown) or href != ask.href
            return stays
        if shown is None or (now[2] == ask.top_origin and ask.origin in shown):
            return stays
        if shown:
            # Another site's sign-in, in the tab or in a frame: these values were asked for
            # the first one, and the walk writes them nowhere else. Not when the ask found
            # no field it could use: this one may have been there all along (deep in
            # frames), and the sheet's Take over is the way to it.
            return (qa.ORIGIN_CHANGED, LOOKS) if moved or ask.seen else stays
        return qa.PASSED, LOOKS_NO_FIELD
    except qa.AskError:
        return stays


__all__ = ["ended"]
