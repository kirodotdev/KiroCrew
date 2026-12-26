"use strict";

// Signing the dashboard back in, for the gateway this app runs.
//
// When the dashboard's session lapses and its silent refresh cannot recover, the
// page asks the shell to sign it in once before it shows the paste banner. The
// shell mints a token the same way it does
// at boot and for Connection -> Refresh Token (`mintLocalToken`, which sends the
// gateway's secret only to a gateway this process started and still runs), then
// exchanges it through the window's own session. The gateway sets the session
// cookie on that exchange, so the page's next request is signed in and nothing
// is reloaded: whatever the person had typed stays on screen.
//
// What the page can and cannot do with it:
// - The renderer passes no argument; the handler reads only the event. The URL
//   it signs in to is the dashboard origin the local-dashboard gate already
//   matched, never one the page names, and only the window's top document may
//   ask.
// - The token never reaches page script. It goes from the mint to one
//   `session.fetch` in this process and is dropped; the page gets two booleans
//   about the request the shell just made, the same two `/api/auth/me` already
//   reports to the page on its own paste.
// - Nothing about the token is logged here. A refused sender is logged by the
//   gate, as for every gated channel.
// - Concurrent asks from one window share the one exchange in flight, so a burst
//   of calls costs one mint. The page itself asks once per expiry.

/** How long one exchange may take; a wedged gateway must not hold the ask open. */
const EXCHANGE_TIMEOUT_MS = 10_000;

/** The answer when no token could be minted or the exchange did not sign in. */
const NOT_SIGNED_IN = Object.freeze({ tokenAccepted: false, ownerOk: false });

/**
 * Exchange *token* for a session cookie in *webContents*' own session.
 *
 * `/api/auth/me` runs the full auth path and reports whether the `?token=` on
 * this very request is what authenticated it, and whether that caller clears
 * the owner gate. A non-2xx, an unreadable body and a transport failure all
 * answer NOT_SIGNED_IN.
 */
async function exchangeToken(webContents, backendUrl, token) {
  const url = new URL("/api/auth/me", backendUrl);
  url.searchParams.set("token", token);
  try {
    const response = await webContents.session.fetch(url.toString(), {
      signal: AbortSignal.timeout(EXCHANGE_TIMEOUT_MS),
    });
    if (!response.ok) return NOT_SIGNED_IN;
    const body = await response.json();
    return {
      tokenAccepted: body?.token_accepted === true,
      ownerOk: body?.owner_ok === true,
    };
  } catch {
    return NOT_SIGNED_IN;
  }
}

/**
 * Register the `dashboard:sign-in-again` handler.
 *
 * @param {object} deps
 * @param {{ handle: Function }} deps.ipcMain
 * @param {(event: object, channel: string) => Promise<void>} deps.assertLocalDashboard
 *   the registrar's local-dashboard gate; it throws for any other sender
 * @param {string} deps.backendUrl the local dashboard's origin
 * @param {(url: string) => Promise<string>} deps.mintLocalToken "" on a miss or refusal
 */
function registerSignInAgain({ ipcMain, assertLocalDashboard, backendUrl, mintLocalToken }) {
  const inFlight = new Map();
  ipcMain.handle("dashboard:sign-in-again", async (event) => {
    await assertLocalDashboard(event, "dashboard:sign-in-again");
    const sender = event.sender;
    // The dashboard document itself, never a frame inside it: an iframe on the
    // same origin would pass the origin gate above.
    if (!event.senderFrame || event.senderFrame !== sender.mainFrame) return NOT_SIGNED_IN;
    if (inFlight.has(sender)) return inFlight.get(sender);
    const attempt = (async () => {
      let token = "";
      try {
        token = await mintLocalToken(backendUrl);
      } catch {
        return NOT_SIGNED_IN;
      }
      if (!token || sender.isDestroyed()) return NOT_SIGNED_IN;
      return exchangeToken(sender, backendUrl, token);
    })().finally(() => inFlight.delete(sender));
    inFlight.set(sender, attempt);
    return attempt;
  });
}

module.exports = { registerSignInAgain, exchangeToken, NOT_SIGNED_IN };
