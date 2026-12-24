// One page that uses the UI kit as an app would. Every call goes to this app's own server
// (example/server.mjs): `/connect/*` to ask for access, `/crew/v1/*` for the Crew API.
// The page holds no token. It holds the server's key, from the `#key=` of the address the
// server printed, and sends it in `x-kcui-key` with every call.
import { createCrew } from '@aws/kiro-crew';
import { useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';

// The kit's source, so the example needs no build of the kit first.
import '../src/styles.css';
import {
  ApprovalNotice,
  BotPicker,
  ChatView,
  ConnectButton,
  ConnectionStatus,
  CrewProvider,
  type ConnectAnswer,
  type ConnectRequest,
  useGrant,
} from '../src/index.js';

// sessionStorage is this tab's, for this origin (port included) only. The key leaves the
// address bar, so it is not in the history or a copied link.
const fromHash = new URLSearchParams(location.hash.slice(1)).get('key');
if (fromHash) {
  sessionStorage.setItem('kcui-key', fromHash);
  history.replaceState(null, '', location.pathname + location.search);
}
const KEY = sessionStorage.getItem('kcui-key');

/** fetch with the server's key on every call. */
const keyed: typeof fetch = (input, init) => {
  const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
  headers.set('x-kcui-key', KEY ?? '');
  return fetch(input, { ...init, headers });
};

async function post<T>(path: string, body?: unknown): Promise<T> {
  const res = await keyed(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  });
  if (!res.ok) throw new Error(`${path} answered ${res.status}`);
  return (await res.json()) as T;
}

/** What the page shows for the grant it has now: a way to connect, or the Bots and a chat. */
function Crew({ onConnected }: { onConnected: () => void }) {
  const grant = useGrant();
  const { refresh } = grant;
  // Like ConnectionStatus, read the grant again when the page comes back into view.
  useEffect(() => {
    window.addEventListener('focus', refresh);
    return () => window.removeEventListener('focus', refresh);
  }, [refresh]);
  const [bot, setBot] = useState<string>();
  // Every Bot opened so far keeps its own chat (and its unsent draft) and its conversation.
  const [opened, setOpened] = useState<string[]>([]);
  const [conversations, setConversations] = useState<Record<string, string>>({});
  const conversation = bot ? conversations[bot] : undefined;
  // Not connected yet, signed out or revoked: the page offers to connect (again).
  if (grant.problem === 'signed_out' || grant.problem === 'revoked') {
    return (
      <ConnectButton
        onConnect={() => post<ConnectRequest>('/connect/start')}
        onPoll={async (requestId) => (await post<{ answer: ConnectAnswer }>('/connect/poll', { request_id: requestId })).answer}
        onConnected={onConnected}
      />
    );
  }
  // Keep the chat mounted during a pause so it does not drop what the person was writing.
  if (!grant.data && !grant.problem) return null;
  return (
    <>
      <BotPicker
        value={bot}
        onChange={(next) => {
          setOpened((list) => (list.includes(next) ? list : [...list, next]));
          setBot(next);
        }}
      />
      {/* Switching Bots hides a chat instead of unmounting it, so its draft survives. */}
      {opened.map((name) => (
        <div key={name} hidden={name !== bot}>
          <ChatView
            bot={name}
            conversation={conversations[name]}
            onConversation={(id) => setConversations((all) => ({ ...all, [name]: id }))}
          />
        </div>
      ))}
      {conversation && <ApprovalNotice key={conversation} conversation={conversation} />}
    </>
  );
}

function App() {
  // A new client after connecting makes every hook read again, now with the server's token.
  const [generation, setGeneration] = useState(0);
  const crew = useMemo(() => createCrew({ baseUrl: location.origin + '/crew', fetch: keyed }), [generation]);
  return (
    <CrewProvider crew={crew}>
      <ConnectionStatus />
      {/* The key starts the page over after a reconnect: no Bot or conversation from before. */}
      <Crew key={generation} onConnected={() => setGeneration((n) => n + 1)} />
    </CrewProvider>
  );
}

createRoot(document.getElementById('root')!).render(KEY ? <App /> : <p>Open the address this server printed.</p>);
