/**
 * The operator's OAuth client for a provider that takes no automatic
 * registration: what the form holds, and every write it makes. The OAuth app part
 * (`OAuthAppPanel.tsx`) and the Connections page's setup dialog are two layouts of
 * this one form.
 *
 * Custody: the client id is public and lives in config.json; the secret goes to
 * the encrypted vault through PUT /api/connections/oauth-clients and is only ever
 * reported back as a boolean.
 */
import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { agentSpecNotRewritten } from '../../components/AgentSpecNotRewrittenNotice'
import { api, ApiError, type ConnectionOAuthClient, type ConnectionOAuthClientSave } from '../../api/client'
import { frontUntilRead } from '../../api/readGate'
import { GOOGLE_ENTRY_SLUG, OAUTH_CLIENTS_QUERY_KEY, isGoogleSlug } from './connectionsLinks'

/** A shared Google save that this card took but some other Google cards did not. */
class PartialShareError extends Error {
  constructor(readonly failed: string[]) {
    super(failed.join(', '))
  }
}

/** Set by the Connections page; outside it a draft has no hand-off to guard. */
export const OAuthDraftsContext = createContext<(settingSlug: string, dirty: boolean) => void>(() => {})
/** Set by the Connections page. A client save or delete the backend accepts
 *  cancels that slug's in-flight sign-in (`cancel_mint`); its poll then reads
 *  `idle`, which never settles a wait, so the page drops those waits itself. */
export const OAuthClientWrittenContext = createContext<(slugs: string[]) => void>(() => {})
/** Set by a host that closes the form once the app is in (a Connect card): told
 *  while a form shows its saved-but-not-applied notice, so the host keeps the form
 *  and the notice with it. The Connections page keeps its forms open and sets none. */
export const OAuthNotAppliedContext = createContext<(settingSlug: string, shown: boolean) => void>(() => {})

/** The products a shared Save or Remove has not reached yet, each with the client ID it
 *  held then. One that has another ID by now was changed since, and is left alone. */
export type UnreachedProducts = Record<string, string>

/** One form's unsaved input. */
export interface OAuthDraftValues {
  clientId: string
  secret: string
  secretClear: boolean
  /** Part of what the next shared Save writes. */
  unreached: UnreachedProducts
}
/** Set by the Connections page, which outlives the forms it swaps; outside it
 *  nothing is kept, so a draft never outlives the page that holds it. */
export interface OAuthDraftValueStore {
  get: (key: string) => OAuthDraftValues | undefined
  /** `undefined` forgets the draft: nothing in that form is unsaved. */
  set: (key: string, values: OAuthDraftValues | undefined) => void
}
export const OAuthDraftValuesContext = createContext<OAuthDraftValueStore>({ get: () => undefined, set: () => {} })
const draftKeyOf = (settingSlug: string, slug: string) => `${settingSlug}:${slug}`

/** The backend committed the write (and cancelled the sign-in) but could not
 *  rebuild the agent spec, so it still answers 500. */
function writeCommitted(e: unknown): boolean {
  if (!(e instanceof ApiError)) return false
  try {
    return (JSON.parse(e.body) as { code?: unknown }).code === 'projection_refresh_failed'
  } catch {
    return false
  }
}

/** The state and the writes of one client form. `shareWith` are the Google
 *  products one Save and one Remove also reach. */
