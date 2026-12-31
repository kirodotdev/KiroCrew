"use strict";

/**
 * Native consent for sharing this computer with a Remote Crew (issue 29949).
 *
 * The questions are asked here, in the main process, in native dialogs only:
 * confirm the crew, pick the folder in the OS picker, then one yes/no per local
 * tool. The desktop host (connected-computers-desktop.js) supplies the crew
 * name and the tool list and writes the grant from the person's answers; a
 * cancelled dialog sends nothing.
 */

// Matches protocol.MAX_EXPOSED_MCP; the cross-language contract test pins parity.
const MAX_MCP_PROMPTS = 16;

/**
 * The native questions one share asks, in order: confirm the crew, pick the
 * folder in the OS picker, then one yes/no per offerable local tool server
 * (default No). Resolves `{root, mcp}`, or null when any step was cancelled.
 * The crew name and the tool list come from the caller's trusted source (this
 * computer's desktop host), never from a page.
 */
async function askNative(crewName, servers, deps) {
  const { dialog, window: parent } = deps;
  const show = (fn, opts) => (parent ? fn(parent, opts) : fn(opts));

  const first = await show(dialog.showMessageBox.bind(dialog), {
    type: "question",
    buttons: ["Choose folder…", "Cancel"],
    defaultId: 0,
    cancelId: 1,
    noLink: true,
    message: "Let a Remote Crew work on this computer?",
    detail:
      `Crew: ${crewName}\n\n` +
      "It can read, write and run commands only inside the folder you choose next. " +
      "You can turn this off at any time.",
  });
  if (!first || first.response !== 0) return null;

  const picked = await show(dialog.showOpenDialog.bind(dialog), {
    title: "Folder the crew may use",
    buttonLabel: "Share this folder",
    properties: ["openDirectory", "createDirectory", "dontAddToRecent"],
  });
  if (!picked || picked.canceled || !Array.isArray(picked.filePaths) || picked.filePaths.length !== 1) {
    return null;
  }
  const root = picked.filePaths[0];

  const offerable = (Array.isArray(servers) ? servers : [])
    .filter((s) => s && typeof s.name === "string" && s.name && !s.refused)
    .slice(0, MAX_MCP_PROMPTS);
  const mcp = [];
  for (const server of offerable) {
    const answer = await show(dialog.showMessageBox.bind(dialog), {
      type: "question",
      buttons: ["Share", "Don't share"],
      defaultId: 1,
      cancelId: 1,
      noLink: true,
      message: `Also share the local tool "${server.name}"?`,
      detail: "Its approvals and limits on this computer still apply.",
    });
    if (answer && answer.response === 0) mcp.push(server.name);
  }
  return { root, mcp };
}

module.exports = {
  MAX_MCP_PROMPTS,
  askNative,
};
