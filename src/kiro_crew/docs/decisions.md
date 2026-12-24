# Decisions

The decision model can answer seven questions about a sampled conversation or a short desktop task. Six of them have to be switched on separately. The last one, how big a request is, needs only the Decisions switch.

**Which skill to load.** The decision model receives a short message excerpt and a menu of eligible skill names and descriptions. Its valid answer changes the selected skill; a timeout or failed request keeps the normal trigger-matching result.

**Which model answers a chat message.** The decision model judges how hard the message is -- simple, medium or complex -- and the chat runs on the model you mapped that level to. This happens only while the session is not pinned to a model: its model is **Auto (decision model)**, which a session left on the plain `auto` model also is while the Decisions switch is on. A timeout, a failed request, or a model your account cannot run leaves the chat on the model it was already using. See [Letting the decision model pick the model](#letting-the-decision-model-pick-the-model) below.

**What a mid-turn message does.** The decision model judges whether a message you send while the assistant is still working should steer that turn or wait for the next one. This happens only for a message you send with **Auto (decision model)** on the send button. If Kiro Crew asked the decision model and the call timed out, failed with an error, or came back with an answer that was not one of the two, the message is queued, so you can still dismiss it and send it again as a steer. Any other refusal steers, which is what the send button has always done. That includes a decision provider that refuses the request without sending it to the model, and a request that stops because no usable API key is set. See [Letting the decision model choose steer or queue](#letting-the-decision-model-choose-steer-or-queue) below.

**Which recalled memories reach the prompt.** When the assistant asks its own memory a question, the decision model says which of the closest matches are worth putting in the prompt. This happens only while the recalled-memory switch under the Decisions switch is on. A timeout or a failed request keeps every match the search found. See [Choosing which recalled memories come back](#choosing-which-recalled-memories-come-back) below.

**Whether a watching loop should wake its session.** An auto-nudge loop wakes its session on every cycle. A judge reads what the loop's watched targets produced since the last cycle and says whether this cycle is worth a turn. A timeout or a failed request wakes the session, as the loop always did. See [Letting a judge skip a quiet loop cycle](#letting-a-judge-skip-a-quiet-loop-cycle) below.

**Which step comes next in a short desktop task.** When you ask the Mac's desktop agent for a short task in one app, the decision model picks each step, so it is done in seconds. A slow model, a failed request or an unsure answer leaves the task to the agent, or stops it before a step that may be hard to undo. See [Doing short desktop tasks fast](#doing-short-desktop-tasks-fast) below.

**How big a request is.** Before the agent starts on a request, the decision model says whether it has parts that can run at the same time or is one piece of work. A clear answer becomes one line the agent reads with your request, so it knows when to start several sub-agents or workers together. It is a hint and decides nothing: the agent goes by the work it finds. With no decision model, or with an unsure, late or failed answer, the agent works the size out by itself. This one needs only the Decisions switch. See [Sizing a request](#sizing-a-request) below.

The first six are off by default. Turning on the Decisions switch does not start any of those six: skill selection also needs `skills.max_triggered` above zero, model routing also needs a session that is not pinned to a model, mid-turn handling also needs you to pick **Auto (decision model)** on the send button, and memory narrowing also needs its own switch under the Decisions switch. The wake judge runs only on a loop that names its own wake brief, or on every screened loop once its own switch under the Decisions switch is on. The desktop agent's short tasks need a switch of their own.

## What changes

Three things use the decision model: automatic skill selection, which model answers a chat message, and -- only if you pick it on the send button -- what happens to a message you send while the assistant is still working (see "Letting the decision model choose steer or queue" below). Skill deduplication and scheduled notifications do not change. Mandatory skills, custom-agent exclusions, project access rules and the automatic skill limit still apply. Scheduled jobs, sub-agents (unless `decisions.model_route_derive` is on, see the sub-agent switch below), sessions running on a connected crew, anything an app sends, and a queued turn restored after a restart are never routed -- each already has its own model setting, and nobody is watching what those cost at the moment they run. A turn a conductor session delivers into a routed chat is routed like one you typed.

| State | Skill selection |
|---|---|
| Disabled | Normal trigger matching |
| Enabled, outside the sample | Normal trigger matching |
| Enabled, sampled, valid answer | The decision model's selection |
| Timeout, refusal or invalid answer | Normal trigger matching |

A valid answer can choose one skill or explicitly choose none. Choosing none is not a failed request. There is no shadow mode that asks the decision model only to discard its answer.

## Configure before enabling

Use Settings > Developer > Feature Previews for the Decisions switch. Four of the things the decision model can do need a switch of their own, underneath it, and each starts off even for someone who already had the main one on: **Also send sub-agent tasks so the decision model can pick their model**, **Also send the conversation and tool-call inputs so the decision model can score compaction**, **Also send snippets of recalled memories so the decision model can drop the ones that do not help**, and **Also send what a loop reads from the session or pull request it watches**. Turning the main switch on alone gives you automatic skill choice, the mid-turn send mode, the size estimate for each request and help with the agent's browser steps; the decision model gets nothing for the other four until you turn their own switch on, because each sends a category of your content the main switch never described. The last of them does not cover everything a watching loop sends: a loop with wake or quiet conditions of its own is judged by your model provider, which your sessions already use, even while that switch or Decisions is off, unless the decision model is chosen under **Who decides whether to wake**. The browser is the exception: its two switches, **Send outlines of the agent's browser tab** and **Also send screenshots of the agent's browser tab** on the **Browser steps: pick and check** panel, start on. So with the main switch alone, the agent's browser steps also send the title and outline of its tab, where a field with no label is named by what it holds (in Fast mode, also what the agent gave the run, up to 3,000 characters of the page text on screen, any parts of the page the agent names, and, in a run that picks the elements it acts on, the page's controls with what its form fields hold), and screenshots of it to a decision model that takes images. Screenshots to a SageMaker endpoint start off. While the switch is on and the decision model gets nothing from dashboard chats, its row says why: no model is chosen, the share is 0%, the address changed, your administrator does not allow the model, it is not available now, or a local model is not ready or did not start. The line under the switch says which of the two turning it on also starts, and, once it is on, which are on. At a share of 0% nothing is sent, and the line says so instead; raise the share, and the browser's two switches count again as they are set. A browser switch you turn off stays off when you turn the main switch off and on again. Each one shows on its point's panel only while the main switch is on and your consent still holds for the address in force. A Settings search result for one of them opens that panel. The sub-agent switch sits on the **Model for the turn's difficulty** panel and shows only while `decisions.model_route_derive` is on in `config.json`: then a sub-agent started without a model of its own has its model picked from the task the agent wrote for it. It records your consent in `decisions_consent.json` in the gateway's data directory, so it applies across devices. That file is deliberately separate from `config.json`: an agent can edit `config.json`, and an agent must not be able to switch on the sending of your own messages. Only the dashboard owner can flip the switch. The card shows the address messages would be sent to, and your consent is recorded for that address: if `provider.endpoint` is changed later, nothing is sent to the decision model until you turn the switch off and on again. A switch you turn on in a tab that still shows the old address is refused, and the tab then shows the new one. A text that hides part of itself behind more than 16 levels of JSON escapes cannot be checked, so that part is left out, marked `[escaped too deep to read]`, and the rest of the request goes. An older backend without this switch keeps it disabled.

The remaining settings live in `config.json`:

The configuration shape is:

```json
{
  "decisions": {
    "bucket": 10,
    "history_budget_chars": 2000,
    "model_route": {
      "simple": "claude-haiku-4.5",
      "medium": "claude-opus-4.8",
      "complex": "claude-opus-5.5"
    },

    "provider": {
      "endpoint": "https://api.typesafe.ai/v1/systemone",
      "api_key": "secret://TYPESAFE_API_KEY",
      "model": "jev-latest",
      "timeout_ms": 1000
    }
  }
}
```

Create the API-key secret through the existing [secrets vault](secrets-vault.md) under the name `TYPESAFE_API_KEY`; that is the only vault entry this feature reads. The key is sent only to the endpoint your consent was recorded for (and never to a literal loopback IP such as `127.0.0.1` or `[::1]`; the name `localhost` counts as remote and does receive the key). The reference above is a placeholder, not a working key.

`bucket` chooses a percentage of sessions. It is a fixed sample, not a random draw per message. A session stays selected or unselected while its key and bucket remain unchanged. `0` samples none and `100` samples all otherwise eligible sessions. Its default is `100`, so with the switch on and no `bucket` set, every otherwise-eligible session is sampled. A value that is not a whole number reads as `0`, so a typo never widens the sample.

`history_budget_chars` bounds how much of the conversation so far is sent with one decision, in characters, on top of the current message. **Its default is `2000`, about the last two or three turns.** It is only what the decision ASKS for: your consent records a ceiling of its own, the smaller of the two is what goes, and that ceiling is `0` until you set one, so a fresh install still sends your new message alone. Inside the ceiling, earlier user and assistant turns are added newest first until the budget is spent, with the last one admitted clipped to fit. That clip never ends inside a key: a key there is left out, or sent whole and then refused by the credential check, as a key in your message is. At most the 20 most recent turns are read, so a budget far above a few thousand characters stops adding turns. Tool output is never sent, by any of the features on this page. A value that does not parse reads as the default, and your consented ceiling clamps that too, so a typo never sends more than you reviewed.

This ceiling does not govern compaction scoring, which is a separate switch and sends a whole transcript when you turn it on — see [Measuring what a compaction should keep](#measuring-what-a-compaction-should-keep) below.

This setting alone does not permit the transfer. Your consent record holds a **ceiling** for it, and Kiro Crew sends the smaller of the two. Lowering the setting works on its own; raising it above the ceiling does nothing until you consent again with the larger figure. The reason is that `config.json` can be written by an agent working on your machine, while the consent record cannot: if the permission lived only in the settings file, an agent reading your conversation could raise it and send that conversation. A consent recorded before this ceiling existed has no figure in it, which reads as `0` — so an upgrade never starts sending your earlier turns.

`model_route` says which model answers a message at each difficulty level. **Every level starts empty, which means "leave it alone".** No model is named for you on purpose: accounts differ in which models they are offered, and a name you cannot use would fail on the first message rather than when you set it. The block above is the example to copy from — put in the ids your own model picker shows.

An empty level does not turn the feature off. The decision model is still asked, the answer is still recorded, and the reply still shows it — it reads `complex → (unpinned)`. The message runs on your own model: the one the chat was on before routing ever moved it, so an earlier message routed to a cheap level does not keep this one there. That is on purpose: you can watch which level your messages land in for a while, and then pin only the levels worth moving. Kiro Crew can only move a chat back to a model it can name, so a chat whose model your backend never reported stays where it is.

The three keys above are the only ones read; anything else is ignored. `auto` means the same as empty. If you name a model your account cannot run, that message also stays put, and the log below says which of the two happened, so nothing is dropped silently.

This setting alone changes nothing: a chat is only routed while it is not pinned to a model (see [Letting the decision model pick the model](#letting-the-decision-model-pick-the-model)).

`skills.max_triggered` must be greater than zero to allow automatic selection. Its default is zero, which disables automatic selection even when the Decisions switch is on. The decision model selects at most one skill and does not raise that limit.

After setting the provider and sampling values, enable the switch only if the data transfer below is acceptable. Turn it off to return to normal trigger matching. Old `preview` and per-point mode values do not enable this new behavior.

## When your administrator limits decision models

Your administrator's policy can turn decision models off entirely, or allow only some of them.

When decision models are turned off for the dashboard, the Decisions card shows only a notice that your administrator's policy turned them off there. A policy can treat other surfaces, such as Slack and other channels, differently, so the notice does not say what is sent or what runs for them.

An administrator can also refuse one decision while the others stay on: its row then reads **Not allowed**, its panel says so, and dashboard chats send nothing for it whatever its switch reads. When only some models are allowed, each model that is not allowed is still listed under **Decision model**, greyed out with "Not allowed by your administrator.", and cannot be chosen. A model that is not allowed is sent nothing wherever your administrator's policy refuses it, even if you chose it earlier or wrote its address into `config.json` by hand. A consent you gave stays recorded and counts again if your administrator later allows that model. **No model** is always available. An address of your own that you set in `config.json` (`decisions.provider.endpoint`) is not one of the listed models, so this list does not limit it; turning decision models off entirely still does.

In the LTS edition, Jev hosted by TypeSafe is always off, and so is any address of your own: neither is ever sent anything, whatever the policy or `config.json` says. The other models (the local models, SageMaker and Cloudflare Clef) work unless your administrator's policy turns them off.

The hosted provider's API key field is part of that provider's entry under **Decision model**: choose **Jev, hosted by TypeSafe** and the field appears beneath it.

## Using Cloudflare Clef

Cloudflare's Clef decision model on Workers AI answers the same questions in the same format as Jev, so it works as the Decisions provider. Cloudflare wraps its answer in a `result` object, and Kiro Crew reads either shape. A failure reply carries no `answers` and is refused like any other unusable answer, and nothing from it is logged.

Set `provider` in `config.json` by hand (the Decision model picker only offers Jev and local models), using your own Cloudflare account id. On Linux, where Kiro Crew's sandbox protects `config.json`, an edit made outside the dashboard does not take effect on its own: Settings > Security shows the changed keys, and you choose **Apply** to start using it or **Discard** to put back the version Kiro Crew last saved. The same goes for every hand edit in this page.

```json
{
  "decisions": {
    "provider": {
      "endpoint": "https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/run/@cf/cloudflare/clef-flash",
      "api_key": "secret://TYPESAFE_API_KEY",
      "model": "clef-flash",
      "timeout_ms": 3000
    }
  }
}
```

- `model` must be `clef` or `clef-flash`, matching the model in the endpoint path (`@cf/cloudflare/clef` or `@cf/cloudflare/clef-flash`).
- Store a Cloudflare API token that can run Workers AI in the [secrets vault](secrets-vault.md) under `TYPESAFE_API_KEY`. The name is fixed, whichever provider the key belongs to. It is sent as `Authorization: Bearer <token>`.
- In the LTS edition Clef counts as its own model only at exactly this address, with your 32-character account id and `model` matching the path; any other address is refused like an address of your own.
- Changing the endpoint withdraws your consent: turn the Decisions switch off and on again on the card, which shows the Cloudflare address you are agreeing to send messages to.
- Pricing, rate limits and latency are Cloudflare's; see the [Clef model page](https://developers.cloudflare.com/workers-ai/models/clef/). Kiro Crew keeps its connection to the provider open between decisions, so only the first decision after a quiet spell pays the connection set-up (over a second to Cloudflare's API); raise `timeout_ms` if that one, or a busy model, times out, and remember that a slow answer only means the decision falls back.

## Using a model on Amazon SageMaker

A System One model you host yourself on an Amazon SageMaker real-time endpoint can answer decisions. The endpoint's container must accept the same JSON body Jev does (`/v1/systemone`) on SageMaker's `/invocations` route and answer with the same JSON. This is off unless you set it.

The easy way is the Decisions card. Under **Decision model**, choose **Your SageMaker endpoint** and type three things:

- **Endpoint name**, as SageMaker shows it: letters, digits and hyphens, up to 63 characters.
- **AWS region**, such as `us-west-2`.
- **AWS profile**, optional: a profile name from your AWS config files. Leave it empty to use the default AWS credentials. A name your AWS config files do not have is refused.

**Test connection** sends the endpoint one short fixed question, with no message of yours in it, and shows how long the answer took or why there was none. **Use Your SageMaker endpoint** saves it. Kiro Crew builds the `sagemaker://` address itself from the three fields, so the card cannot be used to send decisions anywhere but a SageMaker endpoint. Only the dashboard owner can do either, and both are written to the audit log. Choosing the endpoint, or changing any of the three fields, stops sending until you turn the Decisions switch off and on again. If `boto3` is missing, the card says so and shows the install command.

You can also set `provider` in `config.json` by hand (on Linux, apply the edit in Settings > Security, as above). The card then shows the endpoint selected with its three parts:

```json
{
  "decisions": {
    "provider": {
      "endpoint": "sagemaker://my-argus-endpoint?region=us-west-2&profile=research",
      "model": "argus-9b",
      "timeout_ms": 8000
    }
  }
}
```

- `endpoint` is `sagemaker://<endpoint-name>?region=<aws-region>`, with an optional `&profile=<aws-profile>` naming a profile from your AWS config files. Without `profile` the usual AWS credential chain is used (environment, config files, instance role). Nothing else may appear in the address; anything else is refused.
- The request is SageMaker's `InvokeEndpoint`, signed with your AWS credentials (SigV4). No API key is read and `api_key` is ignored. The credentials need `sagemaker:InvokeEndpoint` on that endpoint only.
- Install `boto3` (`pip install "boto3>=1.34,<2"`) in the environment Kiro Crew runs in. Without it each decision fails with a clear error and falls back.
- `timeout_ms` is the budget for the whole decision. A throttled or not-ready answer is retried, at most 3 attempts in total, and only while the budget has time left; a timeout is not retried. Set it with the endpoint's latency in mind.
- Changing the endpoint name, the region or the profile withdraws your consent, the same as changing any other endpoint: turn the Decisions switch off and on again.
- Requests always go to `runtime.sagemaker.<region>.amazonaws.com` (`.amazonaws.com.cn` in China regions), even if `AWS_ENDPOINT_URL` or your AWS config names another endpoint. An organisation's endpoint allow or deny list is checked against that host. The isolated AWS partitions are not supported.
- A request that carries images (`assets`) or a Box question sends the custom attribute `TypeSafe-Danger-Zone-Images=true` in place of the HTTP header of that name, because `InvokeEndpoint` carries no other headers. Images travel inline as `data_base64` (PNG or JPEG, at most 16 MiB each), and the whole request must stay under SageMaker's 25 MB limit; a larger one is refused before it is sent. A SageMaker endpoint gets the same screenshots and Box questions the hosted service gets: the browser sends them only while **Also send screenshots of the agent's browser tab** (under **Browser steps: pick and check** on the Decisions card) is on, so the model behind the endpoint must read images and answer Box. For a SageMaker endpoint that switch starts off: turn it on yourself to send screenshots there.
- Errors name the cause without quoting your messages, images or credentials: no credentials, AWS refused the credentials, no endpoint by that name in that region, the endpoint is not ready, still throttled after every attempt, a timeout, or the container's error status.

## Running a model on this machine

Instead of Jev, decisions can be answered by an open-weight model running on your own machine. It speaks the same request format as Jev, so every feature on this page works with it, and **nothing a decision point collects leaves the machine**. Pick it under **Decision model** on the Decisions card. The card offers three models and marks the one your machine's memory suits:

| Model | Accuracy vs Jev | Hard decisions vs Jev | Memory it uses | Recommended from | Time per decision (CPU) |
|---|---|---|---|---|---|
| Plumb-4B | about 103% | about 109% | about 15 GB | 60 GB total | about 2.4 s, up to 32 s |
| Strands Decider v2 E2B | about 101% | about 104% | about 10 GB | 39 GB total | about 1.1 s, up to 3.4 s |
| Laya | about 67% | about 47% | about 6 GB | 24 GB total | about 0.2 s, up to 0.5 s |

"Accuracy vs Jev" is how many of Jev's correct answers the model also got right on the 231 public items of [JevBench](https://github.com/fstandhartinger/jevbench), measured on a 10-core CPU with no GPU unless noted below. On a Mac with Apple silicon each model runs on the Mac's GPU when it can, which is usually faster than the CPU times in the table. Strands Decider v2 E2B was measured on an 8-vCPU machine with bf16 instructions (AMX), and its times are for the requests Kiro Crew itself sends, so they do not compare directly with the other rows. On a Mac with Apple silicon it runs on the GPU in bfloat16 when it can, with the memory shown. On a CPU where it finds no bf16 instructions, it runs in float32 on a machine with at least 28 GiB (30 GB), using about 20 GB once loaded and up to about 29 GB while it loads. On Linux it also needs 28 GiB (30 GB) free when it starts, which the card does not check. On such a machine the card shows about 29 GB for it and recommends it only with at least 118 GB, rather than the figures in the table. Below that, in a Linux container or service limited to less than 28 GiB, under cgroup v1, and on any Windows PC, it runs in bfloat16, which keeps the memory shown. On a CPU that really has no bf16 instructions, such as an Apple M1's, that is several times slower and can miss the 5 second wait. On a busy M1 it missed every one. A Mac with Apple silicon that can't use its GPU runs on its CPU and follows the same rules, but the card there still shows the figures in the table. The card recommends a model only on a machine with at least four times its memory, so running it leaves the rest for your other sessions. Below 24 GB the card recommends hosted Jev. You can still pick Strands Decider on a smaller machine where it runs in float32: on a 39 GB machine it then takes about half the memory once loaded, and about three quarters while it loads.

A running local model keeps its memory the whole time, not only while it answers, and the card says how much. That memory is gone for everything else on the machine: when free memory runs low Kiro Crew runs fewer subagents at once, and other software you have open can slow down. Pick **No model** to give it back.

A local model is slower than Jev, and each decision point waits only a few seconds for an answer. A slower answer is skipped and the point does what it does without the decision model, so a slow model makes fewer decisions, not worse ones. Three points do wait in front of you: picking the model for a turn, placing a message you send mid-turn, and [sizing a request](#sizing-a-request). With Plumb-4B or Strands Decider v2 E2B each of the first two can add up to 5 seconds, and up to 2 seconds with Laya. Sizing adds at most 1.5 seconds, and Plumb-4B is not asked about a message you sent. **Browser steps: pick and check** waits only half a second for each pick or check, so with Plumb-4B or Strands Decider v2 E2B, whose typical time is longer, the model is not asked to pick or check: the agent's browser steps work as they do without a decision model. Fast mode still asks it, and waits longer for each move, up to the model's own limit (5 seconds for Plumb-4B). The accuracy figures on the card were measured with no time limit, and the answers that take longest are mostly the hard ones, so treat them as an upper bound: with its 5-second limit, Plumb-4B skips many of the long, hard decisions its "hard" figure counts. To stop a local model, pick **No model** and press **Use no model**: nothing is sent to a decision model, the server stops, and the built-in rules decide, except where the small model judges a watching loop. Turning the Decisions switch off does not stop it: the server keeps its memory and starts again with the gateway, it just receives nothing. Only **No model** stops it. Plumb-4B is the better choice for the background points (recalled memories, compaction scoring); Strands Decider v2 E2B comes close to its accuracy and, in bfloat16, uses two thirds of its memory. Laya is fast enough for everything but misses more of the hard judgements.

You do not install or start anything yourself. When you press **Use** and the model's name (for example **Use Laya**), Kiro Crew does it and the card shows each step:

1. **Download.** The model files come from Kiro Crew's own model CDN: about 8.4 GB for Plumb-4B, about 10.3 GB for Strands Decider v2 E2B, about 0.85 GB for Laya, which keeps only its English checkpoint. Each file is checked against a SHA-256 fixed in Kiro Crew before it is used, so a changed file is refused rather than run. An interrupted download resumes where it stopped.
2. **Install.** A Python 3.12 environment of about 1 GB is built for the model with `uv`, from a lock that pins every package to the version the card's figures were measured with. On Linux, PyTorch comes from its CPU-only index. This happens once per model and takes a few minutes.
3. **Start.** The model's server starts in the background, sandboxed, and listens on `127.0.0.1` only. The card says **Running on this machine** once it answers.

The weights, with their license and notice files, live under `~/.kiro/crew/decisions/models/<model>/`; the model's software and its log live under `~/.kiro/crew/run/decisions/<model>/`. The server runs for as long as Kiro Crew does: it stops when you switch to another model and when the gateway exits, and starts again when the gateway does. If it exits on its own it is restarted a few times; if it keeps failing, the card shows why, with the end of the server's log, and a **Try again** button. **Remove <model> download (<size>)** under a model you are not using deletes its files and environment to give the disk space back.

What changes when you switch:

- The card writes `provider.endpoint` as `http://127.0.0.1:<port>/v1/systemone`, together with the model and a longer `timeout_ms`. Kiro Crew picks the port: the model's usual one, or a free one when something else holds it. The card never takes an address or a port from you, so the dashboard cannot be used to send decisions somewhere else.
- **Your Jev API key is not sent** to a local address. Only a literal loopback address counts as local: an address written with the name `localhost` is treated like any other server and gets the key.
- If the Decisions switch was on, it stays on for the local address. Switching back to Jev does the opposite: nothing is sent until you turn the switch off and on again, because that is the direction that starts sending to TypeSafe.

Your other settings, including the recorded scopes, are unchanged.

## Letting the decision model pick the model

Open the model picker under the chat box and choose **Auto (decision model)**. The entry appears only when the Decisions switch is on and your organisation allows the feature, so if you do not see it, turn the switch on first. A chat left on the plain `auto` model needs no pick: while the Decisions switch is on, the composer shows it as **Auto (decision model)** and it is routed too.

That alone gets you the reading: each message is judged and the reply says which level it landed in, while every level is still unpinned so nothing moves. Fill in `model_route` above when you want messages actually routed — each level you pin starts taking effect on the next message.

From then on, each message you type is judged once, and a message whose level you have pinned is answered by that model. A message that needs a plan or a trade-off can go to a stronger model; a rename or a lookup can go to a cheaper one. A level you have not pinned is reported and left alone.

**This can cost more.** Routing a message to a stronger model spends more than staying on your usual one. You chose that when you picked **Auto (decision model)**, and you can undo it in one click: pick any model in the same picker and the routing stops immediately. Picking a model by hand is never overridden -- it is your answer to the same question the decision model was being asked.

A few things worth knowing. The choice belongs to one chat, not to the whole app. Picking **Auto (decision model)** puts the chat on `auto`, so after a gateway restart it keeps routing for as long as the Decisions switch is on; pinning any model in the picker is the way to opt a chat out. Only the dashboard owner can pick **Auto (decision model)**. A message sent by a scheduled job, a sub-agent or an app is never routed, and neither is a queued turn restored after a restart; a turn a conductor session delivers into the chat is. The chat does not switch back after each message: if the decision model is unavailable for the next one, that message runs on whatever the last one used. And the reply carries a small line saying which level the decision model picked and which model answered, with a thumbs pair, so you can say it got it wrong. Expand the line to see the model that would have answered otherwise.

## Data and waiting time

Enabling the decision model allows the message excerpt to leave the machine -- with the candidate skill descriptions for a skill choice, and on its own for a model choice and a size estimate. The message is the one that starts the turn, and you do not write every one: a skill choice also reads the prompt of a scheduled job, the task of a heartbeat check and the task another agent gives a sub-agent, a size estimate also reads the prompt of a scheduled job, the message of a webhook, the steps of a task or a workflow and the task a conductor or a Bot gives a worker, and a model choice also reads a message a conductor session sends into the chat. It does not send earlier turns unless you consent to a ceiling for them, after which that many characters of earlier user and assistant turns from the same conversation leave the machine as well. Credential and suspicious-URL checks refuse matching requests, but they are not a guarantee that all private content is detected. Do not enable the feature for content that must stay local.

A sampled selection waits for a bounded answer. `timeout_ms` controls the provider budget; its default is 1000 milliseconds, a value at or below zero is floored to 1 millisecond rather than disabling the timeout, and the wait is capped at ten seconds whatever that value says. A missing key, unavailable provider or short budget can make the feature fall back without changing the selected skills. There is no automatic retry.

When the model gives no answer, its rows on the Decisions card say why, and opening a row says what to do:

| The row says | What it means | What happens |
|---|---|---|
| **Key refused** | The model did not take your key | Nothing is asked for 10 minutes, or until you save another key or pick another model |
| **Quota used up** | Your allowance with the model is spent | The same |
| **No key** | There is no key, or you are signed out | The same. After you sign in to a model, refresh the Decisions card or wait up to 10 minutes |

With SageMaker the rows say nothing of this kind, and it is asked every time.

Meanwhile Kiro Crew does what it does without the decision model. The word goes away with the next answer.

## What a decision leaves on its reply

When a sampled turn asks the decision model something, the reply that turn produces carries a record of each decision. A record belongs to one reply. It is never copied onto a later one, and a turn that made no decision carries nothing at all. A turn that made both decisions carries both, one line each.

The records travel with the message, not in a side channel, so they are there when you scroll back to that reply and there when a second window opens the same chat. A skill record holds what trigger matching chose, what the decision model chose, whether the two agreed, the probability the decision model reported and a few counts about the menu it was given. A model record holds the difficulty level, the model that answered, the model that would have answered otherwise, the probability and how long the decision took. Neither holds your message or the skill descriptions.

Each line carries a thumbs pair, and you can record whether a choice was right. The verdict is `right` or `wrong`, and it names which of the two answers you are judging -- the decision model's or the normal trigger-matching one. Sending it again with a different verdict records the change of mind; sending it with the verdict spelled out as `null` takes your earlier one back. Leaving the field out altogether is refused instead, so a request that lost it does not read as taking a verdict back. Each of these appends one row to the day-file described below and never edits a row already there, so the log reads as a history rather than a current opinion. If the day-file is full the verdict is refused rather than quietly dropped, so a recorded verdict means a written one.

The thumbs on each strip line are that button. It is an owner-only request (`POST /api/decisions/feedback`), refused for anyone but the dashboard owner, for the same reason the Decisions switch is. The verdicts land in the same daily JSONL files as the decisions, so counting them is a `jq` job over `~/.kiro/crew/decisions/*.jsonl`.

## Letting the decision model choose steer or queue

When you send a message while the assistant is still working, it can go two ways. **Steer** interrupts the work in progress with your text. **Queue** lets the work finish and runs your message after it. The split send button has always made you choose, and the choice is a guess about a reply you have not finished reading: a "and afterwards, bump the version" sent as a steer cuts the work in half, and a "stop, wrong file" sent as a queue arrives after the damage.

With the Decisions switch on, that button offers a third mode, **Auto (decision model)**. Pick it and the decision model makes that one choice for you, per message. Steer and Queue still do exactly what they did -- picking either of them asks nothing and sends nothing extra.

The mode only appears while the switch is on, your fleet permits the feature, and a turn is actually running — a session that is busy only because background sub-agents are still working has no turn to interrupt, so there is nothing to decide. It is per session, like the Steer and Queue choice already is, and if consent is later withdrawn the button goes back to Steer on its own. ⌘↩ (Ctrl+Enter) still takes the other action for one message, which from this mode is a plain queue that asks nothing.

| What you pick | What happens |
|---|---|
| Steer | Interrupts the work in progress. Nothing is sent to the decision model |
| Queue | Runs after the work in progress. Nothing is sent to the decision model |
| Auto (decision model), valid answer | The decision model's choice of the two |
| Auto (decision model), Kiro Crew asked the decision model and it timed out, failed with an error or gave an answer that was not one of the two | Queue, because nothing was decided and a queued message can still be sent again as a steer |
| Auto (decision model), any other refusal (switch off, not sampled, the request was refused before it was sent, the decision provider refused to send it, or the request failed before the decision model was asked, such as when no usable API key is set) | Steer, the button's own default |

Auto applies only while a turn is actually running, and only to messages you send yourself: an app, an integration or a scheduled job is never decided for. Its request carries the message you just typed. It also carries a short extract of the turn in progress -- what you asked it and the newest things it printed, the titles of its tool calls included -- but only as far as the same `history_budget_chars` ceiling above allows, so with no consented ceiling your new message is all that leaves the machine. API keys and tokens in a known format are replaced in that extract first, also inside a web address, and the extract never starts inside a key: a key there is left out, or sent whole and then refused by the check. If the request still holds one, or an address that looks like it collects data, nothing is sent.

The decision appears on your own message in the transcript: one line saying what the decision model chose, how sure it was and how long it took, with the same thumbs you can use on a skill decision. It says the CHOICE rather than what then happened, because the two can differ — a chosen interruption cannot always be delivered, and the message then runs after the work in progress like a queued one. A message nobody decided for shows nothing.

## Measuring what a compaction should keep

When a conversation fills its context window, Kiro Crew compacts it automatically. What survives is the conversation text: your messages and the assistant's replies. Every tool call and every tool result is dropped, and that is where most of the conversation was — in a measured sample of real sessions, tool calls and their output are about seven eighths of everything the window held.

The decision model can be asked, at each of those automatic compactions, which of those tool calls were worth keeping. **Nothing is kept.** The compaction happens exactly as it does today whatever the decision model answers, and the answer appears as one line on the compaction notice in the chat: *The decision model would keep 23 of 61 tool calls · 41% of the characters*, with a thumbs pair beside it. The word is "would". This is a measurement, so that a later version of Kiro Crew can be argued about with numbers instead of guesses.

This is off until you turn it on, and it needs a switch of its own: **Also send the conversation and tool-call inputs so the decision model can score compaction**, in the **Which tool calls a compaction would keep (measured only)** panel on the Decisions card. Turning on the main switch does not turn this on, and neither does turning on the sub-agent task switch: that one sends the task an agent wrote for one sub-agent, and this sends everything the session has run. An owner who granted either of the others has not granted this.

Manual `/compact` is never measured. If you typed the command yourself, nothing is sent.

Nor is a compaction Kiro Crew did not carry out itself. Some backends shrink their own context and just tell Kiro Crew afterwards — Claude Code does it inside the reply, and KAS summarizes on its own schedule. There is nothing for this to measure on those, because the compacting is not happening here. What is measured is the automatic compaction Kiro Crew runs when a session crosses the threshold, including the restart it falls back to when that compaction does not work.

| Your session | What you see |
|---|---|
| This switch is off | Nothing — no transcript is sent and no line appears |
| You ran `/compact` yourself | Nothing — the manual command is never scored |
| An automatic compaction Kiro Crew ran, and the decision model answered | One line on the compaction notice, with thumbs |
| A backend that compacts itself and reports it (Claude Code, KAS) | Nothing — Kiro Crew is not the one compacting |
| An automatic compaction with no tool calls in it | Nothing — there is nothing to score |
| The decision model was too slow, refused, or answered only part of it | Nothing — the compaction notice looks as it always did |

### What leaves the machine

The conversation text of that session, the title of each tool call in it as the chat shows it, and its INPUT: the command, the path, the arguments. **Tool output is never sent.** Each result is replaced by how many characters it was, so a question can ask whether the output still matters without the output leaving. In the messages, the titles and the inputs, API keys and tokens in a known format are replaced with a placeholder, also inside a web address and at the start of a line in an input of several lines, before anything is sent. If the request still holds one, or an address that looks like it collects data, nothing is sent. Messages and inputs are shortened after that, and a few formats the check knows are not replaced (an AWS access key ID is one): a request that still holds such a key is not sent. Where a message or an input is shortened, no part of a key is kept. A password typed as ordinary words is sent as written.

A whole transcript is far larger than one question can carry, so it is cut down in steps until it fits: tool inputs to 1000 characters, then 200, then 60, then your messages to half their length, then to a quarter with each call on one line. The mildest step that fits is the one used. About one session in twelve does not fit even at the last step; that one is recorded as too large and nothing is sent for it.

If your organisation ships its own list of things that count as a secret, that list is applied here too, not just the one Kiro Crew ships. On a machine where that list cannot be loaded, the field is dropped rather than sent with the shorter list.

Your private reasoning is not part of this. Neither is any other session: one compaction sends one conversation.

### Waiting time, and what it costs

Nothing. The scoring runs beside the compaction, not in front of it: the compaction never waits for the decision model and never changes because of it. If the scoring is slower than the compaction it is dropped and no line appears. A session with many tool calls needs several requests, and the whole run is capped at ten seconds however slow the provider is.

### What lands in the log

One row per request, as for every other decision, plus one row per compaction carrying the counts: how many tool calls there were, how many were kept whole, how many kept without their result, how many dropped, how many were pinned and never asked about (the first message and the six newest), how many were past the limit and never looked at, and three character figures — everything the transcript held, what today's compaction is eligible to keep, and what the decision model's answer would have kept. That last comparison is the whole point of the exercise.

The two "eligible" figures are upper bounds, and the line says "up to" for the same reason. They count the messages a restart is allowed to bring back; the restart also has its own limits on how many messages and how many characters it will carry, so a long conversation comes back with less than these numbers say.

A compaction that could not be measured is recorded too, with its reason: the state did not fit, the run ran out of time, or only some of the batches answered. A partial answer is never shown in the chat, because "23 of 61" over a count that includes calls nobody was asked about is a wrong number rather than an incomplete one. A session with more than a thousand tool calls is measured over the newest thousand — the newest, because those are the ones the assistant is still working from — and the line says how many it did not look at — "23 of 61 (+140 not scored)" — so the count beside it is not mistaken for the whole session.

A measurement that finishes after its own compaction's notice has already been drawn is recorded and then dropped, rather than shown on the next compaction's notice.

## Choosing which recalled memories come back

When the assistant asks its own memory a question -- the `memory_recall` tool -- Kiro Crew looks through what it remembered from earlier conversations and hands back the closest matches. "Closest" means the wording is similar. That is a useful first pass and a poor last one: a note that happens to share your words gets in whether or not it helps with what you are doing, and it takes up room the rest of the prompt could have used.

With the Decisions switch on AND the recalled-memory switch under it on, the decision model looks at that shortlist and says which entries to keep. Both are needed: until the second one is on, nothing about your memories is sent and every close match goes into the prompt as before. It only ever REMOVES: it cannot add a memory that was not on the shortlist, and it cannot change their order. Everything else about memory stays the same -- what gets remembered, what gets forgotten, and what `memory_recall` finds when the assistant asks for it by hand.

| State | What the tool hands back |
|---|---|
| Disabled | Every close match, as today |
| Enabled, outside the sample | Every close match, as today |
| Enabled, sampled, valid answer | The ones the decision model kept |
| Timeout, refusal or invalid answer | Every close match, as today |

Keeping none of them is a valid answer, not a failure: the tool then reports no remembered conversations, which is also what a question with no close matches looks like.

The decision model is only ever shown the entries the tool was going to hand back anyway, and it is only ever asked about the first twenty of them, or the first two when the decision model runs on this machine: a model on this machine reads the whole list once for every entry it judges, so a longer list can take longer than the wait. An entry it was not shown stays in -- nothing was decided about it, so nothing removes it -- and an entry that did not fit the answer's size budget cannot be let in by the decision model dropping a different one.

It happens only for a recall made in a chat you have open in the dashboard. A scheduled job, a sub-agent, an app request and any conversation whose tab is closed are never decided for, because the question sends parts of your own remembered notes and because the receipt appears on a reply you are looking at -- and those have no such reply. A conversation that started in Slack or another channel counts while you have its tab open in the dashboard: you are reading it there, so the receipt reaches you.

What leaves the machine for one of these questions is the question the assistant asked its memory (up to 2000 characters: its start and its end when it is longer) and, for each of at most twenty shortlisted entries (two for a model on this machine), a label (Memory 1, Memory 2 and so on) and the first 200 characters of its text. The memory's own id is not sent. API keys and tokens in a known format are replaced in that text, also inside a web address, BEFORE it is shortened. A few formats the check knows are not replaced (an AWS access key ID is one): a request that still holds such a key is not sent. Where a snippet is shortened, no part of a key is kept. The question is not changed: if it, or a snippet, still holds a key, or an address that looks like it collects data, nothing is sent. A password typed as ordinary words is sent as written. The remembered entries are already the earlier conversation, so this question sends no separate conversation history at all, whatever `history_budget_chars` says.

The same switch covers the short notes the agent's browser keeps about a site. With `browser.task_judge` on in `config.json` (off by default; the card calls this the browser's run check, and this setting is the way to turn it on), a later fast `reflex` loop on that site, and the check at its end, carry the notes earlier runs kept, and they go to the decision model only while this switch is on. See [Browser control](browser-control.md).

That switch records the `memory_text` scope in `decisions_consent.json`, under the entry `memory_text_with_site_notes`. If you turned it on before this version, you find it off, with a line that says why, and must turn it on again, because its description left out the question and the site notes, which it allowed sending. A dashboard tab that was open during the update still shows the earlier description and cannot turn it on: reload it first. The line stays until you turn this switch on or off yourself. If Kiro Crew goes back to an earlier version before you change any Decisions switch here, that version still finds this switch as you left it there, so turn it off there if you no longer want it. After a change here, it finds this switch off. If you change a Decisions switch there, you find this one off when you update again, and turn it on again if you still want it.

Waiting for the decision model cannot hold up a recall for long. The request gets the same budget as the other decisions -- `timeout_ms`, 1000 milliseconds by default -- and the wait is capped at seven seconds whatever that value says. When the time is up, every close match comes back as before.

If the request fails, the receipt says so and credits the fallback rather than the decision model: the line reads "kept after fallback" and the list is titled "Kept (fallback)", because every close match went in and the decision model chose none of it.

The reply carries a one-line receipt: how many entries the recall found, how many the decision model kept, how sure it was on average, how long it took, and the prompt characters the smaller set saved -- `memory · recalled: 6 · decision model kept: 3 (confidence 0.81, 210 ms) · saved 2.1K prompt chars`. Open it to see which entries were on the shortlist and which survived, with a thumbs pair for each side, so you can say the plain closest-match list was the better one.

When the decision model was not asked about every entry (past the first twenty, or the first two on this machine, or an entry whose id could not be sent), the receipt counts those apart, because it chose none of them: `decision model kept: 1 of 2 asked · not asked: 6`. The open receipt lists them under **Not asked about**, and its **Memories asked about** row is the number of entries the decision model was asked about.

## Letting a judge skip a quiet loop cycle

An auto-nudge loop wakes its session on every cycle, even when nothing changed. The wake judge reads what the loop's watched targets produced since the last cycle -- a watched session's new assistant lines, a watched pull request's state, check counts and newest comments and reviews -- and answers one question: does the session need to act now? Only a yes spends the turn.

It never ends a loop, and it cannot keep one quiet for good: after a run of quiet cycles one fires anyway. A timeout, a failed request or an unsure answer wakes the session, as the loop always did. A loop started with `gate=false` is never screened, and a loop whose `judge` is `false` skips the judge.

Two lanes can answer, set by `decisions.nudge_wake.provider` in `config.json` or on the Decisions card:

| `provider` | Who answers | What it needs |
|---|---|---|
| `auto` (default) | The decision model once Decisions and its switch below are both on, your model provider otherwise; the card says which one answers | see the two rows below |
| `jev` | the decision model | the Decisions switch and **Also send what a loop reads from the session or pull request it watches** |
| `llm` | a small text-only model on the provider your sessions already use; what the loop reads goes there and not to the decision model | a loop that names its own `judge` brief; no extra key and no consent switch, because it adds no new destination |

`decisions.nudge_wake.llm_model` names the small model; empty keeps the background agent's own model. `decisions.nudge_wake.quiet_streak_floor` can only shorten the quiet run before a cycle fires anyway; `0` keeps the shipped floor, and a larger value is clamped back to it.

A loop that names no brief of its own is screened only after you turn on **Also send what a loop reads from the session or pull request it watches**; it is then judged against a default brief that asks whether the subject needs its owner. A loop that names its own brief does not wait for that switch: on `auto` with the switch off, and on `llm` in either position, what it reads goes to the provider your sessions already use, and a small model there judges it. With `llm` the switch therefore covers only the loops with no such brief, as its description then says. Your yes is one record and names no judge, so it covers both: turned on for the decision model, it also covers your model provider in every case where that decides instead, now or later; turned on with `llm`, it also covers the decision model, for every watching loop, if the judge is later set to `auto` or `jev`. No new question is asked then, and the switch's description says so each time. A change of the decision model's address is different: nothing goes to a new address on the internet until you agree to it. What a loop with conditions of its own sends stops when the loop stops or drops them (`monitor_update` with both conditions empty). Pinning `jev` without that switch sends nothing, and a cycle wakes as it does with no judge. A managed install that turns decisions off for the fleet stops both lanes.

That switch records the `nudge_evidence` scope in `decisions_consent.json`, under the entry `nudge_evidence_with_comments`. Turn it on in the **Quiet check-ins: wake or skip** panel on the Decisions card. If you turned this switch on before this version, you find it off, with a line that says why, and must turn it on again, because its description left out the comments and reviews, which it allowed sending. Until then, a loop that names no wake or quiet condition of its own is not judged. A dashboard tab that was open during the update cannot turn it on: reload it first. The line stays until you turn this switch on or off yourself. If Kiro Crew goes back to an earlier version before you change any Decisions switch here, that version still finds this switch as you left it there, so turn it off there if you no longer want it. After a change here, it finds this switch off. If you change a Decisions switch there, you find this one off when you update again, and turn it on again if you still want it. It sends text from conversations you were not in: the tail of each watched session's transcript, and a watched pull request's typed facts (such as its state, draft flag, head and unresolved review threads). For a GitHub pull request a loop names in its own message, it also sends up to six of the newest comments and reviews from the last five hours: the text of each, who wrote it and, for a review, its verdict. Comments and reviews by the account `gh` is signed in as are left out, and each text is cut to 700 characters, 2,800 for all of them together. The loop's saved monitor record keeps only a 12-character fingerprint of each of those comments and reviews, never its text. The decision model gets that text within those limits, after the check described next. Each request also carries the loop's own instruction, cut to 1,500 characters, and its conditions for waking and for staying quiet. In each watched session's messages, API keys and tokens in a known format are replaced, also inside a web address, before the check. A message, comment or review that still holds one, or an address that looks like it collects data, is left out of the request; nothing in a comment or review is replaced. If the instruction holds one, nothing is sent. Where a message, a comment or review or the instruction is cut, no part of a key is kept. A key in a format the check knows but does not replace (an AWS access key ID is one) keeps the text that holds it from being sent. A password typed as ordinary words is sent as written. Granting any other scope does not grant this one.

## Doing short desktop tasks fast

This needs **Do short desktop tasks without asking at each step**, in the **Desktop: short tasks done fast** panel on the Decisions card. The switch records the `desktop_app_text` scope in `decisions_consent.json`. Absent means no.

With it, the decision model gets the request you sent from the desktop agent's panel, the name of the app and the text of the window it works in, such as an open note. It gets no screenshot. It picks from the window's own buttons and fields, and says whether a step can be undone. It never writes text: what is typed is always a piece of your request. [Computer Use](computer-use.md), "The desktop agent", says what a fast task never does.

A request to send, buy, delete or sign in goes to the agent as usual. If such a step comes up during a fast task, the task stops there and leaves it to you.

Only a decision model that answers within half a second is asked; with a slower one the card shows **Model too slow**. When the model refuses its key, has none or has used up its quota, its rows on the card say so and what to do, and the agent does the task meanwhile. The hosted model is fast enough. Laya on this machine declares enough speed to be asked, but in our tests it was not sure enough to start a task, so the agent did each one, up to half a second later. The decisions log keeps which option was picked, by a short key, and none of the text.

## Sizing a request

An agent that hands out work first judges how big the request is: it counts the long parts that can run at the same time and starts them all together, each with its own sub-agent or worker. An agent that has sub-agents does one of the parts itself while they run. A small job, a few short ones, or a chain of steps where each needs the one before, stays in one piece, because each sub-agent or worker takes time and credits to start. It does this with or without a decision model, in every kind of session: a chat, a conductor, a Bot, a worker, and a scheduled job whose sub-agents start without asking you.

With the Decisions switch on, the decision model reads the request first. When it is at least 60% sure that the request has separate parts, or at least 85% sure that it has none, the agent gets one line that says so. In between it gets no line. The model reads only the words of your request, so the agent still looks at the files, the issue or the failing run, and goes by what it finds.

It gets your message (up to 2000 characters), and earlier turns only within the ceiling you consented to, as for a skill choice. Nothing is asked about a message shorter than 12 characters, such as "go ahead".

When you sent the message yourself, it waits at most one and a half seconds for the answer. A decision model that is usually slower than that, such as Plumb-4B on this machine, is asked only where nobody waits, such as a scheduled job or a worker's first message, for at most five and a half seconds. At most two messages wait for an answer at the same time. The agent sizes the next one by itself.

On our 80 test requests, Plumb-4B never called one piece of work several parts, and found 16 of the 24 that had parts. Laya found 10 of them and was wrong about 4 of the other 56. Jev and Strands Decider v2 E2B are not tested for this yet.

An administrator can refuse this one decision while the others stay on. Its row on the Decisions card then reads **Not allowed**.

## Basic logs

Operational records are JSONL day-files under the gateway's data home, in the `decisions` directory. That directory is read-only to agents working on your machine -- by name, so a link planted at that name does not stand in for it -- so a verdict in it is one you gave. They contain the point name, hashed session identifier, elapsed time, bounded answer data and error categories. They do not contain the message body, conversation history, candidate descriptions or credentials. The point names, in the order of the card, are `skills.select`, `message.steer`, `model.route`, `compaction.keep`, `memory.recall`, `nudge.wake`, `browser.step`, `computer.task` and `work.size`.

A model choice writes one row for the question asked and — when the chosen model could actually be used — one further row carrying the level (`tier`), the model used (`model_chosen`), the model that would have been used (`baseline_model`) and the probability. When the level came back but could not be applied, the second row carries an error word instead: `model-not-advertised` if your account cannot run that model, `no-switch-seam` if the chat backend cannot change model mid-conversation, `switch-failed` if it refused, and `smaller-window-refused` if that model's context window is smaller than the one your session is on and either the decision model was not confident enough, or the conversation so far would not fit in it, or your chat is on a model the backend never named so there would be nothing to go back to. Those are written on purpose, so "the decision model answered and nothing happened" is visible rather than silent.

A skill selection writes one row for the question asked, carrying a `turn_id` and the number of candidates, and — when a usable answer came back — one further row for the outcome, carrying both selections: `baseline` is what trigger matching would have injected, `jev` is what was injected, `agree` says whether the two sets match, `p` is the answer's probability, and `tokens_saved` estimates the skill-body characters the difference saves, divided by four. That estimate is a rough one, and a negative value means the selection cost more than trigger matching would have. `history_chars` and `truncated` say how much conversation the request carried. A refused, timed-out or unusable turn writes only the question row, with its error category, because an agreement figure needs an answer to compare against. When trigger matching chose nothing, a pick is used only if its probability is at least 0.8; one below that is not injected, and its second row carries the error word `pick-below-floor` and the probability instead of an outcome. So one selection is two rows, and a row count is not a count of decisions.

A memory decision writes one row for the question asked, carrying a `turn_id`, the number of shortlisted memories and the length of the message excerpt, and -- when a usable answer came back -- one further row for the outcome, carrying `baseline_keys` (the ids similarity shortlisted), `jev_keys` (the ids that went into the prompt), `unasked_keys` (the ids among those the decision model was never asked about), `agree`, `p` (the average chance the decision model gave one memory of being worth the prompt) and `chars_saved`. The rows carry ids and counts, never the remembered text.

These are diagnostic records, not a billing report. This feature does not provide a decisions report command. Each day-file stops growing at 8 MiB (further rows that day are dropped, with one warning), and day-files older than 14 days are deleted by the next write, so the log stays a bounded number of bounded files. A missing row alone is not proof that an answer was applied.

The provider mapping is tested locally against a loopback server. A real Jev call requires your API key; local tests do not establish real service latency or account compatibility.