export function useOAuthClientForm({ client, shareWith, settingSlug, onUnreached = () => {} }: {
  client: ConnectionOAuthClient
  shareWith: ConnectionOAuthClient[]
  /** The settings search id this form answers to (`google` for the Google entry). */
  settingSlug: string
  /** The caller keeps these in the group. */
  onUnreached?: (products: UnreachedProducts) => void
}) {
  const qc = useQueryClient()
  const clientWritten = useContext(OAuthClientWrittenContext)
  // Runs one PUT or DELETE and tells the page when the backend committed it. A
  // commit whose agent-spec rebuild then failed is a saved change that new chats do
  // not follow, not a failed save: the credential is stored, and asking for it again
  // would be wrong.
  const written = async (
    slug: string, call: () => Promise<{ agent_spec_rewritten?: boolean }>,
  ): Promise<{ agent_spec_rewritten?: boolean }> => {
    try {
      const r = await call()
      clientWritten([slug])
      return r
    } catch (e) {
      if (!writeCommitted(e)) throw e
      clientWritten([slug])
      return { agent_spec_rewritten: false }
    }
  }
  // Draft state mirrors the channel panels: the id is edited in place, the
  // secret is write-only with a deferred clear, and a save remounts the secret
  // field (formKey) so a stored value never lingers in the draft.
  // A page that swaps one form for another (the config read landing, or the
  // gallery flag changing) remounts this card; the page's draft store hands
  // the new one what the old one held, so a typed id or secret survives.
  const drafts = useContext(OAuthDraftValuesContext)
  const draftKey = draftKeyOf(settingSlug, client.slug)
  const kept = drafts.get(draftKey)
  const [clientId, setClientId] = useState(kept?.clientId ?? client.client_id ?? '')
  const [secret, setSecret] = useState(kept?.secret ?? '')
  const [secretClear, setSecretClear] = useState(kept?.secretClear ?? false)
  const [formKey, setFormKey] = useState(0)
  const [error, setError] = useState<string | null>(null)
  // The change was saved but the agent spec did not follow it.
  const [notApplied, setNotApplied] = useState(false)
  // On by default: one Google app serves every Google card, so the person
  // pastes the client once instead of six times.
  const [shareAll, setShareAll] = useState(true)
  // Product names a shared save did not reach, and the ones Save stays armed to retry.
  const [partialFailed, setPartialFailed] = useState<string[] | null>(null)
  const [unreached, setUnreached] = useState<UnreachedProducts>(kept?.unreached ?? {})
  const retryShared = Object.keys(unreached).length > 0
  // Follow the stored id only while nothing on this card is unsaved: another
  // card's shared save refetches this one, and swapping the id under an
  // unsaved id or secret would make the next Save send a mismatched pair.
  const storedIdRef = useRef(client.client_id ?? '')
  const secretPendingRef = useRef(false)
  secretPendingRef.current = secret.length > 0 || secretClear
  // The save's onSuccess reads the secret field as it is when the save lands,
  // not as it was when the request started.
  const secretRef = useRef({ secret, secretClear })
  secretRef.current = { secret, secretClear }
  useEffect(() => {
    const next = client.client_id ?? ''
    // Read both refs now: React may run the updater after the ref moves on.
    const prev = storedIdRef.current
    const pending = secretPendingRef.current
    setClientId(draft => (draft === prev && !pending ? next : draft))
    storedIdRef.current = next
  }, [client.client_id])

  const envId = client.client_id_source === 'env'
  const envSecret = client.client_secret_source === 'env'

  const heldBy = (slugs: string[]): UnreachedProducts =>
    Object.fromEntries(shareWith.filter(peer => slugs.includes(peer.slug)).map(peer => [peer.slug, peer.client_id ?? '']))

  const saveMut = useMutation({
    mutationFn: async (body: ConnectionOAuthClientSave) => {
      const own = await written(client.slug, () => api.connectionsOAuthClientSave(client.slug, body))
      // Only a whole pair travels: a non-empty Client ID plus a new secret.
      // Anything less (an id alone, a secret with no id, a clear) would leave
      // another card's half next to this card's, so it stays on this card.
      const id = clientId.trim()
      if (!shareAll || shareWith.length === 0 || !id || !body.client_secret) return own
      // A card whose id or secret is set by the environment is skipped: a
      // stored half there would pair with the environment's other half.
      // Sequential: each PUT rewrites the agent spec.
      const shared: ConnectionOAuthClientSave = { client_id: id, client_secret: body.client_secret }
      let result = own
      const failed: string[] = []
      for (const peer of shareWith) {
        if (peer.client_id_source === 'env' || peer.client_secret_source === 'env') continue
        try {
          const r = await written(peer.slug, () => api.connectionsOAuthClientSave(peer.slug, shared))
          if (agentSpecNotRewritten(r)) result = r
        } catch {
          failed.push(peer.slug)
        }
      }
      if (failed.length > 0) {
        // This card did save: refresh the badges, and keep Save armed for a
        // retry even though the refetched id no longer differs from the draft.
        // The failed products still hold the old id; they stay in the group
        // so the retry reaches them.
        const left = heldBy(failed)
        onUnreached(left)
        setUnreached(left)
        void qc.invalidateQueries({ queryKey: OAUTH_CLIENTS_QUERY_KEY })
        throw new PartialShareError(failed)
      }
      return result
    },
    onSuccess: (r, body) => {
      setNotApplied(agentSpecNotRewritten(r))
      // Only the secret just sent is cleared, and only while the field still
      // holds it: a secret typed or pasted during the save stays pending.
      const s = secretRef.current
      const nextSecret = body.client_secret && s.secret === body.client_secret ? '' : s.secret
      setSecret(nextSecret)
      if (body.client_secret_clear) setSecretClear(false)
      // Remount the field back to its stored state only when no newer edit is
      // pending in it; a remount would hide it.
      if (!nextSecret && !(s.secretClear && !body.client_secret_clear)) setFormKey(k => k + 1)
      setError(null)
      setPartialFailed(null)
      setUnreached({})
      onUnreached({})
      void qc.invalidateQueries({ queryKey: OAUTH_CLIENTS_QUERY_KEY })
      // The gallery's status rows carry `needsClientConfig`; a save flips it.
      void qc.invalidateQueries({ queryKey: ['connections-status'] })
    },
    onError: (e: unknown) => {
      setPartialFailed(e instanceof PartialShareError ? e.failed : null)
      setError(e instanceof Error ? e.message : String(e))
    },
  })
  // The Google part removes the stored client of every Google product its Save
  // writes, which skips any product with a half set by the environment (see the
  // loop below). Its own slug always gets the DELETE: DELETE clears only what
  // is stored, so an override on it stays.
  const ownStored = !!(client.client_id || client.client_secret_set) && !(envId && envSecret)
  const sharedGoogle = shareWith.length > 0
  // Only peers the delete loop below would reach count: one with a half set by
  // the environment is skipped there, so it cannot make Remove look possible.
  const anyClient = ownStored || shareWith.some(peer =>
    peer.client_id_source !== 'env' && peer.client_secret_source !== 'env' && (peer.client_id || peer.client_secret_set))
  const deleteMut = useMutation({
    mutationFn: async () => {
      let result = ownStored || sharedGoogle
        ? await written(client.slug, () => api.connectionsOAuthClientDelete(client.slug))
        : undefined
      let firstError: unknown
      const failed: string[] = []
      for (const peer of shareWith) {
        // A product with any half set by the environment is skipped, the same
        // as the shared Save: a partly owned one has its own form and Remove
        // below this one, and deleting here would wipe the stored half that
        // pairs with the environment's.
        if (peer.client_id_source === 'env' || peer.client_secret_source === 'env') continue
        try {
          const r = await written(peer.slug, () => api.connectionsOAuthClientDelete(peer.slug))
          if (agentSpecNotRewritten(r)) result = r
        } catch (e) {
          firstError ??= e
          failed.push(peer.slug)
        }
      }
      if (firstError !== undefined) {
        // The products still holding the removed client stay in the group,
        // so the next Remove reaches them.
        onUnreached(heldBy(failed))
        void qc.invalidateQueries({ queryKey: OAUTH_CLIENTS_QUERY_KEY })
        throw firstError
      }
      return result
    },
    onSuccess: (r) => {
      setNotApplied(agentSpecNotRewritten(r))
      // Remove clears only stored halves: an environment-set Client ID stays.
      setClientId(envId ? (client.client_id ?? '') : '')
      setSecret('')
      setSecretClear(false)
      setFormKey(k => k + 1)
      setError(null)
      setPartialFailed(null)
      setUnreached({})
      onUnreached({})
      void qc.invalidateQueries({ queryKey: OAUTH_CLIENTS_QUERY_KEY })
      void qc.invalidateQueries({ queryKey: ['connections-status'] })
    },
    onError: (e: unknown) => {
      setPartialFailed(null)
      setError(e instanceof Error ? e.message : String(e))
    },
  })

  const trimmedId = clientId.trim()
  const idChanged = trimmedId !== (client.client_id ?? '') && !envId
  // A shared Client ID change waits for its secret: the id alone would pair
  // with each product's old secret, and an id with no fan-out would split the
  // group. Requiring the secret keeps every stored id/secret pair whole. A
  // retry after a partial shared save needs it too, or it would reach no peer.
  const needsSecret = shareAll && !!trimmedId && (idChanged || retryShared) && !secret && !envSecret && shareWith.some(peer =>
    peer.client_id_source !== 'env' && peer.client_secret_source !== 'env')
  const dirty = idChanged || secret.length > 0 || secretClear || retryShared
  // Only unsaved input is kept: a form nobody touched reads the stored id again.
  useEffect(() => {
    drafts.set(draftKey, dirty ? { clientId, secret, secretClear, unreached } : undefined)
  }, [drafts, draftKey, dirty, clientId, secret, secretClear, unreached])
  // Tell the page: while any form holds unsaved input, no card offers the
  // chat hand-off, which navigates away and would drop it.
  const reportDraft = useContext(OAuthDraftsContext)
  // A draft the page keeps outlives this form, so it stays reported: reopening
  // the form brings it back, and a hand-off meanwhile would still drop it.
  const leaving = useRef(false)
  leaving.current = dirty
  useEffect(() => {
    reportDraft(settingSlug, dirty)
  }, [reportDraft, settingSlug, dirty])
  useEffect(() => () => {
    if (!leaving.current || !drafts.get(draftKey)) reportDraft(settingSlug, false)
  }, [reportDraft, settingSlug, drafts, draftKey])
  const reportNotApplied = useContext(OAuthNotAppliedContext)
  useEffect(() => {
    reportNotApplied(settingSlug, notApplied)
    return () => reportNotApplied(settingSlug, false)
  }, [reportNotApplied, settingSlug, notApplied])
  /** Save what is unsaved. `notApplied`: it is stored, but new chats do not follow it
   *  yet, which stays the answer while there is nothing further to save. The form
   *  says so, as it does for a failure. */
  const save = async (): Promise<'applied' | 'notApplied' | 'failed'> => {
    if (needsSecret) return 'failed'
    const body: ConnectionOAuthClientSave = {}
    // A new secret always travels with the id it was typed next to, so no
    // write (this card's or another card's fan-out) can pair it with a
    // different stored id.
    if (idChanged || ((retryShared || secret) && trimmedId && !envId)) body.client_id = trimmedId
    if (secret) body.client_secret = secret
    else if (secretClear) body.client_secret_clear = true
    if (Object.keys(body).length === 0) return notApplied ? 'notApplied' : 'applied'
    try {
      return agentSpecNotRewritten(await saveMut.mutateAsync(body)) ? 'notApplied' : 'applied'
    } catch {
      return 'failed'
    }
  }

  return {
    clientId, setClientId, secret, setSecret, secretClear, setSecretClear,
    /** Changes when a save lands, to remount a secret field back to its stored state. */
    formKey,
    envId, envSecret,
    shareAll, setShareAll,
    dirty, needsSecret, save,
    saving: saveMut.isPending,
    remove: () => deleteMut.mutateAsync().then(() => true, () => false),
    removing: deleteMut.isPending,
    /** Something here is stored by the dashboard, so Remove has work to do. */
    removable: anyClient,
    error,
    /** Products a shared save did not reach, when that is what failed. */
    partialFailed,
    notApplied,
    /** The shared form reads Configured only when every product in its group is. */
    configured: client.configured && shareWith.every(peer => peer.configured),
  }
}

