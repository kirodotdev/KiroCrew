// Runs against a real gateway. Set CREW_BASE_URL and CREW_OWNER_TOKEN (the
// owner's Bearer credential; never printed). Without them every test is skipped.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  createConversation,
  createCrew,
  CrewApiError,
  deleteConversation,
  getCapabilities,
  getConversation,
  getInfo,
  listArtifacts,
  listBots,
  listChats,
  listConversations,
  listModels,
  listOwnerApprovals,
  listOwnerGrantRequests,
  listOwnerGrants,
  unwrap,
} from '../src/index.js';

const baseUrl = process.env.CREW_BASE_URL;
const token = process.env.CREW_OWNER_TOKEN;
const skip = !baseUrl || !token ? 'set CREW_BASE_URL and CREW_OWNER_TOKEN' : false;

test('read operations answer the shapes the spec gives', { skip }, async () => {
  const { client } = createCrew({ baseUrl, token });
  const models = unwrap(await listModels({ client }));
  assert.equal(models.object, 'list');
  const info = unwrap(await getInfo({ client }));
  assert.equal(typeof info.api_version, 'string');
  const capabilities = unwrap(await getCapabilities({ client }));
  assert.equal(typeof capabilities, 'object');
  const pages: Array<[string, { data: unknown[] }]> = [
    ['listBots', unwrap(await listBots({ client }))],
    ['listChats', unwrap(await listChats({ client }))],
    ['listArtifacts', unwrap(await listArtifacts({ client }))],
    ['listOwnerGrants', unwrap(await listOwnerGrants({ client }))],
    ['listOwnerGrantRequests', unwrap(await listOwnerGrantRequests({ client }))],
    ['listOwnerApprovals', unwrap(await listOwnerApprovals({ client }))],
  ];
  for (const [name, page] of pages) {
    assert.ok(Array.isArray(page.data), `${name}: data is a list`);
    console.log(`${name}: ${page.data.length}`);
  }
});

test('a conversation is created, read, listed and deleted', { skip }, async () => {
  const { client } = createCrew({ baseUrl, token });
  const made = unwrap(await createConversation({ client, body: { metadata: { by: 'crew-sdk' } } }));
  assert.equal(made.object, 'conversation');
  const read = unwrap(await getConversation({ client, path: { conversation_id: made.id } }));
  assert.equal(read.id, made.id);
  const list = unwrap(await listConversations({ client }));
  assert.ok(list.data.some((c) => c.id === made.id));
  const gone = unwrap(await deleteConversation({ client, path: { conversation_id: made.id } }));
  assert.equal(gone.deleted, true);
  console.log('conversation: created, read, listed, deleted');
});

test('no credential is the typed 401', { skip }, async () => {
  const { client } = createCrew({ baseUrl });
  const result = await listModels({ client });
  assert.throws(
    () => unwrap(result),
    (error: unknown) => error instanceof CrewApiError && error.status === 401 && typeof error.code === 'string',
  );
  console.log(`no credential: ${result.response?.status}`);
});
