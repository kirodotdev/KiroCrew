/* The host half of the link bridge for a widget popped out into its own tab.
 *
 * Loaded by URL from the dashboard's own origin (lib/widgetSrcdoc.ts
 * appendPopoutLinkBridge), never inlined: the tab is a blob: page, which runs
 * under the dashboard's script policy, and a fixed same-origin file needs no
 * inline-script allowance there. Plain ES5 with no imports, because it is
 * emitted as written. See appendPopoutLinkBridge for what it checks. */
(function(){
  // Fixed code; what varies (the button's label, the dashboard's origin and
  // base, the activation lifespan) is read from this script's own element.
  var me = document.querySelector('script[data-popout-link-bridge]');
  if (!me) return;
  var LABEL = me.getAttribute('data-label') || '';
  var ORIGIN = me.getAttribute('data-origin') || '';
  var BASE = me.getAttribute('data-base') || '';
  var T = 'kirocrew-dashboard:open';
  // Missing or unreadable, a tab input counts as live forever: the button,
  // never a direct open, once the tab has had any click or key of its own.
  var LIFE = Number(me.getAttribute('data-activation-ms')) || Infinity;
  // The tab's own clicks and keys, never the frame's. This script runs as the
  // tab loads, before any input in it.
  var last = -Infinity, entered = false, chip = null;
  ['keydown', 'mousedown', 'pointerdown', 'pointerup', 'touchend'].forEach(function(t){
    window.addEventListener(t, function(e){
      last = Date.now();
      if (chip && (t === 'keydown' || t === 'pointerdown') && !chip.contains(e.target)) drop();
    }, true);
  });
  // Focus coming into the frame from the tab blurs the tab's window.
  window.addEventListener('blur', function(){ entered = document.activeElement === document.querySelector('iframe'); });
  window.addEventListener('focus', function(){ entered = false; });
  function drop(){ if (chip) { chip.remove(); chip = null; } }
  function offer(href, host){
    drop();
    var b = document.createElement('button');
    b.type = 'button';
    b.textContent = LABEL.split('%HOST%').join(host);
    b.title = href;
    b.setAttribute('data-frame-link-chip', '');
    b.setAttribute('style', 'position:fixed;top:8px;right:8px;z-index:2147483647;padding:4px 10px;' +
      'border-radius:6px;border:1px solid GrayText;background:Canvas;color:CanvasText;' +
      'font:13px system-ui,sans-serif;cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.25)');
    b.addEventListener('click', function(){ drop(); window.open(href, '_blank', 'noopener,noreferrer'); });
    b.addEventListener('keydown', function(e){ if (e.key === 'Escape') drop(); });
    document.body.appendChild(b);
    chip = b;
    // Focus leaves the frame, so the page cannot ask again on the same click.
    try { b.focus(); } catch (_) {}
  }
  function clicked(){
    var f = document.querySelector('iframe');
    var ua = navigator.userActivation;
    return f && ua && ua.isActive && document.activeElement === f ? f : null;
  }
  function go(f, href){
    // Once per click: focus leaves the frame, so a frame posting again from the
    // same click fails the focus check until the next real click.
    try { f.blur(); } catch (_) {}
    window.open(href, '_blank', 'noopener,noreferrer');
  }
  window.addEventListener('message', function(e){
    var f = document.querySelector('iframe');
    if (!f || !e.source || e.source !== f.contentWindow) return;
    var d = e.data;
    if (!d || typeof d !== 'object' || d.type !== T || typeof d.url !== 'string') return;
    if (!d.url) return;
    // A dashboard path (/schedule) resolves against the dashboard, as in chat, and
    // a dashboard URL takes its base, as the dashboard's window.open adds it (rebaseUrl).
    var u;
    try { u = new URL(d.url, ORIGIN); } catch (_) { return; }
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
    if (u.username || u.password) return;
    if (BASE && u.origin === ORIGIN && u.pathname !== BASE && u.pathname.indexOf(BASE + '/') !== 0) u.pathname = BASE + u.pathname;
    if (!clicked()) return;
    if (entered && Date.now() - last >= LIFE) go(f, u.href);
    else offer(u.href, u.host);
  });
})();