/**
 * The clients behind `slugs`, split the way the gateway stores them: the one the
 * form edits, the Google products it shares its Save with, and the products that
 * keep a form of their own. `fresh` reads them again on mount: a cached list does not
 * know what another tab saved.
 */
export function useOAuthClientGroup(slugs: string[], fresh = false) {
  const { data, isLoading, fetchStatus, error } = useQuery({
    queryKey: OAUTH_CLIENTS_QUERY_KEY,
    queryFn: ctx => frontUntilRead(ctx, api.connectionsOAuthClients),
    refetchOnMount: fresh ? 'always' : undefined,
  })
  const drafts = useContext(OAuthDraftValuesContext)
  // Products a shared Save or Remove has not reached yet. Their stored client
  // now differs from the form's, but they stay in the group until one does.
  const [missed, setUnreached] = useState<UnreachedProducts | null>(null)
  // In `slugs` order: the first listed slug is the one this part saves.
  const clients = slugs.flatMap(slug => (data?.clients ?? []).filter(c => c.slug === slug))
  // The form edits the first product the environment does not own, so an
  // environment-set Gmail does not lock the shared Google form.
  const primary = clients.find(c => c.client_id_source !== 'env' && c.client_secret_source !== 'env') ?? clients[0]
  // A form opened again goes on with the Save its draft was in the middle of.
  const unreached = missed ?? (primary && drafts.get(draftKeyOf(GOOGLE_ENTRY_SLUG, primary.slug))?.unreached) ?? {}
  // A Google product whose stored client differs from the one this part
  // shows (saved on its own before the products shared one form) gets its own
  // form, like a partly environment-owned one, and stays out of this
  // part's shared Save and Remove: they would overwrite or delete a client the
  // person never saw here.
  const ownForm = (c: ConnectionOAuthClient) => c !== primary && unreached[c.slug] !== (c.client_id ?? '') && (
    (c.client_id_source === 'env') !== (c.client_secret_source === 'env')
    || (c.client_id_source !== 'env' && !!c.client_id && c.client_id !== (primary.client_id ?? ''))
  )
  return {
    loaded: data !== undefined,
    /** A read is on its way, or waits for the network: what is loaded is from before it. */
    isFetching: fetchStatus !== 'idle',
    isLoading,
    error,
    clients,
    primary,
    shareWith: primary && isGoogleSlug(primary.slug) ? clients.filter(c => c.slug !== primary.slug && !ownForm(c)) : [],
    own: primary ? clients.filter(ownForm) : [],
    setUnreached,
  }
}
