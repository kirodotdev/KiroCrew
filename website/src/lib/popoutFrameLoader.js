/* Loads a popped-out widget's minted document into the tab's widget frame.
 *
 * The tab (a blob: wrapper page, lib/widgetPopoutWindow.ts openMintedPopout)
 * opens inside the click, before its document is minted. This script tells the
 * dashboard that opened it that the page is ready, and sets the frame's src to
 * the URL the dashboard answers with. It runs by message, never by the
 * dashboard reaching into this page, so it does not depend on the two
 * documents sharing an origin.
 *
 * Loaded by URL from the dashboard's origin, never inlined, so the tab needs no
 * inline-script allowance. Plain ES5 with no imports, because it is emitted as
 * written. */
(function(){
  var me = document.querySelector('script[data-popout-frame-loader]');
  var frame = document.querySelector('iframe[data-popout-frame]');
  var opener = window.opener;
  if (!me || !frame || !opener) return;
  // The origin the minted URL must be on: the dashboard's.
  var ORIGIN = me.getAttribute('data-origin') || '';
  var done = false;
  window.addEventListener('message', function(e){
    if (done || e.source !== opener) return;
    var d = e.data;
    if (!d || typeof d !== 'object' || d.type !== 'kirocrew-popout:frame' || typeof d.url !== 'string') return;
    var u;
    try { u = new URL(d.url); } catch (_) { return; }
    if ((u.protocol !== 'http:' && u.protocol !== 'https:') || u.origin !== ORIGIN) return;
    if (u.pathname.indexOf('/sandbox-doc/') < 0) return;
    done = true;
    // Drop the opener before the widget loads, when the dashboard asked (as
    // noopener would have).
    if (me.hasAttribute('data-sever-opener')) {
      try { window.opener = null; } catch (_) {}
    }
    frame.setAttribute('src', u.href);
  });
  // The message carries nothing; the dashboard answers only the window it opened.
  // Addressed to the dashboard's origin, except from an opaque tab (one a relayed
  // pane opened), whose opener is opaque too and cannot be named.
  var target = window.origin === 'null' ? '*' : ORIGIN;
  // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration
  opener.postMessage({ type: 'kirocrew-popout:ready' }, target);
})();
