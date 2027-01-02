# Your own providers on the Strands harness

The Strands harness can talk to model vendors with your own key and base URL. You
keep a list of providers in **Settings > Agent Harness > Strands > Your providers**,
and each chat picks one of them in its model picker as `<provider>/<model>`. A chat
can switch to another provider at any time; the next turn starts the harness on it.

The design and its security rules are in
[rfc-strands-user-providers.md](../request-for-change/rfc-strands-user-providers.md).

## Before you start

The Strands harness must be installed: Settings > Agent Harness lists Strands with
its install commands (the Strands CLI from npm and a Python 3.10+ environment with
`strands-harness`). Pick Strands as the harness there.

## Add a provider

1. Open **Settings > Agent Harness**, expand **Strands**, and find **Your
   providers**.
2. Press **Add provider**.
3. Pick a **Preset** (see [Presets](#presets)), or **Custom** for any other
   vendor, relay or local server.
4. Give it a **Name**: lowercase letters, digits and dashes, up to 32 characters.
   It cannot be a built-in Strands provider name (`openai`, `anthropic`,
   `bedrock`, `bedrock-mantle`, `google`, `ollama`, `litellm`). The model picker
   shows the name as `<name>/<model>`.
5. Check the **API format**, the way the harness talks to the vendor:

   | API format | For |
   |---|---|
   | OpenAI Responses | vendors with an OpenAI-compatible `/responses` endpoint |
   | OpenAI Chat Completions | vendors with an OpenAI-compatible `/chat/completions` endpoint |
   | Anthropic Messages | vendors with an Anthropic-compatible `/v1/messages` endpoint |
   | Amazon Bedrock, Bedrock Mantle | Bedrock, with a Bedrock API key and a region |
   | Google Gemini | Gemini, with a Gemini API key |

6. Fill in the **Base URL** for the first three API formats. It must be `https://`.
   Plain `http://` is accepted only for a server on this machine (`localhost`,
   `127.0.0.1`, `::1`). The URL may have a path; it may not have a user name,
   password or `#` fragment. For the Anthropic format, leave off the trailing `/v1`:
   the client adds `/v1/messages` itself.
7. Paste the **API key**. It is stored in **Settings > Secrets** as
   `STRANDS_P_<name>_KEY`, or the next free `STRANDS_P_<name>_KEY_<n>`: a save never
   overwrites a key already in Secrets, and the provider list keeps only the `secret://`
   reference. The key is never shown again; use **Replace** to change it. You may
   leave it empty only for a server on this machine that needs no key.
8. List the **Models**, one model id per line, as the vendor names them.
9. Press **Save**.

Saving refuses a base URL or key that breaks these rules, and says which field to
fix. The refusal never repeats the URL or the key.

## Extra headers

Some relays want one more header beside the API key, such as a tenant id or a
second token. For the three API formats with a base URL, the editor's
**Extra headers** takes up to 8 of them:

- The **name** is letters, digits and dashes, up to 64 characters, and each name
  appears once. Names the key or the client already sets are refused:
  `Authorization`, `Proxy-Authorization`, `x-api-key`, `api-key`, `Cookie`, `Host`,
  `Content-Type`, `Content-Length`, `Transfer-Encoding`, `Connection`,
  `Keep-Alive`, `TE`, `Trailer`, `Upgrade`, and any name starting `anthropic-`,
  `openai-`, `x-stainless-`, `proxy-` or `sec-`.
- The **value** is stored in **Settings > Secrets** as
  `STRANDS_P_<name>_HEADER_<n>` and the entry keeps only its `secret://`
  reference. It is never shown again, never logged, and never reaches the
  agent's shell. It must be one line of printable ASCII, up to 4096 characters.

Each chat request and Test connection send the headers to the base URL only.
They never follow a redirect.

## Presets

**DeepSeek** is available as a verified preset (`openai-responses` at
`https://api.deepseek.com`). Other vendors remain reachable through **Custom**
until their live checks have passed.

A preset fills in the API format, the base URL and suggested models, so a vendor takes
only a key. Some presets offer a second base URL (for example a vendor's
international or China endpoint); press **Use …** under the base URL to switch.

A preset is listed only after Kiro Crew ran a real check against that vendor: a
chat turn with two tool calls approved through Crew's gate, and a second turn
that reads the history back. Each preset shows when it was last checked and on
which Strands release. A preset not checked on the last two Strands releases says
**Not checked on this Strands release yet**; it may still work, and Test
connection tells you.

A vendor with no preset still works through **Custom** when it offers one of the
three API formats.

## Test connection

Each saved provider on one of the three base-URL API formats has **Test connection**.
(A Bedrock or Gemini entry has none; start a chat on it to check it.) It sends one
small request with a test tool to the provider's base URL, on its own API format, with the first model in
its list. That catches a wrong key, a model-id typo, the wrong API format, or a request
field the vendor refuses, before a chat hits it.

The test checks the base URL first, never follows a redirect, and gives up after
10 seconds. It shows only a short reason, never the vendor's reply:

| Reason | What to do |
|---|---|
| The vendor refused the key | Check the key, or press Replace |
| The vendor does not know this model | Check the first model id |
| The vendor refused a request field | Switch the API format to OpenAI Chat Completions |
| The model did not call the test tool | Pick a model that supports tools |
| The base URL sends a redirect | Use the address it redirects to |
| Could not reach the base URL | Check the address, your network and `HTTPS_PROXY` |

A base URL on this machine skips the environment proxy. Any other base URL uses
`HTTPS_PROXY` when it is set.

## Fetch models

When you edit a saved provider on one of the three base-URL API formats, the
**Models** field has **Fetch models**. It asks the provider's base URL for its model
list (`GET <base URL>/models`; on the Anthropic format, `/v1/models`) with the saved
key, under the same rules as Test connection: the base URL is checked first, a
redirect is never followed, and it gives up after 10 seconds.

The ids the vendor lists are added under the ones already typed, so nothing you typed
is lost. Only ids Save accepts are kept (letters, digits and `. _ : / @ - [ ]`, up to
200 characters), and the list stops at 50 models, the most one provider holds; the
card says so when the vendor listed more. Nothing is saved until you press **Save**,
and you can delete the ids you do not want first.

Fetch models uses the saved base URL and key. After you change either, press Save
before you fetch. A vendor that answers 404 does not list its models; type the ids in.

## Bedrock

Bedrock can be a list entry too, for example to keep two regions or two accounts
side by side:

1. Add a provider with the **Amazon Bedrock** API format (or **Bedrock Mantle** for
   Bedrock's OpenAI-compatible endpoint).
2. Paste a **Bedrock API key**, created in the Bedrock console, as the API key.
3. Fill in the **Region**, for example `us-east-1`.
4. List the Bedrock model ids you want, for example
   `us.anthropic.claude-sonnet-4-5-20250929-v1:0`.

The agent's sandbox hides your AWS profile and SSO files from the Strands child,
so a Bedrock entry needs its own API key and region.

## Remove a provider

**Remove** takes the provider out of the list. A chat that still uses it is
refused at its next start, with a message that names the provider. The key and
any header values stay in Settings > Secrets. When nothing else uses them, the
card offers **Delete key**.

## Where it is stored

The list is `agent.strands_providers` in `config.json`. Each entry has `id`,
`preset`, `wire`, `base_url`, `key` (a `secret://` reference), `models`, for
the Bedrock wires `region`, and `headers` (header name to `secret://` reference). An agent cannot propose a change card for this
setting: a new base URL would send your key to that host, so only you add or edit
an entry. The built-in settings `agent.strands_provider`,
`agent.strands_model` and `agent.strands_env` keep working as before; a chat on a
list entry does not use them.
