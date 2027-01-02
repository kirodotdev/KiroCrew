// Resolving a backend-supplied docs FILENAME to a public URL.
//
// Several surfaces carry a bare `*.md` filename from a backend catalog -- a
// feature tip's `doc`, a feature video's `doc` -- and none of them ship a resolved
// link beside it. This is the one place that turns such a filename into a URL, so
// the base and the validation live together instead of being re-derived per caller.
//
// It lives in `utils/` rather than beside its first caller on purpose: a pure
// resolver imported from a component module drags that component's whole graph
// (router, markdown renderer) into anything that wants the function, which both
// bloats a lazy chunk and breaks a harness that mounts without those providers.

import { safeHttpUrl } from '../lib/safeUrl'

/** Where the shipped docs are published. Same base the Security and Discord
 *  settings panels link to. */
const DOCS_BASE = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs'

/** A plain docs filename and nothing else. */
const DOC_FILENAME_RE = /^[a-z0-9][a-z0-9._-]*\.md$/i

/** The guide to passing secrets to MCP servers, including `secret://` values
 *  and routing a server through the MCP gateway. It lives in the repository's
 *  guides tree, not the shipped docs above, so it carries its own full URL. */
export const SECRETS_GUIDE_URL = 'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/secrets-env.md'

/** The section of that guide on routing a server through the MCP gateway, the
 *  one place a `secret://` value resolves. */
export const SECRETS_GUIDE_ROUTING_URL = `${SECRETS_GUIDE_URL}#route-the-server-through-the-gateway`

/** The Slack setup guide, in the same guides tree. */
export const SLACK_SETUP_GUIDE_URL = 'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/slack-setup.md'

/** Its section on the Slack Code switches: what each one needs in the Slack app. */
export const SLACK_CODE_GUIDE_URL =
  `${SLACK_SETUP_GUIDE_URL}#slack-code-agent-sessions-code-channels-and-slack-tools`

/** The guide section that shows the oauth_endpoints.json entry a refused
 *  approval address needs. The Connections card and the MCP table's Sign in
 *  link it when they name a `mint_url_rejected` endpoint, so the remedy ends in
 *  a link rather than a bare path. */
export const OAUTH_ENDPOINT_ALLOWLIST_GUIDE_URL =
  'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/connecting-remote-oauth-mcp-server.md#if-the-host-is-not-recognized-the-oauth-endpoint-allowlist'

/** The install guide's section on every way a Linux host refuses the agent
 *  sandbox, and the fix for each. The first-run gate and the Security panel's
 *  Process Sandbox row both link it. */
export const LINUX_SANDBOX_GUIDE_URL =
  'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/install.md' +
  '#linux-the-agent-sandbox-and-unprivileged-user-namespaces'

/** The Docker guide's section on the AppArmor profile a container needs on a host
 *  that restricts user namespaces. The steps to replace a running container follow it. */
export const CONTAINER_HOST_PROFILE_GUIDE_URL =
  'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/docker.md' +
  '#hosts-that-restrict-user-namespaces'

/** The shipped security model's section on the OS sandbox: what a host without
 *  one does instead, on each platform. */
export const OS_SANDBOX_DOC_URL = `${DOCS_BASE}/security-model.md#os-sandbox`

/**
 * The public URL for a docs filename, or `null` when the value is not one.
 *
 * The catalog entries these come from can be authored loosely, so anything
 * carrying a scheme, a path separator, or any other shape is refused rather than
 * rendered: a caller that gets `null` drops its link, which is always better than
 * emitting something a reader cannot open or that navigates off-origin.
 */
export function tipDocHref(doc: string | undefined): string | null {
  if (!doc || !DOC_FILENAME_RE.test(doc)) return null
  return `${DOCS_BASE}/${doc}`
}

/**
 * The href for a tip's rendering-only `doc_link`: an absolute http(s) URL as
 * written, or a docs filename resolved by `tipDocHref`. Every other value is
 * `null`: a `javascript:`, `data:` or any other scheme, a protocol-relative
 * `//host` link, and a URL carrying a user name or password. Only `doc_link`
 * takes a URL; the backend clears it on generated tips, so it comes from a
 * hand-authored pool.
 */
export function tipLinkHref(link: string | undefined): string | null {
  if (!link) return null
  if (!/^https?:\/\//i.test(link)) return tipDocHref(link)
  return safeHttpUrl(link)
}

/** A shipped docs file and one heading anchor in it: the registry's
 *  `org_admin_guide` shape, which the backend validator enforces too. */
const DOC_SECTION_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*\.md#[a-z0-9]+(?:-[a-z0-9]+)*$/

/** The public URL for a `<file>.md#<anchor>` docs section, or `null` for any
 *  other shape, on the same refuse-rather-than-render terms as `tipDocHref`. */
/** Where a person reads how to write a Bot's Slack listening rules. */
export const LISTEN_RULES_DOC = 'configuration.md#slack-listening-rules'

export function docSectionHref(section: string | undefined): string | null {
  if (!section || !DOC_SECTION_RE.test(section)) return null
  return `${DOCS_BASE}/${section}`
}
