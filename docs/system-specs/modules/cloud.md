# Cloud Launcher Module

## Overview

`src/kiro_crew/cloud/` runs KiroCrew on the user's **own** AWS EC2 instance with a
single command. It provisions a CloudFormation stack, ships an available local
checkout (or clones the public repo from packaged installs), signs the box's Kiro
backend in over SSM (`kiro-cli`, or Crew's own vault on the KAS bundle route), and
opens the dashboard through an SSM port-forward. Command surface
(wired in `cli_cloud.py`, invoked via
`kirocrew cloud <action>`):

```
launch | list | status | connect | tunnel | login | logout | stop | start | destroy | iam-policy | iam-boundary | doctor
```

(`iam-boundary` is the one-time admin step that pre-creates the three immutable
permissions boundaries — the EC2 instance ceiling and the two Fargate crew
ceilings — see the security model below.)

`cloud` verbs are **human/installer actions, never LLM/MCP tools**, guarded in
layers. The one exception is an app's hosts grant: an app the owner installed and granted may
launch and remove its own hosts from its agent tools, through the owner's own launch work
in the gateway and inside the owner's limits (see [Hosts an app launches](#hosts-an-app-launches));
no agent shell gains a cloud verb. Be precise about what each layer actually buys, because there is **no
single hard boundary in the default posture**:

- (1) cloud verbs are **not registered as MCP/LLM tools**, so the model is never
  handed them directly;
- (2) the shell `deniedCommands` in `config/defaults.json` (kiro-cli
  `execute_bash`/`shell`) block both the raw AWS CLI verbs (`aws ec2
  terminate-instances` / `delete-*`, `aws cloudformation delete-stack`) **and**
  the `kirocrew cloud destroy|stop|start|launch|connect|tunnel|login|logout` wrappers
  (the latter mint/print tokens); read-only `list`/`status` stay allowed. The
  AWS patterns tolerate global options in BOTH positions — before the service
  AND between the service and the operation
  (`aws(?:\s+--?…)*\s+<service>(?:\s+--?…)*\s+<verb>`) — so neither `aws
  --profile p ec2 terminate-instances` nor `aws ec2 --region r
  terminate-instances` slips past (both bypass forms caught in review).
  The block covers the low-level `s3api` write surface too (`put-object`,
  `copy-object`, the multipart-upload family, `put-bucket-*`), not just the
  high-level `aws s3 cp/mv/sync` — otherwise the launcher's `s3:PutObject` grant
  to `kirocrew-src-*` would be an agent exfiltration path. It also blocks the
  launcher's **creation/mutation** verbs (`cloudformation deploy/create-stack/
  update-stack/*-change-set`, `ec2 run-instances/create-security-group/
  authorize-security-group-*`, `iam create-role/put-role-policy/
  attach-role-policy/create-instance-profile/add-role-to-instance-profile/
  pass-role`), not just the destructive ones — so an agent shell can't provision
  or escalate through the create path either. This is a different layer from
  `security.py`'s underscored `BUILTIN_DENY_PATTERNS`, which don't match
  hyphenated CLI strings;
- (3) an in-layer chokepoint — `run_aws` calls `assert_chokepoint_allowed()`,
  which under an agent session (`KIROCREW_SESSION_KEY` set) allows only an
  **exact** read-only `(service, operation)` allowlist and refuses everything
  else, including secret reads (`secretsmanager get-secret-value` / `ssm
  get-parameter --with-decryption` / `ssm get-command-invocation`); the
  streaming tunnel and mutating ops carry the same `assert_human_action` guard.

**Honest containment model.** Layers (2) and (3) are *best-effort friction*, not
containment: a code-executing agent can obfuscate a shell string,
`del os.environ['KIROCREW_SESSION_KEY']` before an in-process call, or — since
the **default `agent.sandbox = "auto"` resolves to `standard`, which does NOT
hide `~/.aws`** — just run `aws`/boto3 directly. So the load-bearing control is
the **least-privilege IAM scope of the operator's own credentials** (`iam.py` —
tag/ARN-scoped, no IAM writes), and, for operators who want to wall the agent
off from cloud creds entirely, running the agent under the **`strict`/`cc`
sandbox** (which bind-mounts an empty dir over `~/.aws`). The env-keyed guards
deterministically stop honest/accidental misuse and cost nothing, but are not a
claim that a hostile in-process agent is fully contained.

## Module map

`DELETE /api/cloud/{tag}` on the managed-environment lane (`kiro_managed_env`) is refused 409 `lane_delete_elsewhere` and deletes nothing; that lane deletes from its own Remote Crew section. Other non-EC2 lanes delete as before.

| Module | Role |
|--------|------|
| `aws.py` | The `run_aws` chokepoint for captured AWS CLI calls — fixed argv, no shell, sandbox-wrapped, `--profile` only (never boto3, never a raw key), and a child environment without the gateway's Python interpreter settings (`sandbox.without_python_env`), because aws-cli v1 is a Python program, and without the gateway-owned credentials the standard launcher keeps (`sandbox.scrub_agent_denied_env`). On Linux a launch that another process's config save refused under the sandbox pin runs once more (`sandbox.refused_by_config_save`, see [security](security.md)), unless a signal ended it. On Linux a timeout ends the processes under the sandbox launcher first, each pinned to its start identity, then the launcher; one that has not forked the CLI yet is first stopped and looked at again (`deploy.engine.end_timed_out_aws`, which `deploy.engine.run_aws` passes to `sandbox.run_limited` as `end_on_timeout` for the same end of a deploy call). Without working pidfds none of them gets a signal: the launcher alone is killed, and the CLI can still finish its call. `checked`/`checked_json`; `AccessDenied → exact IAM action` mapping; `env_credentials_hint()`; `configured_region(profile)`, the profile's own Region from the AWS config file (`aws configure get region`, "" when unset or in an agent session), which `cloud doctor` compares with the default Region it checks; `warn_if_started_from_agent_session()`, the gateway's log-only post-READY WARNING when its own process reads as an agent session (`_in_agent_session`, the check `assert_human_action` refuses on), e.g. restarted from an agent's shell. |
| `ec2.py` | `deploy`/`status`/`stop`/`start`/`destroy` via `aws cloudformation` + `ec2`; AZ- **and egress-**aware `discover_network` + `resolve_explicit_subnet` (`--subnet` pin, same guarantees); tag-based stateless discovery (`list_instances` drops an instance EC2 reports terminated, shutting down, or no longer has, so a crew whose stack was deleted leaves `list` as `status`/`destroy` already report it absent); `_validate_cidr`. `find_stack` verifies BOTH `kirocrew:managed=true` AND `kirocrew:instance==<tag>` before status/stop/start/destroy touch a stack — so a same-prefix managed stack with a different instance tag can't be acted on by the wrong `--tag`. It reads a stack as absent only on CloudFormation's own `Stack with id <name> does not exist`; any other failure, an expired SSO sign-in's `Token for ... does not exist` included, raises, so `destroy` never reports a stack it could not read as already gone. |
| `ec2_block_public_access.py` | Whether VPC Block Public Access drops a subnet's internet-gateway traffic: `blocked_subnets` reads each subnet's own `BlockPublicAccessStates` from the `describe-subnets` rows (exclusions and the owner's setting already applied); `cut_off_nat_subnets` finds the NAT subnets whose NAT gateway `block-bidirectional` mode cuts off (it reads the gateway's subnet the same way, with `describe-nat-gateways`); `refusal` is the error `discover_network` and `resolve_explicit_subnet` raise for a blocked internet-gateway subnet or a cut-off NAT gateway. A row with no state is one INFO log line and "not blocked". |
| `ec2_failure.py` | The plain-words cause `ec2.deploy` puts ahead of a failed `cloudformation deploy`: a denied action, an EC2 account refusal (vCPU quota, account validation) or no capacity in a zone, and the zone a capacity refusal names, which `deploy` uses to retry in another zone. |
| `instance_types.py` | The launch form's custom instance type: `list_offered` reads `describe-instance-type-offerings` (per Availability Zone) and `describe-instance-types` (current generation, not bare metal), keeps the m, t, c and r families with an arm64 or x86_64 CPU and lists those with at least 16 GiB (Kiro Crew's memory floor, the one every size tier keeps; `find_offered` refuses a smaller offered type saying Kiro Crew needs at least 16 GB memory), and caches the list per (profile, Region) for five minutes; `custom_tier` turns an offered type into a `SizeTier` whose architecture picks the AMI and whose type drives `discover_network`'s zone filter. Offered is not in stock: capacity is known only at launch. |
| `github_tag_probe.py` | `public_tag_exists`: confirms a release tag on the default public repository with one HTTPS GET of GitHub's exact-ref API, for `ec2.release_tag_exists` when this machine has no trusted `git`. Spawns nothing; a 404 is a WARNING and a miss, any other non-200 or error a WARNING and "could not tell" (`None`). |
| `release_dashboard.py` | `signed_wheel`: for `ec2.deploy`'s release launch, one bounded GET of the release's per-version manifest on the default CDN, validated by `wheel_engine.parse_and_validate_manifest` and signature-checked by `feed_trust.verify_manifest_signature`, answers the pure wheel's URL and signed SHA-256 for the instance's prebuilt dashboard. Any failure is a WARNING and `("", "")`, never an error. |
| `iam.py` | Least-privilege launcher policy generator (applied by the user, never by KiroCrew) + read-only reachability check + the **content-fixed instance permissions-boundary document** (`boundary_policy_document`/`boundary_arn`) and its constants (`BOUNDARY_NAME`). |
| `host_policy.py` | Reads and validates the edition's `cloud_instance_policy` seam (managed policies for the EC2 instance role, plus the boundary statements they need). The one reader for the boundary document, the second launcher policy (`iam.host_policy_document`) and the template's `ExtraManagedPolicyArns`; also checks before the deploy that the launch account holds each of those policies (`require_managed_policies`); see Security model. |
| `ssm.py` | SSM `send-command` run-and-poll (base64-wrapped remote scripts, gzipped first when the Base64 is longer than `PLAIN_WRAP_MAX`, so a pod verb's script stays inside the 97 KB SSM allows for parameters and document; `run_command` reads the result every 3 s unless a caller passes `poll_secs`, at least 1 s; on Windows, whose command line stops at 32,767 characters, parameters over `INLINE_PARAMETERS_MAX` go as `--parameters file://` from a private temp file shown to the sandboxed CLI and deleted after the call) + `start-session` port-forward; `open_port_forward()` directly spawns the streaming `aws ssm start-session` child because `run_aws` captures output, calls `aws.assert_human_action()` before doing so, and passes `aws_spawn_env` without the gateway's Python interpreter settings, as `run_aws` does; `port_is_free` / `wait_for_local_port`. The local plugin installer (`install_session_manager_plugin()`) and the copy-paste command the dashboard shows (`session_manager_plugin_install_command()`, except its Homebrew line, which Homebrew checks against its own cask) fetch the plugin release pinned in `_SSM_PLUGIN_VERSION` and check the package's sha256 before any `sudo` step (the dashboard's command runs in a subshell and exits with the status of the step that ended it, so a failed `sudo` reads as a failure); the pins are a copy of `packaging/pins/aws-tools.env`, which the wheel does not ship, kept equal by `test/test_installer_tool_pins.py`. |
| `ssm_forward_stdout.py` | The stdout drain of the forward `open_port_forward()` spawns with `capture_stdout=True`: it reads the child's stdout for its whole life (`read1`, so a line is seen when the plugin writes it), keeps the last 8 KiB for the close notice, and sets `port_opened` once a whole line starts with `Port <local port> opened for sessionId `, the line session-manager-plugin prints after it binds the port. `port_opened(proc)` gives a never-set event for a forward without a drain. |
| `ssm_task_exec.py` | `task_exec_readiness()`, the Fargate sibling of `ssm.instance_is_managed()`: whether an ECS task can carry an SSM port-forward, from one `ecs describe-tasks` read of `enableExecuteCommand` and the execute-command agent's status, with a reason that names the missing prerequisite (a task launched without the channel is torn down and launched again; an agent not `RUNNING` is retried, or the task's subnets cannot reach `ssmmessages`). Callers read it through `ssm.py`. |
| `login.py` | Device-code / social sign-in on the box over SSM -- `kiro-cli`'s, or Crew's own vault's on the KAS bundle route (every remote script asks the box which, see `login_vault.py`) -- plus `cancel_device_login` — which stops a login this crew started and removes the files holding its code, WITHOUT dropping the box's session, because a cancelled attempt must not sign the crew in later and must not take an older valid session with it — and `logout` — the account switch. `login` short-circuits on an existing session, so `logout` is what makes a different Kiro account reachable without a hand-run SSM command. It kills any still-polling background `kiro-cli login` **and** any live `kiro-cli acp` runtime **before** signing out (otherwise the login re-authenticates the old account, and an ACP runtime keeps serving the old account's in-memory credential until its next 401), removes the login log/PID/FIFO (they hold the previous device-code URL + code, which must never be re-shown as a fresh prompt), and confirms the result with `is_logged_in` rather than the exit code — `kiro-cli logout` exits non-zero when there was no session to drop, which is still the requested state. That confirmation fails CLOSED: it requires a positive signed-out sentinel (`__NOAUTH__`), so an SSM timeout or transport error — where the session may still be active — reports failure rather than a false "signed out". The same fail-closed applies to the cleanup command itself: if that SSM invocation doesn't return `Success`, the kills it was meant to do can't be trusted and logout reports failure without probing. The CLI warns the operator that in-flight chats/cron sessions are stopped (their runtimes are killed). Every kiro-cli target starts as one plain background `kiro-cli login --use-device-flow` with stdin on `/dev/null` and no terminal: an Identity Center target adds `--identity-provider <start URL> --region <r>` and never `--license`, because kiro-cli (the `packaging/kiro-cli-version` pin) takes those two as answers without a terminal only when `--license` is left out, and the start URL alone makes the sign-in Identity Center. |
| `login_vault.py` | The on-box half of the sign-in when Crew's own vault owns the credential. The local `kirocrew cloud` command cannot read the instance's `config.json`, so **the box decides**: every remote script (`login.py`'s check / whoami / login / logout / callback / cancel) splices in `route_prelude()`, which resolves the box's `kirocrew` and runs its `kirocrew kas route`; only the exact answer `kas-bundle` (which a box on this release prints for any config it can read, whatever its main harness, since Crew owns the Kiro sign-in on every host) takes the vault branch -- an empty answer (a box whose Kiro Crew predates the verb, or no `kirocrew` at all) and every other answer take the kiro-cli branch, whose `kiro-cli` invocations are the ones the scripts always ran. Before either branch, `require_sign_in_program()` refuses readably in two cases. First, when the probe RAN and could not decide -- `kas route` exited `ROUTE_UNKNOWN_EXIT` (1: unreadable config, or a crash) -- it echoes `__KIROCREW_ROUTE_UNKNOWN__`, the probe's output and the remedy, and touches NEITHER program whether or not kiro-cli is installed: a box whose config just broke may be on the bundle route, and `kiro-cli logout` there would report a sign-out while the vault credential stays usable. Argparse's 2 (a `kirocrew` too old for the verb) and the shell's 127 (no `kirocrew`) are NOT that case: they are "no route answer" and keep the kiro-cli branch. Second, when the box has NEITHER program: the route was not `kas-bundle` (the probe's exit code, its stdout and its stderr are kept apart in `$KC_ROUTE_RC` / `$KC_ROUTE_OUT` / `$KC_ROUTE_ERR`; only stdout is compared, since the config loader warns on stderr while the verb still answers `kas-bundle`) and `kiro-cli` did not resolve. It echoes `__KIROCREW_NO_SIGNIN_PROGRAM__`, the probe's output (the `kas route` error for an unreadable config, or the shell's "not found" for a missing `kirocrew`) and the remedy, so the operator never reads `kiro-cli: command not found` for what is a bundle-route box whose config broke; the local side reads either sentinel as UNKNOWN (`_auth_probe` None, `remote_identity` None, `logout` False) and as the prompt's error, never as signed out and never as a reason to start a flow. On the vault branch the scripts drive `kirocrew kas whoami [--format json]`, `kirocrew kas login [--provider idc --start-url U --region R]` (one background launch for every target, as on the kiro-cli branch: the verb prompts for nothing) and `kirocrew kas logout` ([kas-auth.md](kas-auth.md) § Sign-in from a shell); their output is read by the SAME capture loop, `parse_login_output` and `parse_whoami_output`, because the verbs print kiro-cli's vocabulary (`https://…user_code=…`, `code: XXXX-XXXX`, the `accountType`/`startUrl` document) and use its exit codes. The device-login script echoes `__KIROCREW_VAULT_ROUTE__` on that branch so `start_device_login` never degrades a failed vault sign-in into the kiro-cli social-callback flow (there is no kiro-cli on that box); the callback script itself refuses with `__KIROCREW_VAULT_NO_CALLBACK__`. Cancel and replace `pkill` both command-line patterns (`kiro-cli login`, `kirocrew kas login`) and confirm the stop only when both are gone. The vault logout kills no engine process: the vault is part of the gateway's identity fingerprint and its pre-turn identity-change check retires the agent processes on the next turn. Nothing crosses SSM but the prompt the user must open; the device code and the token stay between the box's `kirocrew` and the issuer. |
| `login_target.py` | `KiroLoginTarget`, the durable identity a managed launch signs in as (Builder ID default, or an Identity Center start URL + region; a refused start URL's `LoginTargetError.reason` names the broken rule), the `whoami` parser both routes share, `identity_matches_target`, and `discover_local_identity` -- the launching machine's own sign-in, inherited by `cloud launch` / `setup`. On a local KAS bundle route that reading comes from Crew's own vault (`local_vault_identity`, rendered through `auth/whoami.whoami_document` and read back through the same parser), with the same three answers as the kiro-cli reading: an identity, `{}` for none to inherit, `None` for unknown. A stored entry that can no longer produce a token is `{}`; for an Identity Center one `cloud launch` then prints why (`lapsed_local_vault_sign_in`). An explicitly supplied `kiro_bin` still asks kiro-cli. |
| `ssm_handout.py` | `mint(target, command, …)`: runs a token command on an SSM host so that the token never reaches Run Command output. The script holds a fixed stdlib program (`PROGRAM`, zlib-compressed and run with `-c` by the Python `find_python` finds, so the default Instances script stays well under the 8,191-character command line a batch-file AWS CLI gets), the command (compressed too), a port in `HANDOUT_PORTS` and the SHA-256 of a one-time secret, which reaches the program in `KCHO_DIGEST` rather than its arguments; the program listens on the host's `127.0.0.1:<port>`, writes `listener_proof` of the digest first on each connection (the gateway sends the secret only after reading it, so whatever held the port before never sees the secret), runs the command only for the connection that sends a line with that SHA-256 (constant-time compare), writes the token back on it only when the command exited 0, and prints the command's output with every `?token=` value and every bare token shape (`eyJ…` with one to four `.` segments) replaced, then a `KCHO-HANDOUT {…}` result line. One budget covers the whole mint (the caller's `total_wait`: 90 s for `connect.mint_token`, `instances.mint_timeout_secs` for the Instances mint): the Run Command's polling, the host's wait for the secret plus the command's run, and the gateway's wait for the reply. A host that answers `port_busy` before running anything is asked again on another port, up to `PORT_TRIES` (3) times, and a token counts only when the result line says `handed: true`. The gateway sends the command on one thread and on another opens a port forward to that port (`take`), sends the secret and reads the token. `find_python` (`host_python.py`, with a 3.6 floor here) looks, in order, for `python3` on `PATH`; the interpreter of the host's own Kiro Crew install, read from the `kirocrew` launcher the token command runs (its `#!` line, links followed, else a `python3` or `python` beside it, as in a virtual environment): for an Instances entry with a custom `remote_bin`, that launcher alone; otherwise the launcher the Instances mint's gateway port recorded in its run marker (`instances/token_mint.run_marker_words`), then `default_launchers`, `kirocrew` on `PATH` plus the install locations `instances/token_mint.REMOTE_BIN_CANDIDATES` lists; then `python3.X` on `PATH`, newest first; each candidate must run as Python 3.6 or later. A host where none is found fails closed: the token command does not run, the script prints a `no_python` result line and exits 78, and `mint` raises `NoPython`, whose text is the one sentence `connect()` and the Instances mint show. Used by `connect.mint_token` and `instances/ssm_token_mint.mint_remote_token_ssm` |
| `connect.py` | SSM port-forward + token mint + open browser; Instances-registry integration; `redact_token`. **The Fargate lane has no connect verb here.** A Fargate crew is reached by the instances layer's `fargate` connection method, surfaced as **Settings > Remote Crew**, whose card opens the forward and shows the task's turn API URL. What this module contributes to that lane is `FARGATE_TURN_PATH`, the path that forward dials, spelled here rather than imported from an image's source; `FARGATE_HEALTH_PATH` beside it is dialled from nowhere in the gateway and exists so the container-contract test can assert the pair. Nothing mints for a Fargate task: it runs the crew container, whose only listener is a front proxy serving a JSON turn API with the backend loopback-only and every control path authorisation-gated and then 404, so there is no mint route to call and no browser to open. There is no CLI counterpart either, and the asymmetry is the reason -- `cloud connect` addresses a crew by EC2 tag, and `cloud launch` cannot create a Fargate crew at all, because that engine is reachable only through the dashboard's provisioner API -- so `cloud connect`'s no-instance failure names Settings > Remote Crew rather than a verb that would dial a crew the CLI cannot make. `is_launched_instance()` prevents the generic instance PATCH endpoint from rewriting a correlated launch’s connection method, SSM target, AWS profile, or region, so Stop/Start/Delete retain the stack address and a running billable instance is not stranded. |
| `host_pod_bundle.py` | The commits of a local checkout that its upstream's default branch lacks, as an in-memory `git bundle`, for `ctx.hosts.pod`, and which remote that upstream is (`upstream`). See [Pods on an app's host](#pods-on-an-apps-host). |
| `host_pod_job.py` | The stdlib-only program a launched host runs for `ctx.hosts.pod`; shipped in each script, never imported by the gateway. See [Pods on an app's host](#pods-on-an-apps-host). |
| `host_pod_scripts.py` | The fixed scripts that run that program through the lane's `run`, every argument matched to a fixed pattern. See [Pods on an app's host](#pods-on-an-apps-host). |
| `host_python.py` | `find_python(launchers, marker_port=None, *, minimum)`: the shell that finds a Python on a remote host, shared by `ssm_handout.py` (3.6) and `host_pod_scripts.py` (3.7), with `default_launchers`, `NO_PYTHON` and `NO_PYTHON_EXIT`. The order is in the `ssm_handout.py` row. |
| `host_pod_transport.py` | The verbs, forwards, bundle hand-over and token hand-over of `ctx.hosts.pod`, written against a lane's `PodTransport` and bounded by core's own timeouts. See [Pods on an app's host](#pods-on-an-apps-host). |
| `host_pod_link_relay.py` | The browser end of `pod_open`'s forward, which passes on only the requests that name its own link. See [Pods on an app's host](#pods-on-an-apps-host). |
| `ec2_pod_transport.py` | The built-in lane's `PodTransport`: Run Command and Session Manager forwards. See [Pods on an app's host](#pods-on-an-apps-host). |
| `ssm_hybrid.py` | The Systems Manager hybrid-activation calls the MicroVM and Lightsail lanes share: create (registration limit 1, the lane's tags), the online nodes of an activation, describe, delete, deregister. See [The Lightsail lane](#the-lightsail-lane). |
| `lightsail.py`, `lightsail_sizes.py`, `lightsail_userdata.py`, `lightsail_install.py`, `lightsail_engine.py`, `iam_lightsail.py` | The Lightsail lane: its API calls, its size map, its user data and install text, its launch engine and pod transport, and its IAM documents. See [The Lightsail lane](#the-lightsail-lane). |
| `ssh_pod_transport.py` | The attach lane's `PodTransport`: `ssh` to a machine the owner already has. See [Attached hosts](#attached-hosts). |
| `attach_engine.py` | The attach lane `ssh_attach`: its descriptor, `is_attached`, and the engine that hands out the ssh transport. See [Attached hosts](#attached-hosts). |
| `source.py` | Detect and package an editable local checkout (`git archive`, tarfile fallback) and upload it to a per-account S3 bucket; packaged installs instead use the template's public-repo clone fallback, pinned to this build's release tag by `ec2.resolve_public_ref` (see Provisioning shape and source). The secret-excluding filter is shared by both packaging paths. Also **`ensure_instance_boundary`** — creates the shared, immutable `kirocrew-ec2-boundary` managed policy once (create-if-not-exists, never re-versioned) and returns its ARN; `delete_instance_boundary` for admin cleanup. **`ensure_crew_boundary`** and **`ensure_crew_exec_boundary`** do the same for the two Fargate ceilings (`kirocrew-crew-boundary`, `kirocrew-crew-exec-boundary`), and all three route through one `_ensure_boundary` sequence whose ORDER is the security property: an existing policy is verified against the expected content-fixed document BEFORE it is reused, and a lost create race is verified on the way back, so a permissive policy seeded at either name is refused rather than trusted to cap nothing. |
| `config.py` | Persisted profile / region / tag **plus the optional `fargate` and `microvm` blocks** (**never credentials**); `load()` tolerates a hand-edited/corrupt `cloud.json` -- bad JSON *or* a non-object shape falls back to defaults rather than crashing every cloud command. The `fargate` and `microvm` fields hold each block **exactly as read**, and `fargate_config()` / `microvm_config()` are what judge them (see "The MicroVM lane" below for the second). **This module has no writer:** no `save()`, no `apply_update()`, no lock. `profile` / `region` / `last_tag` are still READ here so an install whose pointer predates `launch_state.py` keeps resuming, and `launch_state.py` is where those three are written now. See "The Fargate lane's configuration home" and "Where launch state lives" below. |
| `launch_state.py` | The product-owned launch record (`cloud_launch_state.json`): the profile, region and tag a LAUNCH decided. One writer, three fields, frozen dataclass, whole-record `atomic_write`. `load()` falls back to the legacy fields in `cloud.json` when the record holds none, read-only, so `cloud launch` works on an install that predates it. `clear_tag(expect)` clears only while the pointer still names the stack `destroy` deleted. See "Where launch state lives" below. |
| `launch_job.py` | The dashboard's non-interactive launch (a failed record an app's `ctx.hosts` still reads is kept by `create`; see [Hosts an app launches](#hosts-an-app-launches)), run as a background job whose state is persisted to disk: the job model (`LaunchJob`, `LaunchStep`, `SigninPrompt`), `LaunchJobStore` (one JSON file per job, atomic writes), the `LaunchEngine` / `SigninHandle` protocols, and `run_launch` / `run_signin_retry`, which drive an injected engine through the steps and persist state after every transition. A gateway restart takes the launch worker with it. On the first launch-job request after it (the other launch-job requests wait for it), each of `LaunchJobStore.interrupted_launches` (unowned, unfinished, provision step past pending, crew not connected) is resumed on a new worker when its lane's engine has `resume_provision`: `run_launch` skips a preflight or provision step the job finished, calls `resume_provision` instead of `provision` for a provision step it left running, so no second stack is created, and runs the sign-in step again. A cancel or a sign-in skip the dashboard accepted is written to the job file (`LaunchJobStore.keep_request`, kept by every later save) before the route answers, so a resumed launch acts on it first: it rolls a cancelled launch's stack back, and skips a sign-in that had not yet ended (when a code was already showing, it cannot stop that login and the step says so). `reap_orphans` then handles every other orphan. A failed launch that left nothing (`LaunchJob.left_nothing`: no instance, never registered, provisioning never started or its rollback confirmed, `rolled_back`) is deleted by the next `LaunchJobStore.create` on the same lane (best effort); any other failed record stays, because a crew row is read as a cloud crew only through it.  `LaunchJob.launched_by`, `label`, `expires_at` and `removed_at` record a host an app launched through `ctx.hosts` (see [Hosts an app launches](#hosts-an-app-launches)); a job file without them loads as the owner's. `LaunchJob.app_pods` names the pods the app started on that host and `LaunchJob.app_pod_tips` the commits bundles carried there, newest last ([Pods on an app's host](#pods-on-an-apps-host)); a job file without them has none. The launch, cancel and destroy bodies the routes and `ctx.hosts` share are in `dashboard/cloud_launch_start.py`. `LaunchJob.signin_mode` picks the sign-in step's mode (see [Sign-in with this computer's Kiro API key](#sign-in-with-this-computers-kiro-api-key)). No HTTP (that is `dashboard/handlers_cloud.py`) and no terminal output. |
| `launch_job_model.py` | The launch job's state model, split out of `launch_job.py`, which imports every name and stays the path callers and tests use: the status and step-state constants, `SigninPrompt`, `LaunchStep`, `default_steps`, `LaunchJob` with `to_dict` / `from_dict`, `UNREADABLE_TARGET_ERROR`, `new_tag` (the fresh tag of a launch, also the wizard's), and the readers that keep each stored field to its shape (a field a job file lacks or holds in the wrong shape reads as its default) |
| `launch_signin_skip.py` | The sign-in step's skip, split out of `launch_job.py`, which imports every name and stays the path callers and tests use: `SigninSkip` (a skip request accepted only until the worker ends the sign-in step), the wait that ends on a cancel or a skip, the handle of a sign-in that never started, and the skip's step details (`SIGNIN_SKIPPED_DETAIL`, `SKIP_ABORT_UNCONFIRMED_DETAIL`, `ABORT_UNCONFIRMED_NOTE`) |
| `launch_failure_log.py` | `failure_log_text`: the end of what a machine printed before a launch that did not start removed it, as `run_launch` keeps it on the job from the `failure_log` attribute of the exception a failed provision step raised. `scrub_home` also scrubs the job's error line and step detail. Credentials go through `redact_via_context`, the user name in a home path becomes `~`, and only the last 60 lines of at most 400 characters (marker included) are kept; redaction that cannot run withholds the text. |
| `launch_engine.py` | `RealLaunchEngine`, the EC2 `LaunchEngine` the launch job drives. It adds no AWS logic of its own beyond reading `ec2.list_stack_events` for the provision step's sub-step (below): preflight is `iam.reachability_check`, provision is `ec2.deploy`, resume_provision is `ec2.describe` plus `ec2.wait_for_create` while the stack is `CREATE_IN_PROGRESS` (it never creates a stack, and raises unless the stack is complete with an instance, so the failed provision's rollback runs). While `ec2.deploy` waits, a watch reads the launch's `cancelled` callback every second; once it answers True it ends the processes under the deploy, leaf first and each pinned to its start identity (`platform_compat.terminate_pids_pinned`), and then the deploy's own `Popen` (the sandbox launcher forks the CLI, and that child holds the output pipes), so the deploy fails at once and the launch's rollback deletes a stack AWS is still creating instead of waiting for it to finish. The watch keeps running until the provision returns, so it also ends a later deploy launch (`run_aws` running a launch a config save refused once more). Sign-in is `login.*` (wrapped as a `SigninHandle`), and register is `connect.register_instance`, the same calls the CLI wizard makes. |
| `launch_api_key.py` | The sign-in step's `api_key` mode: the mode names (`SIGNIN_MODES`, `sign_in_choice` for a request's `sign_in`), the read of this computer's saved `KIRO_API_KEY` from the data home's `.env`, the `no_saved_key` / `api_key_sign_in_unsupported` refusals, and `ApiKeySignin`, the step's handle, which calls the engine's `sign_in_with_api_key` and records the step. See [Sign-in with this computer's Kiro API key](#sign-in-with-this-computers-kiro-api-key). |
| `api_key_handoff.py` / `api_key_seal.py` | The sealed key hand-over over `ssm send-command`: the host's `kirocrew kas login --api-key-receive` prints a one-time X25519 public key, the key is sealed to it (HKDF-SHA256, AES-256-GCM), and `--api-key-sealed` opens and saves it on the host. AWS keeps only the public key, the payload and two fixed lines. |
| `sizes.py` | arm64/Graviton (and x86_64) size tiers. The default is the Development tier (`DEFAULT_TIER_KEY = "balanced"`, `m7g.2xlarge`); `t4g.xlarge` is the 16 GB Light floor, not the default. Each tier's `approx_usd_per_hr` is the `PRICE_REGION` (`us-east-1`) on-demand rate, display only. The CLI prints it hourly and for a 30-day month with `price_basis(region)`, which in any other Region says it is the us-east-1 rate and that other Regions may differ; the dashboard size cards (`website/src/utils/crewSizeTiers.ts`) show the same figures and the `--size` key (a code constant, `SIZE_FLAG`, rendered in `<code>`), with the same note above them for another Region, and above them in every Region a note that a stopped crew still bills for its disk, and for any setup file kept in S3, until it is deleted (`stop()` pauses only compute). `test_cloud_sizes_ui_parity.py` pins the cards' shapes, prices and `PRICE_REGION` to this file. |
| `fargate/` | A crew's Fargate task definition and `RunTask` request produced as **data**, by pure functions that call nothing. `identity.py` recovers which crew an ARN belongs to and refuses a document naming more than one; `taskdef.py` holds the revision key and the `RegisterTaskDefinition` document; `runtask.py` holds the launch request and the closed set of overrides it may carry. See "Fargate task definitions as data" below. |
| `fargate_engine.py` | The `LaunchEngine` for Fargate, reachable through `engine_for("aws_fargate")` when -- and only when -- `cloud.json` carries a complete `fargate` block (see the `config.py` row and "The Fargate lane's configuration home" below). The lane is registered by `DefaultRemoteProvisionerProvider`, which appends the descriptor to `provisioners()` on the same condition; an absent or incomplete block leaves the lane unregistered rather than registered and refusing, and `engine_for` then raises the same `KeyError` an unknown id raises. Registration makes the lane reachable through the API and does **not** put a row in the Set-up picker: `kind` names a frontend form and no renderer claims this kind yet, so the dashboard skips it. Its teardown decides ownership from a task's tags: the `kirocrew:managed` marker is checked as a boolean gate **before** the identifier, so a task whose marker holds anything other than `true` is `UNMARKED` and is never stopped, and identity is then read under the imported `LAUNCH_TAG_KEY`. A running task this launch started but whose launch tag is absent or names another launch is `MISLABELLED`; both it and a running `UNMARKED` task carrying this launch's `startedBy` are REFUSED rather than deleted, and the plan returns `confirmed=False` naming the ARNs, because deleting on a `startedBy` match alone is a guess and reporting `True` would tell the operator their billing stopped when a task may still be running. Neither the marker's key nor its value nor the launch-tag key is spelled here; all three are imported from the modules that own them. |
| `microvm/` | The Lambda MicroVM lane (see "The MicroVM lane" below). `config.py` holds `MicroVmConfig`, the typed `microvm` block, judged complete-or-absent like the Fargate block. `api.py` is every `lambda-microvms` call, through `aws.run_aws` / `checked_json` only (no boto3), with `endpoint_url` for the local harness. `image.py` resolves a crew's image: reuse a built one by digest, or build it once. `recipe.py` zips the SAME crew recipe the Fargate lane builds (the headless runtime base plus that crew's signed bundle) so `CreateMicrovmImage` runs the build on Lambda. `payload.py` builds the run-hook payload, the one channel into the VM at boot: the SSM activation, references (never values) to the control secret and the model credential, and the crew generation. `record.py` is the crew store (below). `states.py` holds where a crew can be and the only function that moves it. `engine.py` is `MicroVmLaunchEngine`, the five-method `LaunchEngine`, reachable through `engine_for("microvm")` only when the block is complete. |
| `ui.py` / `wizard.py` | Terminal UI + the interactive launch flow. `ui.confirm` reads end of input as no whatever its default, so a closed stdin never consents to a stack or a `sudo` install ([cli.md](cli.md)). `_deploy_with_progress` runs the blocking deploy on a daemon thread and captures the `aws cloudformation deploy` child via a `proc_sink`, so a Ctrl+C on the main (poll) thread terminates it instead of orphaning it (~1800s). While it waits, `_stream_progress` prints each new stack event and, from the `Instance` event's physical id (the stack's `InstanceId` output exists only once the WaitCondition completes), the bootstrap's own phase lines from `/var/log/kirocrew-setup.log` over SSM as `[box]` lines (the `=== `/`--- ` markers, install.sh's `[n/m] <step>` headers so the 5-6 minute install phase shows which step it is on, and a `BOOTSTRAP FAILED` line, selected on the box from the whole log so none scrolls past between polls, each printed once, after one line naming the full log on the instance; raw build output is not streamed); at the `WaitCondition` one line says what AWS waits for and about when it gives up; 30 s with no new line prints the elapsed time. `ui.Spinner` adds the elapsed time to its live line once a wait passes 30 s, when the longer line still fits one terminal row (a wrapped line would add a row on every redraw); off a TTY, with `NO_COLOR` set to a non-empty value, or with `TERM=dumb` it prints each message once, so a log is never flooded. The sign-in wait (`login.wait_until_logged_in`, and `launch_engine`'s one-attempt-at-a-time loop) has a wall-clock budget, `login.SIGNIN_WAIT_SECONDS`, that the stated "about 2.5 min" names: after the first check, none starts once it is spent, and a check already in flight finishes, so the wait can run one remote check past it (`launch_engine`'s loop, that check and its 5 s pause). Its time left drives `Spinner.status`, which replaces the live line in a terminal, without the elapsed time since the line carries its own clock, and, off a TTY or with `NO_COLOR` set, prints it at most once a minute. Before its wait, `cloud destroy` says deleting usually takes a few minutes and AWS keeps going even if the terminal closes, and that the command's own cleanup (unregistering the instance, the source object, the saved tag) runs only after AWS confirms. Every `ui` line helper flushes, so piped or `tee`d output streams too. Off a terminal on Windows every `ui` helper prints ASCII stand-ins for its symbols (`─`, `—` and `·` as `-`, `→` as `->`, `…` as `...`): PowerShell decodes a captured or redirected stream with its own code page (OEM 437 by default) while `ensure_utf8_console` makes Python write UTF-8, so each symbol would arrive as mojibake (#34896). A Windows console and every POSIX stream keep the symbols. An unknown `--size`/`size_key` on the public `launch()` entrypoint yields a clean rc=1 + message, not an uncaught `KeyError`. Resuming a saved stack (`launch` after `stop`) first calls `_ensure_running_and_ssm_ready` — starts a `stopped` instance and waits for SSM `Online` before sign-in/tunnel (which are SSM-only and would otherwise fail); a `terminated` instance fails clean pointing at `--new`. A new launch persists `last_tag` to the launch record (via `_record_launch`) **before** provisioning, right after the prior pointer is cleared, so a Ctrl+C, a closed terminal or a failed deploy still leaves every `cloud` verb naming the stack; a write that fails there WARNS and the launch goes on, leaving "no target". A profile or Region `ec2.validate_profile` / `validate_region` rejects fails rc=1 before any AWS call, so it is never recorded as the default. A deploy that fails before any stack exists leaves a tag `status` and `destroy` report as not found, and a no-flag `list` follows that launch's region. A failed deploy ends with `_name_stack_left_behind`: when `find_stack` finds the stack it prints its status, that a `ROLLBACK_COMPLETE` stack does not bill (any other status may), and `kirocrew cloud destroy --tag <tag> --region <region>` (plus `--profile`) to remove it. A Ctrl+C during the deploy prints the stack name, that AWS may still be creating it and what its instance bills per hour, then `kirocrew cloud status --tag <tag>` and `kirocrew cloud destroy --tag <tag>`, each with the launch's `--region` and `--profile`, and re-raises so `handle_cloud` exits 130; it never deletes the stack or asks to. `_saved_launch_is_usable` ignores a saved tag whose stack is in a `_FAILED_STATES` status or has no instance and is not `CREATE_IN_PROGRESS`, so the next `launch` does not resume it as the saved deployment; discovery then names it as not offered ("A stack the record does not name is offered, never chosen" below). A saved stack still `CREATE_IN_PROGRESS` (a killed or interrupted launch) IS the saved deployment: the rerun keeps its pointer, says it is still being created, and `_wait_for_creating_stack` waits on `ec2.wait_for_create` while `_stream_progress` prints the same progress as a deploy, then resumes it; it never clears the pointer or creates a second stack. A stack that settles without an instance fails rc=1 with its status and `_name_stack_left_behind`, and a Ctrl+C during that wait prints the same `status` / `destroy` lines as one during a deploy (#32100). Under `-y`, when the sign-in step's code goes unapproved, `_verify_operational` runs with `relogin=False`: the launch starts no second code and ends signed out, pointing at `cloud login`; an interactive launch still asks before a new code. A launch that ends signed out never closes with the `is live on AWS` line: its closing summary warns that new chats will error, names the dashboard URL (or `cloud connect` when the tunnel did not open) and gives `cloud login` as the next step. |
| `templates/kirocrew-ec2.yaml` | The CloudFormation stack. Its `InstanceSecurityGroup` has no ingress (an `SshIngress` rule is added only when `AllowSshCidr` is set) and declares two allow-all egress rules, IPv4 `0.0.0.0/0` and IPv6 `::/0`: a declared egress list replaces the group's defaults, and on a dual-stack subnet the OS tries IPv6 first, so without the IPv6 rule the bootstrap download hangs. |
| `templates/kirocrew-microvm-base.yaml` | The account-and-region MicroVM stack, deployed by hand once, like the Fargate base: the launcher never creates a bucket or a key. It holds no networking, because a MicroVM launched with the egress connector has no security group or route table to place. Its resources: a KMS key and alias for the per-crew secrets, the recipe bucket, the image-build role Lambda assumes, the hybrid-activation role the guest's SSM agent registers under, and the execution role the crew runs as. Its outputs are the identifiers the `microvm` block names. |
| `templates/kirocrew-fargate-base.yaml` | The account-and-region Fargate stack: the ECS cluster and an egress-only security group with no ingress. One per account and region, shared by every crew's tasks, so deleting one crew's stack cannot delete the cluster its siblings run on. |
| `templates/kirocrew-fargate-crew.yaml` | Not deployed by any production path yet (the template says so). `source.ensure_crew_boundary` / `ensure_crew_exec_boundary` have one production caller, the `kirocrew cloud iam-boundary` admin step; no launch path calls them yet. The per-crew Fargate stack: the execution role (crew-scoped secret read, log write), a task role holding exactly the four `ssmmessages` channel actions, and the log group. Resource names are the ones `identity.py` derives (`kirocrew-crew-<crew>-exec`, `-task`, `/kirocrew/crew/<crew>`) and `taskdef.py` refuses a document that disagrees with, so a rename on either side becomes a launch refusal rather than a mismatch that runs. The task role's whole grant is four `ssmmessages` actions -- the channel the in-task SSM agent opens so a port-forward can reach the crew -- and it must never gain `secretsmanager:GetSecretValue`: the execution role holds that read, scoped to the one crew's secret namespace. Each role carries its OWN permissions boundary, both required parameters with no default, because a boundary caps to the intersection of identity policy and ceiling: `kirocrew-crew-boundary` permits exactly those four actions and `kirocrew-crew-exec-boundary` permits exactly the execution role's seven (the crew secret read, two log-stream writes, four ECR reads). One shared ceiling cannot fit both -- sized for the task role it denies the secret fetch and log-stream open ECS performs before the container starts, so no task launches; sized as their union it would admit the secret read under the role a prompt can reach. |

The two Fargate stacks publish the fields the launch engine's refusal at
`fargate_engine.py` lists, so each has exactly one place to be read from. The
base stack outputs `ClusterName`, `ClusterArn`, `SecurityGroupId`, `SubnetIds`,
`CpuArchitecture`, `Region` and `StackTag`; the crew stack outputs `Crew`,
`ExecutionRoleArn`, `TaskRoleArn`, `LogGroupName`, `SecretNamePrefix` and
`SecretArnPattern`. `SecretArnPattern` is asserted character-for-character
against the policy that grants the read, so an output cannot promise reach the
role does not have. The templates are verified statically and offline by
`test/test_fargate_scaffolding_contract.py`, which calls the `identity.py` and
`taskdef.py` derivation functions rather than restating their strings.

## Provisioning shape

CloudFormation stack, one `aws cloudformation deploy` (change-set based) from the CLI or
one `create-stack` for a launch with a fresh tag (the dashboard's and an app's), atomic
rollback, one-command `delete-stack` teardown. AMI resolves from the public
`resolve:ssm` Amazon-Linux-2023 alias per arch (no hardcoded AMI ids). A
`WaitCondition` + `cfn-signal` blocks the deploy until the gateway is healthy; a
failed bootstrap folds the on-box setup-log tail into the signal reason so the cause survives the rollback. Bootstrap failure reasons are normalized to printable ASCII before CloudFormation receives them; otherwise CloudFormation replaces the setup error with a charset error and masks it during rollback (`test_cloud_ec2.py::test_failure_reason_is_filtered_to_printable_ascii`). Before its first download the bootstrap appends `precedence ::ffff:0:0/96  100` to `/etc/gai.conf` when that line is absent, so the box sorts IPv4 addresses first for its whole life: the launcher checks only the subnet's IPv4 default route, and on a dual-stack subnet with no IPv6 route a client that tries a host's addresses one by one (Python's urllib, which fetches the engine) would stall on each IPv6 address in turn.

Bootstrap is reboot-resilient. UserData performs no package or build work directly:
it first copies its already-rendered script to
`/usr/local/sbin/kirocrew-bootstrap`, installs and enables the
`kirocrew-bootstrap.service` systemd oneshot, starts it without blocking, and
exits. If an account-level State Manager association such as
`AWS-RunPatchBaseline` reboots a newly-online managed node during npm/Vite,
systemd starts the same rendered script again on the next boot. Durable markers
under `/var/lib/kirocrew-bootstrap/` checkpoint installation separately from
successful WaitCondition delivery: a reboot after installation retries gateway
health and the success signal without replacing the checkout, while a reboot
before installation completes stops any partially enabled gateway and safely
reruns the idempotent install. Once `signal-complete` exists, later host reboots
skip bootstrap and only the normal gateway service starts.

The script writes `kcfetch.sh` and the gateway unit through unquoted heredocs, so
their variables expand at write time. Their bodies therefore carry no backtick:
bash would run the quoted word as a command while writing the file, comment lines
included (`test_cloud_ec2_heredoc.py`).

The instance bootstrap runs `install.sh --voice` on both its initial attempt and
retry. This installs the existing `voice` extra (`boto3` and
`amazon-transcribe`) before the gateway first imports its Transcribe provider;
installing those SDKs after startup would otherwise require a gateway restart.
Like every `install.sh` run it also downloads the pinned KAS engine into the
instance's data home (`kirocrew kas install`), and `agent.kas_bundle` stays unset,
so the box prefers that engine like every build. A failed download fails
`install.sh` (the engine guarantee): the bootstrap's one retry covers a CDN blip,
and a second failure fails the stack instead of bringing up a box with no engine.

When the installed module belongs to a valid source checkout, the launcher
packages that checkout and uploads it to a launcher-owned bucket
(`kirocrew-src-<account>-<region>`); the instance downloads it with its own IAM
role (`s3:GetObject` scoped to the single object). Wheel and desktop installs
have no checkout to package, so `ec2.deploy` omits `SourceBucket` by default and
the template clones the public repository instead. With no explicit ref and not a
dry run, `ec2.resolve_public_ref` pins the first release tag this build's version
names (`release_channel.release_refs`) that the remote confirms with `git ls-remote`
(`release_tag_exists`), so the instance runs the same release as this machine. The
probe masks the system and global git config, so on Windows it passes
`-c http.sslBackend=schannel`, the backend Git for Windows' installer writes to that
system file; without it git checks certificate revocation strictly and a
TLS-inspecting proxy fails the probe that the user's own git passes. That
clone is depth-1 at the tag, and **Update** on it keeps the pair: a release-build hub
runs `kirocrew update --release <its version>` there, which fetches only the hub's
release tag and moves to it, never to an older release (the bare update would fetch
`main`'s whole history and then refuse it as diverged); see
[instances](instances.md) `POST /api/instances/{id}/update`. On a
machine with no trusted `git` (most Windows desktops), and only for the default public
repository, `cloud/github_tag_probe.py` confirms the tag instead with one unauthenticated
HTTPS GET of GitHub's exact-ref endpoint (`/git/ref/tags/<tag>`), spawning nothing; a fork
with no trusted `git` is never confirmed. When no tag maps onto the version, or the remote
definitely has none of them (`git ls-remote` exit 2, HTTP 404), the template's `main`
stands and a WARNING says which, before the stack is touched; the unconfirmed-tag one says
in plain words that the cloud crew will install the development build from `main`, which
this Kiro Crew may refuse to pair with. `kirocrew cloud launch` also prints a warning line
saying so (`ec2.deploy(on_main_fallback=...)`), since without `-v` its terminal shows only
errors and `SECURITY` warnings of Kiro Crew's own records ([cli](cli.md) Verbosity). When a probe could not tell (no network, a refused
certificate, a rate limit, a timeout) and no tag was confirmed, the launch stops with an
`AWSError` before anything is created, naming the fix (reach `api.github.com` over HTTPS:
the system certificate store or `HTTPS_PROXY`, or install `git`). An
explicit ref always wins, and a dry run never probes the network. An explicit
`ship_source=True` remains fail-closed rather than packaging an unrelated
`site-packages` ancestor.

When that confirmed tag is cloned from the default public repository, the instance
installs the release's prebuilt dashboard instead of building it with npm and vite.
`release_dashboard.signed_wheel` reads the release's signed per-version manifest
(`<CDN>/cli/<channel>/<version>/cli-manifest.json`) with one bounded GET, validates it
with `wheel_engine.parse_and_validate_manifest`, requires its version to be this
build's and `feed_trust.verify_manifest_signature` to pass, and only then passes the
pure wheel's URL and signed SHA-256 as `DashboardWheelUrl` / `DashboardWheelSha256`
(each `AllowedPattern`-bounded: the canonical default-CDN wheel URL, a hex digest).
The bootstrap downloads the wheel (bounded curl), checks that SHA-256 before using a
byte, stages only its `kiro_crew/static/dist` and sets `KIROCREW_PREBUILT_FRONTEND=1`
for that run; `install.sh` skips its build only when the bundle's `build-id.json`
`websiteTree` equals the clone's own `HEAD:website`. Every failure (no manifest, a
manifest or signature that fails, a version mismatch, an unreachable CDN, a checksum,
extract or tree mismatch) logs or prints one line and builds on the instance as
before; nothing about it refuses a launch, and the CDN host is not a preflight
download host. A Windows launcher with no trusted `openssl` (none in the system
folders and no Git for Windows in its default Program Files folder, so the
signature check is False), a stamped or desktop-spelled insider build (no manifest
under that version, or a version outside the release grammar), a nightly, a `KIROCREW_CDN_BASE` override,
an explicit ref, a checkout, a fork and a dry run all build as today. An LTS build
looks under the channel `release_channel.channel` gives its version, and whatever it
finds is used only under the same `websiteTree` guard. Re-deploying an existing stack
whose lookup now answers a pair changes UserData, as a hub version change does; one
whose lookup now fails keeps the stack's earlier pair (`cloudformation deploy` reuses
an omitted parameter), which the instance still checks against its own SHA-256 and
`websiteTree`. Pinned by
`test_launch_engine_ref.py::TestDeployPinsTheRef`,
`test_cloud_release_dashboard.py`, `test_cloud_ec2.py::TestPrebuiltDashboard`
and `test_installer_prebuilt_frontend.py`.

`discover_network` is **egress-kind-aware**, not just "has a default route":
`_subnet_egress_kinds` classifies each subnet's effective route table (explicit
association, else the VPC main table) as NAT (`NatGatewayId`/`NetworkInterfaceId`
default route) or IGW (`igw-` default route). In the default VPC its own default
subnets (`DefaultForAz`) with an IGW route come first: a NAT subnet someone added to
that VPC (another team's private subnet, say) is not the owner's choice, and its NAT
gateway or route can go away without a word to the owner. After them, and in the
only-VPC fallback below, it prefers a **NAT** subnet (works regardless of a public IP),
then an **IGW** subnet — and the launcher threads the
resolved egress kind into the template's `AssociatePublicIp` parameter: **IGW →
`true`** (the Instance `NetworkInterfaces` block attaches a public IP, so an
IGW-routed subnet works even when its `MapPublicIpOnLaunch` is false), **NAT →
`false`** (a private-subnet instance gets NO public IP — it would be unused
surface and can violate SCPs that deny RunInstances-with-public-IP). A subnet
with only a local route (no 0.0.0.0/0 egress) is never chosen — the deploy would
otherwise hang to the `WaitCondition` timeout. An **explicit** route-table
association overrides the main table even when it has no egress: a subnet bound
to a local-only table is treated as no-egress (excluded from the main-table
fallback), so it can't be mistaken for having the main table's egress. A NAT or
IGW default route whose `State` is not `active` (`blackhole`: the NAT gateway or
interface it points to was deleted, or the IGW detached) gives no egress either, and
`_subnet_egress_kinds` returns its target beside the egress map, so both
refusals name the dead route (subnet and target) instead of only asking for a
route the table already has.

An internet-gateway subnet also needs **VPC Block Public Access** to let its
traffic through. In `block-ingress` or `block-bidirectional` mode a host's traffic
through an internet gateway is dropped unless an `allow-bidirectional` exclusion covers
its VPC or subnet (an `allow-egress` exclusion lets traffic out only through a NAT
gateway or an egress-only internet gateway), so a host there gets a public address but
reaches neither the internet nor SSM through the internet gateway, and the launch would
wait for its `WaitCondition` until it times out.
`ec2_block_public_access.blocked_subnets` reads each internet-gateway subnet's own
state (`BlockPublicAccessStates` in the `describe-subnets` rows it already has; EC2
applies the exclusions and, for a shared subnet, the owner's setting, so an excluded
subnet reads `off`) and leaves out every subnet in either blocking mode. With none
left it refuses before any stack is created (the source uploaded for the launch is
deleted, best effort; the account-wide boundary policy and source bucket stay, as for
any refused launch): an `AWSError` whose `action` is `ec2:DescribeVpcBlockPublicAccessOptions` and
whose `summary` names the subnet's mode, what was refused (the pinned subnet, or the
VPC's internet-gateway subnets this launch can use) and the Region, says what the internet gateway can no
longer carry (downloads and SSM; it says nothing of SSM endpoints), and gives the fix:
a subnet routed to a NAT gateway that Block Public Access lets out (in
`block-bidirectional` mode the gateway's subnet needs an `allow-egress` exclusion), or
an allow-bidirectional exclusion for the VPC or subnet. A `--subnet` pin to
such a subnet is refused the same way, so the dashboard's subnet check answers it as
`invalid_subnet` under the Subnet ID field. A row with no state (an `aws` CLI too old
to know the field) logs one INFO line and counts as not blocked, so the launch chooses
as before. The internet-gateway check makes no new AWS call.

A NAT route is cut off too in `block-bidirectional` mode: a public NAT gateway's own
traffic leaves through the internet gateway of the gateway's subnet, so the host behind
it has no egress unless that subnet has an exclusion (`allow-egress` is enough; the
subnet then reads `block-ingress`). `ec2_block_public_access.cut_off_nat_subnets` reads
the NAT gateway each candidate's default route names (`describe-nat-gateways`) and that
gateway's subnet state, and discovery moves on to the next candidate for one that reads
`block-bidirectional`; with no subnet left the refusal names "the NAT and internet-gateway
subnets". Discovery makes the call only when a subnet of the VPC reads
`block-bidirectional` (a route names a NAT gateway of its own VPC, so the rows it has
already show the mode). A `--subnet` pin to such a NAT subnet reads the gateway and its
subnet and is refused the same way ("subnet <id>'s NAT gateway"). A route to a network
interface (a NAT instance) is not looked up. A lookup that fails counts as not cut off, as a
row with no state does: a participant in a shared VPC cannot describe its NAT gateways.
`ec2:DescribeNatGateways` is inside the launcher policy's `ec2:Describe*`, so the policy needs
nothing new.

With no default VPC, discovery falls back to the Region's only VPC (none, or two
or more, is the "no default VPC" error, which gives the Region and the count of
other VPCs and names the Subnet ID field beside `--subnet`; the no-egress and
private-zone refusals name the field the same way). That pick is the launcher's, not the
user's, so `discover_network(on_fallback=...)` hands one sentence naming the
region, the VPC, the subnet and its egress (NAT or internet gateway), saying the
launch goes on and that a subnet ID picks another network next time, to
`ec2.deploy(on_network_fallback=...)`'s caller, after discovery and before
`cloudformation deploy` runs. `kirocrew cloud launch` prints it as an info
line; the dashboard launch job shows it as the provision step's detail
(`run_launch` passes the callback only to an engine whose `provision` takes the
keyword, so downstream provisioners are unchanged) until the step finishes. The
default-VPC path and `--subnet` say nothing new.

Below that sentence, on its own line, the provision step's detail names its
sub-step. `RealLaunchEngine.provision(on_progress=...)` reports "Creating the
instance…" at once, then reads `ec2.list_stack_events` every ~12 s on a daemon
thread while `ec2.deploy` blocks, and reports "Installing Kiro Crew on the
instance…" once an `Instance` event reads `CREATE_COMPLETE` (stack events
cannot separate the install from the crew starting, so there is no third
sub-step). `run_launch` passes `on_progress` the same way, only to an engine
whose `provision` takes it. The poll is best-effort: a failed read is ignored,
`provision` stops it on return or raise without waiting for a read in flight,
and a report after that is dropped, so it never overwrites the instance id,
failure text or rollback text `run_launch` writes next. The dashboard adds,
under the running provision step on the launch card and under the "Setting up"
row's status, the time since Launch (`created_at`, on the shared 1 Hz
clock); past 6 minutes a built-in (`aws_ec2`) job reads "Past the 6-minute
estimate, … so far" instead. A cancelled job's active provision step is its
removal, so neither place shows that time, only the rollback's "Removing
`<tag>`…". Once the launch sent from Set up a new Crew is cancelled, the line
beside the Launch buttons starts "Cancelled." rather than "Launched.".

A launch card closes only when the launch needs nothing more
(`launchCardDismissable` in `website/src/pages/settings/remoteCrewPanelModel.ts`):
the job is `done`, its crew is registered with no error, and its sign-in is
confirmed with no code left. Such a card shows a Hide card button and also
closes by itself `LAUNCH_CARD_SHOWN_MS` (2 minutes) after the job's last write
(`updated_at`). The closed job ids stay in this browser's `localStorage`
(`mc-cloud-launch-dismissed`, the last 50), so a reload does not bring the
card back. A failed, cancelled or running launch, or one still waiting on
sign-in, keeps its card.

`launch --subnet <subnet-id>` (and the optional Subnet ID field in Settings ›
Remote Crew › Add Crew › Set up a new Crew, which reaches the same `ec2.deploy(subnet_id=...)`
through `launch_engine`) bypasses discovery entirely —
`resolve_explicit_subnet` pins the launch to the given subnet (the only way to
target a dedicated/private-subnet VPC while a default VPC exists, since
discovery always prefers the default VPC). The explicit path keeps discovery's
launch-time guarantees: the subnet must exist in the region, its AZ must offer
the chosen instance type, and it must pass the same `_subnet_egress_kinds`
egress check (NAT or IGW) — each failing fast with actionable text instead of
hanging to the `WaitCondition` timeout (the no-egress refusal offers leaving the
subnet unset or choosing one with a NAT or internet-gateway route before a
route-table change), and the same NAT→no-public-IP /
IGW→public-IP parameter wiring applies. The dashboard also runs the same
`resolve_explicit_subnet` check when Launch is chosen, before a job exists: a
refusal of the subnet itself answers 400 `invalid_subnet`, shown under the
Subnet ID field, and any other AWS failure of that check answers 502
`aws_call_failed`; the job's own check in `ec2.deploy` stays. `--subnet`
applies only to a **new** stack; reusing an existing stack warns
interactively that its network is fixed, and **hard-fails under `--yes`** — a
script's explicitly requested pin must not be silently ignored.

`launch --instance-type <type>` is the terminal side of the launch form's custom
instance type: it replaces the size tier with `instance_types.custom_tier(type,
profile, region)`, the same Region-offerings and 16 GiB check the launch engine
runs, and that tier's architecture picks the image (so `--ami` is checked against
it like a tier's). `cli_cloud` refuses a name `validate_name` rejects, or one given
with `--size`, with rc=2 before the wizard starts; the wizard refuses a type the
Region does not offer, or one under the memory floor, with rc=1 before the account
confirmation, and an AWS failure of the offerings read names the missing action
like any other. A custom tier carries no price, so the wizard says so instead of
printing the `$0.00` its `approx_usd_per_hr` holds. The type applies to a **new**
stack only, under the same existing-stack rule as `--ami` below.

`launch --ami <ami-id>` and `launch --extra-packages <names>` customize a
**new** box only, with the same existing-stack rule as `--subnet` (warn
interactively, hard-fail under `--yes`). `--ami` fills the template's
`CustomAmiId` (the `HasCustomAmi` condition picks it over the SSM-resolved
AL2023 image). Once the size is known, before the account confirmation, the
wizard reads the image's architecture (`ec2.assert_ami_matches_tier`, one
`describe-images` call) and refuses an image built for another architecture than
the size runs, naming both and the sizes that fit it, so nothing is created; the
template would otherwise fail only at the `Instance` resource, after the role
and instance profile exist. A read that fails is logged and refuses nothing:
CloudFormation still judges the image. `--extra-packages` is validated by
`ec2.normalize_extra_packages` (allowlist charset, no leading `-`, at most 256
chars) and fills `ExtraPackages`, which UserData installs one name
at a time, skipping one dnf cannot find. Both template parameters carry an
`AllowedPattern` mirroring the CLI, and `ExtraPackages` a `MaxLength` that the
UserData size test renders at its worst case. With neither flag the deploy argv
is unchanged.

The optional SSH CIDR is also **normalized** (host bits cleared, `1.2.3.4/24` →
`1.2.3.0/24`) so the SG ingress rule is canonical. `get_stack_failures` sorts the
specific bootstrap reason ahead of CloudFormation's generic `[WaitCondition]`
cascade lines (events are newest-first, so the generic line would otherwise bury
the root cause), and drops the generic noise entirely once a specific reason
exists.

A failed deploy names the denied action from the CLI's stderr or, when that is
generic, from a failed stack event (a denial CloudFormation meets creating a
resource, such as `iam:PassRole` for the instance). The WaitCondition's reason
is not read for it: it is the instance's own setup log, not a grant the launcher
policy owns. A named action sets `missing_action` and puts
``grant `<action>` (see `kirocrew cloud iam-policy`) and retry`` right after
`creating the stack failed:`, ahead of the raw error, so the dashboard's
400-character error keeps it and `cloud launch` prints its grant line instead of
the `--keep-on-failure` tip. On a build with host policies, a denied
`iam:AttachRolePolicy` leads with the second policy from
`kirocrew cloud iam-policy --host-policies` instead and takes no
`missing_action` from the events: the first policy already grants the one attach
it allows. `aws.checked`, `find_stack` and the boundary read put their remedy
ahead of the raw error the same way. The CLI's stderr is kept whole, so the stack
name in its `describe-stack-events` command is not cut.

An error with a plain cause also carries it alone as `AWSError.summary`, and
AWS's own text (the stderr, plus the stack events for a deploy) as
`AWSError.detail`: `deploy_error`, `aws.checked` on a denial, a denied stack
read (`ec2.find_stack`), a denied permissions-boundary read or create, and an
absent boundary only an admin may create set both. A launch job that fails on
one saves the summary as `error` (and the failed step's detail) and the raw
text, whole, as `error_detail`, so the dashboard shows one sentence with no
account id or assumed-role ARN and folds AWS's text under "Show the AWS error".
Any other error keeps its first 400 characters as `error`. The job also keeps, as
`missing_action`, the first denied action that attaching the launcher policy lifts.
A failure can hold several refusals (`AWSError.denials`: the stderr and the failed
stack events, without the `WaitCondition`'s), and `iam.grantable_action` judges each
by its own text, so the error's sentence may name another one. Passed over is a
refusal by a Deny statement or by a limit above the user or role (a service control
policy, a permissions boundary), one of an action or resource the launcher policy
does not allow, as with a KMS action on a source bucket's own key, and
`iam:AttachRolePolicy` on a build with host policies. With none left it is empty. The
failed card of a built-in EC2 launch that has one says that an AWS administrator can
also attach the whole launcher policy, and copies it (`GET /api/cloud/iam-policy`). A
Windows gateway, which refuses that read, shows no such help.

With no denied action named, a failed stack event that carries an EC2 account
refusal puts its plain cause and next step in the same place: a vCPU quota with
no room for the size (EC2's "current vCPU limit" message) names the size's vCPU
and asks for a higher Running On-Demand Standard instances quota (L-1216C47A) in
Service Quotas, or a smaller size when one exists; an account still being
validated (EC2's "in this region is being validated" message) says to retry once
AWS confirms. The match is on EC2's message because CloudFormation's resource
handler drops EC2's error code from the reason. `missing_action` stays unset.
`ec2_failure.py` owns this cause text; `ec2.deploy` raises the error it builds.

When EC2 has no capacity for the size in the zone the launch used (EC2's
"do not have sufficient ... capacity in the Availability Zone you requested
(<zone>)" message, or `InsufficientInstanceCapacity`), a **new** stack on a
subnet the launcher picked moves to another zone: `deploy` deletes the refused
stack, waits for the delete to confirm, and calls `discover_network` again with
`skip_zones` holding every zone that refused, so the next pick is a subnet with
egress in an untried zone that offers the size. Each pass skips one more zone,
so the retries stop when the zones run out, a zone repeats, or the delete does
not confirm. Before each retry `on_network_fallback` gets one sentence naming the
zone that refused and the next subnet (the dashboard shows it as the provision
step's detail, the CLI as an info line). The final failure leads with the plain
cause: the zone that refused, or every zone tried when the launch moved, then the
next step: the same-size tier on the other architecture (for example
`balanced-x86`) or another Region. A `--subnet` / Subnet ID pin, a reused stack
and `--keep-on-failure` never move; the pinned case also says to clear the
Subnet ID so the launch can try the other zones. The uploaded source is removed
only when the launch finally fails. A cancel stops the launch: `deploy` asks its
`cancelled` callback (the dashboard's launch job passes its cancel event) right before
the first create, before it deletes a refused stack and again after the delete, and
once it answers True it creates no new stack (after a refusal it raises the refusal). The launch job reads a provision
failure that follows a cancel as the cancel, so the job ends `cancelled` and its
rollback removes whatever stack is left.

Teardown removes the uploaded source object as part of the contract: after a **confirmed** `delete-stack`, `source.delete_source` returns `{removed, uri, error, no_bucket}` (`no_bucket` when S3 answered `NoSuchBucket`). If the stack delete itself did not confirm, the source object and `last_tag` pointer are preserved and the CLI exits non-zero.

Destroy keeps two shared resources on purpose: the IAM boundary policy the crew's role was capped by, and the per-account, per-region source bucket (only the crew's object in it is deleted). `ec2.describe` reads both names from the stack's `PermissionsBoundaryArn` and `SourceBucket` parameters (`boundary_policy`, `source_bucket`), and `cloud destroy` lists them, with what each bills, before it asks and again after its last line. That line says "all AWS resources deleted" only when it lists nothing.

A cleanup nobody is waiting on goes through `source.discard_source`: a failed launch,
a confirmed rollback (`RealLaunchEngine.discard_source`, called by `launch_job._teardown`),
and the dashboard's and an app's delete. An archive S3 refuses to delete is logged as a
warning and kept as one sentence on the launch record (`LaunchJob.source_left`), which
Remote Crew shows until the owner closes it. A crew launched from a terminal has no
launch record, so its sentence goes to the notification bell. It is not retried by tag once the stack is
gone.

The upload leaves out what a host never reads (`source._DEV_ONLY_PREFIXES`): the tests,
the design documents, the CI files and the dashboard's test and capture folders.

A `describe-stacks` answer with no readable stack is an error, never "no stack"
(`ec2_failure.described_stack`), so no delete or rollback reads it as already gone.

`NoSuchBucket` counts as removed: only a source upload creates the bucket, so a launch from an installed package (no checkout to ship) left nothing behind and destroy says nothing about it. When the object really could not be removed, destroy warns and its last line names only the stack, never "all AWS resources deleted". A stack with no `InstanceId` output (one still being created, or a create that failed) prints `(id unknown)` in `destroy` and `status` where the id would go. `status` then shows the stack status where the instance state would go, and `gone` for an instance EC2 no longer has. `destroy --dry-run` makes the same stack lookup as the real run before it prints the delete command, so a stack that is gone reads `nothing to remove` in both.

The automatic delete is owner-pinned: `source.delete_source()` issues `s3api delete-object` with `--expected-bucket-owner`, which `test_cloud_source.py::test_delete_source` pins. The pin is load-bearing because a bucket name freed by teardown can be re-registered by another account, and only the `s3api` form accepts it -- `aws s3 rm` has no equivalent flag.

When that delete fails, `cli_cloud._cloud_destroy()` prints an unpinned `aws s3 rm <uri>` as the manual fallback, with no profile, region, or owner pin. That fallback drops the anti-squat guarantee the rest of this module maintains, so an operator who follows it can delete against a replacement bucket instead of the one teardown owned. The owner-pinned equivalent is `aws --profile <profile> --region <region> s3api delete-object --bucket <bucket> --key <key> --expected-bucket-owner <account>`.

## The Fargate lane's configuration home

`cloud.json` gains an optional `fargate` block. It is the only place the Fargate
lane is configured today: there is no wizard step and no dashboard renderer, so an
operator writes it by hand.

| Field | Meaning |
|---|---|
| `cluster` | the ECS cluster the task runs in |
| `subnets` | list of subnet ids; at least one required |
| `security_groups` | list of security-group ids; at least one required |
| `image` | the container image, **digest-pinned only** (`<repo>@sha256:<64 hex>`) |
| `secrets` | list of `[canonical name, ARN]` pairs; one must be named for the model credential |
| `cpu_architecture` | `X86_64` or `ARM64`; defaults to `X86_64` |
| `assign_public_ip` | JSON boolean; defaults to `false` |
| `internal_only` | JSON boolean; defaults to `false`. The operator's claim that this lane runs their OWN crews and that they bear the risk of what those crews read. With it the container starts the model subprocess **unsandboxed**, which is what lets it run on Fargate at all. It does NOT mean "no untrusted input reaches this task" — see the security model for the exposure it accepts |
| `task_ttl_seconds` | how long one task may run before the launcher stops it; JSON integer above zero; omitted takes the engine's own default |

`task_ttl_seconds` is the operator-reachable half of `TaskBounds`. Before it the
bound existed only in code: `engine_for` built the engine with no `bounds`, so the
six-hour default was reachable only by editing Python, and because `reap` runs only
from `provision` it was applied at the owner's next launch rather than at six hours --
so a task the RFC itself says may run for hours was stopped mid-work by that launch,
with no way to ask for longer and nothing on any product surface saying where the
number came from. It is **optional**, and an omitted key is carried as `None` rather
than as a copy of the default, so `fargate_engine.DEFAULT_TASK_TTL_SECONDS` and
`DEFAULT_MAX_RUNNING_TASKS` stay the single answer to "how long, and how many" -- a
block that omits it produces exactly the behaviour the lane had before the field
existed. The key carries `task` because this lane already has a second TTL an operator
meets, `connect.mint_token`'s `ttl="6h"` session token, and the two bound different
things. `FargateConfig.task_bounds()` is the one place that key name maps onto the
engine's `ttl_seconds`.

The bound is enforced at TWO points, and the second is the one that reaches the case
the first cannot. `provision` sweeps the cluster before it launches, which clears a
leftover from an earlier launch; it cannot reach a cluster whose last launch has
already happened, so a task leaked by an owner's final launch bills until someone
reads an invoice. The launcher therefore also derives the same number into the
`RunTask` container override as `SMC_TASK_TTL_SECONDS`, and the crew supervisor stops
its essential container once that deadline passes. The task's own deadline needs no
scheduler, no further launch, and no gateway running. Both points read one number, so
they cannot name different lifetimes, and the sweep measures from the task's
`startedAt` while the in-task deadline starts when the supervisor begins waiting --
earlier, so where a launch does happen the sweep is the one that fires.

Two things an operator should expect from the in-task half. It takes effect only in an
image that carries it, and the image is digest-pinned in this file, so a task launched
against an older digest is bounded by the sweep alone until the pin moves. And a task
that stops itself leaves its crew record behind for the same reason a crash or an
out-of-memory stop does: the record lives with the gateway, and a container cannot
reach it.

A lifetime stop is an ORDERLY stop. The supervisor exits zero on it, so an expiry does
not appear on the console beside a crash loop; the container log names the reason.

The OTHER half of `TaskBounds` is deliberately not operator-reachable.
`DEFAULT_MAX_RUNNING_TASKS` stays fixed at the engine's value, because
`fargate_engine` describes it as a ceiling on the population an operator reaches "only
by fanning out deliberately or by leaking, and the second is what it exists to catch"
-- a `cloud.json` key that raised it would work against the thing it is for. Raising
the cap is a code change, so the population stays bounded whatever lifetime the file
asks for.

There is deliberately **no ceiling** on `task_ttl_seconds`. The string and list bounds
below exist because an unbounded value read from this file is a gateway
memory-exhaustion surface, and an integer is neither; a maximum lifetime would instead
be a second invented number, which is what an operator-reachable field exists to stop
being necessary. A very large value is an operator asking for effectively no lifetime
bound, and the engine's fixed running cap still holds the population. What it does NOT buy is a
sweep: because `reap` runs only from `provision` (below), a large value means a task on a
cluster nobody relaunches bills for as long as it is asked to, so the ceiling's absence
and the lazy enforcement compound rather than cancel. Because that is a decision
rather than an oversight, it is pinned:
`test_no_ceiling_is_imposed_on_the_lifetime` drives a day, a week, a year and `10**12`
through `from_mapping` and `task_bounds`, so a later clamp at any of those thresholds
reddens instead of silently falsifying this paragraph.

This closes only the **configuration** half of the lazily-enforced bound. `reap` is
still called only from `provision`, so a cluster whose last launch has already happened
is never swept by the launcher; the in-task `SMC_TASK_TTL_SECONDS` deadline above is
what bounds such a task (in an image that carries it), and no periodic sweep caller
exists.

**Incomplete means absent.** A block missing any required field, naming a movable
image tag, carrying a secret entry that is not a two-string pair, or carrying an
`assign_public_ip` that is not a JSON boolean, leaves the lane **unregistered**
rather than registered and refusing every launch. The credential secret is part of
that judgement because `taskdef` refuses a definition that delivers none, so a
block without it would register a lane that rejects every launch through it. The
whole secret **set** is judged, by calling the engine's own `secret_destinations`
and `sole_binding`: a valid credential reference sitting beside a malformed one, or
beside one belonging to a different crew, voids the block rather than registering a
lane whose every launch then fails. A present-but-non-boolean value in ANY boolean
field voids the whole block rather than being coerced, because coercion would read the
string `"false"` as true — on `assign_public_ip`, which decides network exposure, and on
`internal_only`, which decides the trust boundary. That rejection is written once over
the dataclass's boolean fields for the same reason the string one is: a hand-written
branch per field is exactly what let `cluster` keep coercing after `assign_public_ip`
was fixed one field over. `internal_only` is deliberately NOT part of the completeness
judgement — a lane that does not claim it is a complete, usable lane that simply cannot
run where there is no user namespace, which is every lane's behaviour before the key
existed. For the
same reason **no** string-typed field is coerced: `str()` would turn JSON `false`
into the non-empty string `"False"` and register a lane against a cluster that does
not exist. The rejection is written once over the dataclass's string fields, so a
field added later is covered without a new branch. The bound number is read under
the same discipline and by the same derivation: absent means the operator did not say,
so the engine's default applies, while a present value that is not a JSON integer above
zero voids the block. `true` is refused by name because `bool` is a subclass of `int` in
Python, and would otherwise read as a lifetime of one second; the range half is delegated
to `TaskBounds`, which owns it, rather than copied here.

The block is read **per call**, so editing `cloud.json` takes effect on the next
request and deleting the block removes the lane, with no gateway restart. A read
failure yields no lane rather than an exception, because the read happens while the
provisioner list is being built and raising would hide the `aws_ec2` lane too.

## The MicroVM lane

A crew on the `microvm` lane runs in a Lambda MicroVM in the owner's account, built
from the same two inputs as a Fargate crew: an AWS-managed base image and that
crew's signed bundle. The platform terminates a MicroVM at a fixed maximum
lifetime, so the lane launches a crew, reaches it over SSM and serves its turns
while it lives. Its home lives on the VM's disk and goes with it; keeping it
(archive, restore, suspend an idle crew) is a later change. The operator guide is
`docs/guides/remote-crew-on-microvm.md`.

**Configuration home.** The optional `microvm` block in `cloud.json`, read by
`config.py` and judged by `MicroVmConfig.from_mapping`. Like the Fargate block,
incomplete means absent: the lane is registered by `DefaultRemoteProvisionerProvider`
(`MICROVM_PROVISIONER_ID = "microvm"`) only when the block is complete, and
`engine_for("microvm")` otherwise raises the `KeyError` an unknown lane raises. The
block holds identifiers only, never a secret value: the base image ARN, the build
role, the recipe bucket and the bundle path (or a pinned prebuilt
`image_identifier` with its `image_version`, which must go together), the KMS key
for the per-crew secrets, the secret path prefix (`kirocrew/crew` by default), the
model-credential secret reference, the execution and activation roles, the log
group and an optional `wall_seconds`. Most of these are the outputs of
`templates/kirocrew-microvm-base.yaml`.

**Connection.** A launched crew is recorded as an Instances row with
`provisioner_id = "microvm"` and the plain `ssm` connection method, aimed at the
guest's `mi-` managed-node id. The crew is headless (no dashboard), so the
instances layer mints no token and points the health probe at the front's
`/health` (see `instances.md` §16). The gateway sends it turns through
`POST /api/instances/{id}/crew-turn`, which reads the per-crew control secret and
sends it on every turn (`instances.md`, the routes table).

**The crew store.** `microvm/record.py` keeps one record per crew in
`microvm_crews.json` under `config_dir()`, beside `cloud_launch_state.json`: a
file of its own because it is a collection that grows by crew, written with
`atomic_write` under a writer lock and bounded in size before it is parsed. It is
product-owned state and never the operator's `cloud.json`. A record carries what
a recovery needs and nothing can rebuild: the `microvm_id` teardown terminates,
the `activation_id` (so a launch that failed after minting one is visibly a leak),
the control secret reference and the served crew name a turn needs, and `wall_at`,
when the platform will take the VM. Because teardown acts on the stored
`microvm_id` with no tag to cross-check, a writable copy would let a sandboxed
process choose which VM the next delete destroys, so the file is a write-protected
target in `security/paths_lists.py`.

**The lane borrows nothing from an app.** The Docker build context the recipe zips is
core's own crew runtime, `kiro_crew/crew_image/runtime/` ("The crew container runtime"
below), and the bundle digest is computed by core's own bundle builder ("The crew bundle
builder" below). `recipe.runtime_dir()` answers `kiro_crew.crew_image.RUNTIME_DIR`, and
`recipe.runtime_path(name)` answers `RUNTIME_DIR`, `BASE_DOCKERFILE`, `CREW_DOCKERFILE`,
`MICROVM_DOCKERFILE`, `SSM_AGENT_CONFIG` and `CONTAINER_DIR` from it on each call; none is a
module attribute, so `recipe` holds no module `__getattr__` and mirrors no surface. No
`crew_runtime` seam provider is asked, so the recipe does not depend on any app.
The sandbox-masked staging root that `api.staging_dir` cuts a secret's file under is
core's own (`deploy/transfer_staging.py`, the `transfer-staging` leaf), so it needs
no app; a root it cannot cut raises rather than falling back to the shared temp
directory, which a same-UID agent could read.
`test_cloud_microvm_recipe.py::TestTheRuntimeIsCoresOwn` pins the
first, and `test_deploy_transfer_staging.py` the second.

## The crew bundle builder

`kiro_crew/crew_packaging/` curates an owner's local crew into the four-entry bundle the crew
image copies in: `agent.json`, `mcp.json`, `manifest.json` and `skills/`. Packaging a crew is a
core deployment capability: the Fargate lane builds its crew layer from that bundle, the
MicroVM lane zips it and keys its image cache on the builder's own `bundle_digest`
(`recipe.bundle_digest_of`, which imports the builder only when called and needs no app), and
the crew image's `Dockerfile.crew` (`crew_image/runtime/`) only consumes the directory it writes. It runs as
`kirocrew crew-bundle` (an operator command; see `cli.md`), whose parser hands every argument
after the command name to the builder's own, so the verbs, their flags and `--help` are the
builder's; or as `python -m kiro_crew.crew_packaging.build`, the same parser under that
`prog`. It imports as `kiro_crew.crew_packaging.build`. `plan` writes a deny-by-default
review template into `--out` and prints the decision set; `build`, the default verb, writes
the bundle and prints `SMC_BUNDLE_JSON=<report path>` as its last line. Every refusal is an
`ExportRefused`, printed as `refused: <reason>` with exit status 2.

The build fails closed. It refuses at its entry on a platform with no descriptor-relative
no-follow open (Windows, feature-detected rather than named). It refuses a read when
`kiro_crew.hooks` -- the hard-link, sensitive-path and UNC authority -- is not importable, and
it refuses an external prompt reference when `kiro_crew.security.is_sensitive_path` is not. It
ships a skill or MCP server only when a
signed plan selects it and its content still matches the pin the review recorded. And it
refuses, rather than skips, anything it cannot read, scan or hash.

### Builder composition and ownership

`crew_packaging.build` is the builder's only import path and patch surface. What it runs lives
in the private package `crew_packaging.pipeline`, one owner per responsibility, lowest layer
first:

| Owner | Holds |
|---|---|
| `pipeline/contract.py` | the bundle, plan and report versions, `PLAN_FILENAME`, the staging top-level names, the read ceiling, `ExportRefused` |
| `pipeline/scan.py` | `scan_text` and its detectors: the local hard patterns, the canonical detector and redactor when importable, the bounded base64 decode pass, the bare-secret detector. A finding never carries the matched bytes: a pattern finding shows at most four characters and the length, a repo-redactor finding carries the redactor's length-only warning, and a decode-budget overflow carries a not-scanned notice |
| `pipeline/sensitive.py` | `refused_by_name`, `refused_by_location` and the standalone floor `_looks_sensitive_standalone`, checked with the shared validator and never instead of it |
| `pipeline/pinned.py` | the platform predicate and the entry refusal, redirect detection, the reparse-safe walk, per-component no-follow directory pins, the leaf readers |
| `pipeline/destination.py` | the `--out` UNC screen, the parent check before a `mkdir`, and the one no-follow writer every plan, marker, report and staged leaf goes through |
| `pipeline/hashing.py` | the skill content pin `_tree_hash`, that pin over the staged copy, and `bundle_digest` |
| `pipeline/crew.py` | `_validated_crew_name`, `_refuse_unless_launchable`, `resolve_crew`, and the agent-spec read |
| `pipeline/candidates.py` | skill and MCP candidate enumeration; a candidate carries its pin or the reason it can never be included |
| `pipeline/plan.py` | the review template, the guarded `--allow` read, `merge_plans`, `verify` and the decision set |
| `pipeline/prompt.py` | the `file://` persona read: the UNC and redirect screens before resolution, the fences on the one resolution, the read bound to the pinned anchor's identity |
| `pipeline/spec.py` | `build_spec`: the inlined prompt, the dropped keys, the approved and cleaned MCP servers, the narrowed tool grants |
| `pipeline/layout.py` | the staged leaf writes with their last-chance scan, and the selected-skill copy |
| `pipeline/staging.py` | the per-run staging marker, the ownership proof by path and through a held descriptor, and the private-aside disposal that deletes only the tree that proof verified |
| `pipeline/report.py` | the report schema, the check that an existing report is this tool's, the hard-link capability probe, the no-replace publish |
| `pipeline/transaction.py` | `build_bundle` |
| `pipeline/cli.py` | the two verbs and `main` |

`build_bundle` is one transaction. It claims staging beside `--out` with `mkdir` and a marker
naming this run, writes every staged leaf relative to the retained staging descriptor,
re-hashes each selected skill's staged copy against its reviewed pin, and carries the
operator's plan across. The previous bundle is moved into a run-private directory under the
pinned parent and verified there before it is kept or deleted, the staging inode is confirmed
before the pinned-parent rename that promotes it, and the report is published by exclusive
hard link only after promotion. A refusal before promotion releases this run's staging tree
and marker and leaves the previous bundle and report in place. The one partial success is a
promoted bundle whose report did not publish: the report is then absent, and a previous
report is removed only while its bytes are the ones this run read at the start.

A read through the facade answers from the owner that defines the name, on each access,
through `sys.modules`: no owner-defined name is bound in the facade, the one-storage rule
`test_mirrored_owner_storage.py` enforces, and the names are declared to the type checker
under `TYPE_CHECKING`. A write or a delete through it lands on that owner. Inside the pipeline
an owner calls a function another owner defines through that owner's module, never through a
copy imported by name, so `monkeypatch.setattr(build, ...)` reaches every caller the way it
did when the builder was one module. Classes and constants are imported by name, so a write
of one through the facade reaches no owner that imported it; neither does a write of a name
the facade does not forward (such as `os`, which each owner binds for itself), and a write
that may create the name cannot be undone, because its undo only deletes.
`test_pipeline_composition.py` reads every test module under `test/` and every `tests`
directory under `src/` that can reach the builder, resolves each write's target and attribute
from the syntax tree, and refuses those shapes. It resolves `mock.patch`, `patch.object` and
`patch.multiple` reached through any import alias, called or used as a decorator, with
positional, keyword, f-string or concatenated targets; `monkeypatch.setattr` and `delattr`
in the object and dotted-string forms; the `setattr` and `delattr` builtins; and assignment,
augmented assignment and `del` of an attribute. The facade it recognises is an import of it,
a `load_build` copy, a fixture or helper returning one, a helper parameter its callers fill
with one, or an assignment chain to any of them. A write passing `create` as anything but
`False` or `raising` as anything but `True`, or naming an attribute the source does not fix, is
refused, and one deliberate demonstration is exempt by file and enclosing test. The
standard-library names the one-module builder bound stay bound in the facade, so each still
resolves there. Importing the facade imports every owner at the end of its body, not on a
first read: an owner binds what it imports by name when it first runs (`pipeline/scan.py` takes
`redact_credentials` from `kiro_crew.security`), and a first read inside a test's patch of that
source would leave the owner holding the patched value for the rest of the process. Run as
`python -m kiro_crew.crew_packaging.build` the facade is `__main__`, so it resolves its owners
against `__package__` rather than `__name__`; run by file path (`python .../build.py`) it has
no package to resolve them against, so it imports none and refuses with exit status 2, naming
both entries.

The suites in `test/crew_packaging/` load a throwaway copy of the whole package
(`test_producer.load_build`) so a mutation test can disable one guard in whichever owner holds
it; an anchor has to occur in exactly one builder file, and a copy leaves `sys.modules` when
the next test loads one, never from a garbage-collection callback. Source rules read every
builder file. `test_pipeline_composition.py` pins the frozen name inventory, the export table
against the owners' own definitions, that the facade's own code reads no forwarded name as a
bare global, that a loaded owner is read and written without calling
`importlib.import_module`, the layer order, the late-binding rule and the write rule above.
`test/test_packaging_build_refactor_facade.py` pins, in a fresh interpreter, that importing
the facade has loaded every owner before a test can patch `kiro_crew.security`, and that both
entries above still hold.

## The crew container runtime

`kiro_crew/crew_image/runtime/` is the source of a Linux container image, not code the
owner's gateway runs. It is core's, beside the image producers and their planner in
`crew_image/scripts/`; no app is asked for it. It is what a remote crew runs AS: a supervisor that orders and
watches the task's processes, a front process that receives a turn, and Kiro
Crew's own backend executing it. The design of record is
[rfc-remote-instance-on-fargate](../../request-for-change/rfc-remote-instance-on-fargate.md).

The tree is a docker build context and deliberately not a Python package:
`crew_image/runtime/` has no `__init__.py`, its modules import each other as top-level
`container.*` because that is what they are inside the image, and
`test_spawn_audit.py::test_container_image_assets_are_not_imported` pins that the
gateway never imports it. Three repo-level audits exempt it by shape for that
reason: the spawn audit (`_is_container_image_asset`), the MCP secret-caller scan,
and the hardcoded-agents-dir ratchet.

Its tests live in `container_tests/`, run only by the `backend-test-crew-container`
lane in `ci.yml` (see [ci-and-reviews](../../ci/ci-and-reviews.md)), and are
excluded from `setup.cfg`'s `package_data` and from `MANIFEST.in`, so a user's
wheel and DMG carry the image's build context and not its test suite.
`test_crew_runtime_payload.py` pins both directions.

The image's two review-sensitive fetches are pinned to what was reviewed: the
base image, `public.ecr.aws/amazonlinux/amazonlinux:2023` like the gateway's
`docker/Dockerfile`, by manifest-list digest in every stage (a tag can move;
the digest names the multi-arch index, from which the builder's platform
selects the per-arch manifest) and the AWS CLI and gh releases by a per-arch
sha256 recorded in the Dockerfile. A host may publish checksums beside its
artifacts, but a checksum served by the same host it protects verifies
transport, not review, so the reviewed values live in the repo. A moved tag or
a re-published artifact fails the build instead of silently changing the image.
The image carries no kiro-cli: the backend runs Kiro Crew's own KAS engine,
which it installs into the data home when it first needs it. The remaining
fetches are bounded but not content-addressed:
`container/requirements.txt` pins direct versions yet carries no `--hash`
entries (pip's hash-checking mode is all-or-nothing per invocation and the same
install includes the locally built `vendor/*.whl`, whose hash cannot be
recorded ahead of the build -- transitive resolution can therefore still
drift), and dnf packages are unpinned, resolved from the AL2023 repositories
at build time. `test_docker_base_image_contract.py` holds every recipe in
`crew_image/runtime/` to that base (`Dockerfile.crew` keeps its digest-pinned
`FROM ${BASE}`) and to no `apt-get` or `dpkg` step; the MicroVM layer unpacks
its pinned SSM agent rpm with `rpm2cpio`.

### Four processes, one task

| Process | Owns | Exposure |
|---|---|---|
| Supervisor | process order, the crew bundle install, the container's own config, the restore phase, teardown | no listener; it is the task's init process |
| Front | receiving a turn, stripping any route prefix, forwarding over loopback | the only listener, port 8080 |
| Kiro Crew backend | sessions, conversations, transcripts, MCP, subagents, skills, memory | loopback only (`127.0.0.1`, not configurable) |
| Backup sidecar | copying transcripts, archived segments and the two authority files to S3 | no listener; started only when a bucket is configured |

Nothing serves a user interface. `config_dir` equals `data_home`: the gateway's
`config_dir()` and `data_home()` resolve to the same directory, so
`session_map.json` and `open_slots.json` sit at the home root, and the supervisor
refuses to start when the two disagree, because a backend writing to one path
while the deployment points at another loses the record of which conversations
existed.

The startup order is a correctness requirement rather than a preference:

1. Gate the environment (path layout, model credential, sandbox), point the task's
   kiro home at `<data home>/kiro`, and install the crew bundle. Nothing has started.
2. Write the container's own configuration. It must land after the bundle, because
   a bundle may ship config and the container's posture has to win on the keys it
   sets, and before the backend, which reads the file at boot.
3. Claim writer ownership in the bucket, when one is configured. Before it restores
   anything, the task bumps the committed pointer's incarnation in place, same generation
   id, marked as a provisional claim, under a compare-and-swap on the pointer's ETag, so a
   predecessor that is still serving is fenced from that instant. A bucket with no pointer
   writes nothing and the task mints a base token. The claimed token is exported as
   `SMC_CLAIMED_INCARNATION` and the sidecar adopts it instead of minting its own. A task
   that aborts before it is serving (a restore, spawn or readiness failure, or a stop
   signal) releases the claim by restoring the committed owner's pointer under a
   compare-and-swap, which is a no-op once a newer claimant has written the pointer.
4. Restore the two authority files from the bucket, when one is configured. This
   must finish before the next step: the backend's periodic flush persists its
   in-memory slot table, so a flush landing before the restore completes writes an
   empty set over the record of which conversations existed. A restore that fails
   for any reason other than the objects being absent refuses the boot, because
   reading a denial as absence is that same empty flush by another route.
5. Start the front process and the backup sidecar, and wait until both have cleared
   their dumpable flag (see "The processes that keep those values are non-dumpable"
   below). Each then waits on its stdin for the supervisor's go, before it reads its
   settings.
6. Start the backend. `wait_until_ready` returns only when the port answers **and**
   the boot secret file exists; process-alive is not ready.
7. Send the front its go, so it binds its port only now, and then the sidecar,
   last, because its first cycle should see a task that is already serving.

**The task owns its agent-spec directory, and that is what lets the backend write
it.** `KIRO_HOME` is set to `<data home>/kiro`, so the crew's spec and Kiro Crew's own
`kirocrew.json` share one directory under the volume. The default is wrong here and
fails in a way nothing reports: with `KIRO_HOME` unset the specs resolve to the process
HOME's `~/.kiro/agents`, which every instance under that `$HOME` shares, and a backend
on a non-default data home (`KIROCREW_HOME=<data home>`) REFUSES to rewrite a shared
agents directory -- the specs it writes pin the writer's data home into every managed
MCP server entry, which breaks strict session identity for a default-home gateway.
The refusal is correct and stays. Its consequence in the container was that the
supervisor's crew spec landed in the shared directory carrying no ownership provenance,
the backend read it as another home's, declined, and never wrote the default spec at
all; the boot looked healthy and every turn died at `DerivedSpecStale: the default agent
spec .../kirocrew.json is missing`.

`<data home>/kiro` is that guard's own private-target case: `<data home>/kiro/agents` is
exactly `config.paths.isolated_agents_dir(data home)`, a directory this task's teardown
owns and shares with nobody, so the guard stands aside without being relaxed. The match
is EXACT rather than by ancestry -- "anywhere beneath the data home" would read the
machine-wide directory as private whenever the data home is an ancestor of it -- so the
`kiro` segment is load-bearing and no other nesting works.

Two processes have to agree on that one directory and they reach it by different routes:
the supervisor's installer mirrors kiro-cli's own `$KIRO_HOME`-or-`~/.kiro` rule from the
environment (it imports no `kiro_crew`), while the backend goes through Kiro Crew's
resolver. So the value is exported into the supervisor's environment *and* set on the
backend's from the settings, and the export then asserts that the installer's resolver
answers the same path -- a rename on either side fails at boot instead of installing the
crew where nothing serves it. A directory that cannot be created is a refusal too, since
the alternative is the backend declining for a second reason minutes later with the
failure attributed to the guard.

#### What durability covers, and what it does not

Transcripts, archived segments under `sessions/archive/` and the two authority
files. Each object is copied from ONE open descriptor with the length that
descriptor's file had when it was opened, so a copy is coherent without a lock and
without staging a second copy on disk. Nothing is skipped for being large: an
object above the restore side's read ceiling is uploaded with a warning naming it,
because the alternative is silent loss. `SMC_BACKUP_INTERVAL_SECS` sets the cadence
and refuses only a value of zero or less, which is a busy loop rather than a faster
cadence.

Artifacts are NOT covered: that set is unbounded and the agent writes into it, so it is
outside the backup set.

**Where it lands.** Keys sit under ``<SMC_BACKUP_PREFIX>/<SMC_CREW_NAME>/``, each part
optional. The pointer is ``authority_generation.json``. A generation is ``gen/<id>/``
holding ``session_map.json``, ``open_slots.json`` and ``transcript_index.json``, a
``stem -> sha256`` map of the live transcripts. A live transcript is
``data/blob/<sha256 of its bytes>``, written create-only, so two writers of different
bytes never share a key and identical bytes converge. An archived segment keeps its path
under ``data/sessions/archive/`` with the digest of its bytes appended, so the owner's
control plane can still list a conversation's segments by prefix. The cycle carries
forward the committed index's mappings for every conversation the captured pair still
names, so a replacement that has not yet fetched a conversation does not drop it from the
next generation. A merged index above 50,000 entries or half the read ceiling (32 MiB) is
not published: the pair is withheld, the cycle fails loudly and the previous generation
stays committed; a sessions directory holding more than 50,000 transcripts is withheld
the same way.

`session_index.db` is deliberately excluded: it is a search index the backend
rebuilds, and its own module documents it as safe to be absent, stale or empty.

A cycle uploads in two phases: every transcript, then the two authority files. The
authority files are the INDEX -- a replacement reads them to decide which
conversations exist, and the front fetches each named transcript lazily -- so an
index newer than the bytes it names sends the front to an absent object, which it
reads as a conversation that never had history: a live conversation served empty,
with nothing raised. The opposite skew is harmless, because every slot an older
index names already has bytes in the bucket. For the same reason the authority phase is
skipped entirely when the transcript phase REFUSED anything -- a refusal is a file that
should be in the bucket and is not yet, so a later cycle can still put it there, and the
pair must not name it meanwhile; the pair in the bucket then stays at the last cycle that
completed, which is older and coherent. An UNREACHABLE entry does not withhold the pair:
it is a name no cycle will ever upload, so an index that omits it is not an index running
ahead of its bytes, and withholding on it would freeze the pair for as long as the entry
stays unreachable. A refused ROOT is a refusal, not an unreachable entry, because nothing
under it was reached and a later cycle may well reach all of it. A third verdict sits between
the two. The pair is captured BEFORE the enumeration, so it still names a conversation deleted
during the cycle; the skew argument says an older index is harmless, but only because every
slot it names already has bytes in the bucket, and a conversation created and deleted inside
one interval was never uploaded by any cycle. So a transcript that vanishes between the
listing and its open withholds the pair when the captured index NAMES it and the bucket does
not hold it -- membership being the test, since an index that never named it cannot send a
reader to it, and an owner deleting a conversation is ordinary use. This cannot freeze the
index the way an unreachable entry would: the verdict is a race within one cycle rather than a
shape on disk, so a file that is really deleted is not listed by the next cycle at all. A
captured index that cannot be READ counts every candidate rather than none, because guessing
"names nothing" would commit an index this cycle could not read against bytes it knows are
absent.

A cycle that put the WHOLE pair in the bucket then commits ONE pointer object as the last
thing it does: a single object naming the generation whose pair was just published whole.
Each cycle publishes into a WRITER-UNIQUE, immutable generation id (``gen/<id>/``),
so the pair a cycle uploads never overwrites another generation's pair, and a publication
interrupted halfway damages only an id nothing yet points at. There is no shared ``a``/``b``
slot and no ``list``: the durability process holds only ``get`` and ``put``, so no cycle
ever surveys the bucket for an orphaned pair. The pointer is settled by COMPARE-AND-SWAP on
its ETag -- a cycle writes it ``If-Match`` the ETag it read (or ``If-None-Match: *`` for the
first pointer) -- so two writers racing to commit cannot both win, and the loser re-reads
and retries. An INCARNATION fence rides alongside the CAS: the pointer records the incarnation of the
task that wrote it, and a commit is refused when the committed counter is strictly greater
than this task's, or equal with a different token. A pointer that carries a provisional
claim refuses the predecessor's commit as retryable, so a replacement that aborts cannot
fence a healthy predecessor; once a replacement makes a real commit, the predecessor's
commit is refused as superseded and its sidecar exits non-zero, which the supervisor
treats as the end of the task. The sidecar exits non-zero for a configuration it cannot
work with (2, no bucket), a bucket that cannot be written (3), a committed pointer it
cannot read at startup (4) and a superseding replacement (5); a failed ordinary cycle is
logged and retried at the next interval.

The restore reads only the committed generation, by the id the pointer names, and decides
FOUR cases. (1) No pointer: the bucket is empty and both authority files are absent, which
is a first boot. Nothing else in the bucket is consulted -- there is no pre-protocol
``data/`` layout to read and no survey of generation ids, because the durability process
holds only ``get`` and ``put`` and never a ``list``. A file already on local disk is still
read, validated and loaded by the backend. (2) A pointer whose generation holds every name
it was committed with: the ordinary restore, fetched by that id. (3) A pointer whose
generation is MISSING one committed name: refused, because the pair lost a member, and the
next complete cycle mints a fresh generation and commits it, repairing the bucket. (4) A
pointer present but UNUSABLE (unreadable, unparseable, or carrying a malformed
incarnation): refused, since unusable is not absent. A read that fails for any other
reason, including a denial, is failure too: reading a denial as absence is the same route
to booting with an empty slot table.

The ARCHIVE root is the one root whose refusal must not withhold the pair. A link or a
non-directory there is a SHAPE, so every later cycle meets the identical error and a withholding
started there never ends: the index would freeze at the moment the name appeared while live
transcripts keep uploading past it. It buys nothing even once, because the front deliberately
never fetches archived segments -- finding them would require listing -- so the published pair
cannot send a reader into the subtree that went unenumerated. Such a refusal is recorded as
unreachable instead: the cycle still fails loudly and names the entry, and the pointer is free to
advance. The live root keeps withholding, because the pair does name the transcripts a reader
fetches. Every error the archive walk itself meets is collected on that same permanence rule
rather than skipped, since a directory the task's uid cannot open otherwise contributed no
segments, no refusal and no log, and the archive lives on an ephemeral disk.

One more place the two sides speak different languages. The index names a conversation by its
SLOT KEY while its transcript file carries a ``dashboard_`` prefix plus a character substitution,
so anything comparing a filename with an index entry maps the slot keys FORWARD through the
function that names the file, rather than stripping the prefix off the filename a second time.

Teardown drains the front first, then the backend so it flushes what it holds, then
the sidecar, whose final cycle BEGINS after it is signalled and must complete before
the process returns. That ordering is what makes an orderly replacement lossless:
a cycle already in flight when the signal arrives started before the backend's
flush, so it cannot contain what that flush wrote. That final cycle's verdict reaches
the task's exit code, because it is the only copy of the turns in the flush.

An overlapping deployment -- one that starts the replacement task before the old
task has finished draining -- is outside the lossless guarantee. The replacement claims
writer ownership before it restores, which fences the old task: its commits are refused as
retryable while the pointer carries the replacement's provisional claim, and as superseded
once the replacement makes its first real commit, at which point its sidecar exits
non-zero. Generations and transcript blobs are writer-unique, so neither task overwrites
the other's objects, but the turns the old task takes after the replacement's restore are
in no committed generation. The loss is bounded by that window rather than total, and the
deployment driver is expected to serialize stop before start; where it cannot, this is the
residual.

The cycle is `container/sidecar/backup.py`, the module the sidecar's entrypoint and the
container suite import. It keeps the enumeration, the data phase and `run_cycle` -- the code
that reads the names the suite patches on that module -- and three sibling owners hold the
rest: `backup_record.py` (the plan and result records and their sample caps),
`backup_durable.py` (snapshots, fingerprints, the lifetime state map, the reads through a
snapshot's descriptor and the drain-window gate) and `backup_commit.py` (the authority phase,
the transcript index and the incarnation fence). New work goes to the owner of its
responsibility. The module forwards nothing: a patch of `backup.<name>` reaches only code that
reads the name from `backup.py`, so a function that reads a patched name stays there or reads
it as `backup.<name>` at call time, and `test/test_backup_sidecar_facade.py` pins that.

### The front layer

Two customer routes and nothing else. Everything is classified once, on the path
AFTER any configured route prefix is stripped, because classifying the prefixed
path would let a control route read as a customer route:

| Route | Auth | What it does |
|---|---|---|
| `POST /v1/chat/completions` | none of its own | one turn, forwarded to the backend |
| `GET /health` | none of its own | liveness; `{"status": "ok"}` and no internals |
| everything else | `SMC_CONTROL_SECRET` in `X-SMC-Control-Secret` | 404: no control operation is served yet |

Both outcomes of the control-authorization decision are recorded before the response is
sent -- the grant as well as the deny, because a trail holding only grants records exactly
the events nobody needed to investigate, and the deny is what answers who tried. **A
decision that cannot be recorded is not acted on**: the request gets a 503
`control_audit_unavailable` rather than the 403 or the 404 it would otherwise get, because
serving the grant would be the unaudited grant the record exists to prevent, and serving
the deny would leave a denial nobody can later account for. 503 rather than 403 says the
failure is the container's, not the caller's.

The record mirrors `kiro_crew.sel` -- the `SecurityEvent` field names, its `event_type`
vocabulary (`tool_approval` / `tool_denial`), and the audit-or-deny discipline
`log_tool_invocation(critical=True)` exists for -- and is mirrored rather than called
because of the SINK, not importability. The wheel is installed in this image, so
`kiro_crew.sel` would import; what does not survive the move is where SEL keeps its log.
`sel._default_dir()` resolves under `config_dir()` with the HMAC key in `trust/` beside
it, which here means the persistent volume, and the supervisor and the model worker run as
the same user -- so the audited party could delete both and write a self-consistent
replacement, and there is no trust root in the container to anchor a chain. Nothing
harvests that file either: the container's only writer to the owner's bucket is the
transcript store. So the record goes to the process log stream, which leaves the task as
it is written. It carries no `prev_hash` or `entry_hash`, because claiming SEL's integrity
fields for an unchained line would assert a property the record does not have. Durability
of that stream is the task definition's log driver, which belongs to the deploy track
rather than to this image.

No header value is ever recorded -- not the control secret, not any other header -- so
what the record says is only whether the header was presented.

**The sink is the container's own, and `emit` refuses when a record would not be
delivered.** This is a different shape of defect from the rest of this document: the guard
above is present, its logic is right, and it does refuse when it should -- but under
uvicorn's own logging configuration a module logger in this process resolves to an
effective level of WARNING with no reachable handler, and `logging.lastResort` sits at
WARNING too, so an INFO audit call writes zero bytes. A dropped record is not an error, so
nothing raised, the audit-or-deny path never fired, and every control decision was acted
on with no record -- in production only, since a test session has a root handler. A guard
that is live only where it is not needed cannot be told from no guard.

Two halves, both load-bearing. `configure_sink()` attaches an INFO-capable handler that
this module owns, called from `build_app` rather than from the process entrypoint so that
an app which can serve a request has one -- a lazy "configure on first emit" would let
whichever request arrives first decide whether the audit works. And `emit` checks that a
record would actually reach a handler before writing it, which is what stops a later
logging change from switching the audit off silently. The check is not
`logger.hasHandlers()`: that ignores the logger's effective level and every handler's own
level, so it answers yes for a logger whose only reachable handler is at WARNING, which is
exactly the arrangement that drops an INFO record.

`/health` is registered twice, prefixed and bare, so liveness can be probed
without knowing the crew's prefix. The route prefix is optional and empty by
default; nothing in this repository sets `SMC_ROUTE_PREFIX`, and a wrong value
fails closed because a path that does not strip to one of the two customer routes
is control and is refused.

The control gate sits IN FRONT of the 404 rather than behind it. Adding a control
route is then adding a handler rather than also remembering to authorise it, and
an unauthorised caller cannot learn which control paths exist by reading which
ones 404. `_control_authorized` fails closed when no control secret is configured
and compares in constant time, on bytes rather than `str`, because
`hmac.compare_digest` raises `TypeError` on a non-ASCII `str` and a caller could
otherwise turn a 403 into an unhandled 500.

**How an endpoint gets added.** Decide first whether it is a customer route or a
control route, because that decision is the security boundary and not a detail of
registration. A customer route is added to the allowlist that `gateway` checks and
inherits no authentication of its own, so it must be safe for anyone who can reach
the port; a control route needs only a handler, since the gate already refuses
without the secret. Either way the path is matched on the STRIPPED path, and the
turn path stays the only route that accepts a caller-supplied conversation id.

**Authorisation, and what this process cannot do.** Reaching port 8080 is an
authorised call in the owner's own account, decided before the request arrives; the
task is not published to the internet and has no external DNS name. That decision's
result is not passed through to the front process, so it has no caller identity to
bind a forwarded conversation id to, and a binding written against an absent
identity would fail open. What it does instead is refuse to serve customer turns at
all unless the deployment has declared `SMC_SINGLE_PRINCIPAL`, which is the RFC's
one-owner invariant made explicit and enforced at startup rather than assumed. The
refusal is at startup for the reason `require_model_identity` refuses at startup: a
container that answers its port while mixing two callers' conversations looks
healthy and is not.

### The loopback hop

The front forwards to the gateway's own `POST /v1/chat/completions` with
`{model, messages, id, stream}`, returning one JSON completion or an SSE stream.
`model` is derived from the DEPLOYED crew and never copied from the payload, and
`id` is the slot id, which is what continues a conversation.

The value it carries is the crew's AGENT ID -- `crew-<crew_name>`, the name inside the
crew namespace the supervisor installs the crew's spec under -- rather than the bare
crew name. The bare name resolves to whatever else in the agents directory declares it,
and for a crew sharing a name with one of Kiro Crew's own derived specs that is the
derived spec. The namespace does not leave this process in either direction: a customer
addresses the crew by its own name, and the front puts that name back into the `model`
of the completion it returns and of every projected chunk, so a client that reads the
field and sends it again addresses the same crew.

Facts the front must respect, each established by reading the gateway's source and
each wrong once in a way that produced no error:

- **Authenticate with `X-Internal-Secret`, read from disk on EVERY attempt.** The
  boot secret is `os.urandom(16)` per boot and is never persisted, so a cached copy
  works until the backend restarts and then 403s on every request in a way that
  looks like a client fault. On a 403 the front re-reads the secret once and retries
  once, then relays the failure.
- **Do not forward the client's `Origin` or any `X-Forwarded-*` header.** Loopback
  with no Origin is trusted by the gateway's CSRF check and a forwarded foreign
  Origin trips it. Outbound headers are built from scratch rather than copied and
  stripped, so a header the caller sends cannot reach the backend by accident.
- **A busy slot answers 409.** Requests for one slot id are serialised in the front
  process rather than surfacing 409 to the caller.
- **The stream is OpenAI-format, not ACP.** Completion chunks, keepalives, a
  terminal sentinel and an error object, with no event names at all. The ACP
  `sessionUpdate` vocabulary lives on the owner control stream, which this process
  does not serve, so the projection is keyed on frame shape and is fail-closed: a
  kind added later is dropped rather than relayed.
- **Readiness proves less than it looks like.** A backend with no model credential
  answers its port and then returns `503 kiro_prerequisite_required` on every turn,
  so a usable stored identity is not a working one and only a real turn establishes
  that it is.

A restored transcript is bounded by SIZE as well as by shape. The bytes come from the
bucket and are held in memory for the length of a turn, so without a ceiling one stored
object decides how much memory the task uses. `ContentLength` is checked first and then
not trusted -- a header is a claim by the source -- and the read is streamed in chunks
against the same 64 MiB ceiling, one chunk past it so an object of exactly that size can
be told from a larger one. The refusal is a `TranscriptUnavailable`, so an oversized
object fails that turn rather than letting the backend serve one with the conversation
missing.

The front finds a conversation's transcript through the committed generation: it reads the
pointer, then that generation's transcript index, then the one blob the index names for
the slot's stem, three single-key reads and never a listing. A bucket with no pointer is
empty and a stem the committed index does not name is a new conversation, so both serve
fresh; no per-stem key is tried. A pointer or index that does not parse, an index the
pointer references that is absent, or a blob the index references that is absent fails the
turn with `TranscriptUnavailable`, because serving the conversation empty would let the
next cycle replace its history. A local transcript is never overwritten by a fetched one.

### Launching the backend

Verified names only, because the plausible ones are read by nothing:
`KIROCREW_BIND=127.0.0.1` (the published image sets `0.0.0.0`, and a deployment
that does not override it puts the backend on the network while every local test
still passes); `KIROCREW_HOME` equal to `SMC_DATA_HOME`, which is what makes the
boot secret path resolve; `KIROCREW_TELEMETRY_DISABLED=1` to silence the beacon;
`--no-crons`, because arming the scheduler fires any overdue job immediately; and
`--approval yolo`, which the gateway refuses unless `KIROCREW_HOME` is explicitly
non-default. Nothing in the container is there to click Approve, so an interactive
prompt would be an indefinite stall rather than a question, and the cost is stated
plainly: every tool the crew carries is auto-approved for whatever a caller's
message causes it to do. The boot update check cannot be disabled by config; it is
recorded as an outbound request the deployment makes rather than suppressed.

**The container serves no messaging channel, and disables them positively.** Before
the backend starts, the supervisor writes `<config dir>/config.json` with every
channel section's `enabled` false, merged over anything already there so a shipped
file cannot outvote it, and the launch environment carries no channel credential.
Both halves are required and neither covers the other's case: `imessage` and
`whatsapp` carry no credential in the gateway's channel registry, so they start on
their config flag alone, and `slack` has no `enabled` key at all, so it starts on
its tokens alone. Both name lists are ratcheted against that registry in both
directions by `test_crew_container_config_isolation.py` -- a channel the gateway
can start that the container does not disable fails, and so does a name the gateway
does not have, because that reads as coverage while doing nothing.

**The backend environment drops what the worker must not hold.** The task role
(`AWS_CONTAINER_CREDENTIALS_RELATIVE_URI` and its peers) and the front's
`SMC_CONTROL_SECRET` are removed: the backend spawns the model subprocess with this
environment, that subprocess auto-approves every tool, and a turn could otherwise
read the task role from its own environment and act as it. The model credential is
removed on the same grounds, in both of its shapes: the identity reaches the engine
from the crew's vault through the host auth callback, so the worker needs none in its
environment.

**The processes that keep those values are non-dumpable.** The supervisor holds the
delivered identity, the control secret and the task role; the front keeps the control
secret (its header check) and the task role (its transcript reads); the sidecar keeps
the task role (its bucket writes) and is started without the control secret, which it
does not read. With no PID namespace, a same-uid worker could read any of them from
`/proc/<pid>/environ`, and an exec sets the dumpable flag again, so each of the three
clears its own (`container/common/dumpable.py`): the supervisor before it spawns
anything, the front and the sidecar at the start of their `main`, before they read
their settings. The worker then gets `EACCES`. A `prctl` that runs and refuses stops
that process from starting. A child is readable from its exec until its own `prctl`, so
the supervisor starts the front and the sidecar before the backend, and starts the backend
only once each child has read the first byte the supervisor writes to its stdin, which it
reads right after its `prctl`.

**The crew's spec is installed inside a namespace the derivation cannot own.** It lands
at `<kiro agents>/crew-<crew_name>.json` and DECLARES `crew-<crew_name>`; `mcp.json` and
`skills/` go to the data home unchanged. Kiro Crew derives specs of its own into the same
agents directory -- `kirocrew.json`, `kirocrew-lite.json`, and the `kirocrew-worker.json`
mirror it rebuilds from the default -- and rewrites them without reading who wrote what,
so a crew occupying one of those names is installed, digest-checked and then replaced
before the first turn. A crew called `kirocrew-worker` is not hypothetical: it is a
crew the deployment ships.

The namespace covers the declared name as well as the filename because only one of them
dispatches: kiro-cli and the gateway's snapshot of dispatchable agents both enumerate
agents by the spec's declared `name`, so a file renamed without its name is reachable
under no id at all -- the bare name is then declared twice and refused as ambiguous,
while the namespaced one is declared by nothing and falls back to the default agent. The
declared name is therefore the one field the install rewrites; every other key is the
bundle's own, and the digest still covers the bundle's bytes in the image layer. A crew
name whose namespaced id cannot fit the gateway's 64-character agent-name grammar is
refused at boot rather than answering 400 per turn. `crew-` is free of every name Kiro
Crew manages, and because the container imports no `kiro_crew` that claim is pinned by a
test that imports both rather than by a comment.

The derivation holds the other end: it refuses to overwrite a `kirocrew-worker.json` that
does not carry the marks every derived mirror carries -- its declared name and a
reference to the `kirocrew-work` server -- on the boot path and on the spawn path alike.
Provenance, not existence, which is what covers a spec placed by hand or by an older
exporter, neither of which the namespace reaches.

**A reinstall replaces the bundle's own files and prunes nothing else.**
`install_bundle` runs at every boot and the data home may be a persistent volume, so
the skills install has two jobs that pull against each other: a skill a later bundle
DROPPED must not stay active, and a skill the running crew created must not be
deleted. Replacing the whole tree satisfies the first and violates the second, so the
two sets are separated. The bundle-managed set is derived from the tree in the image
layer, which needs no trust and cannot be forged by the crew; the marker records that
set so the NEXT install can prune exactly what this one installed. Pruning is per
FILE, not per directory, because a directory can hold both the bundle's file and the
crew's. When the marker is absent, hand-edited or from an older build, the previous
set is unknown and NOTHING is pruned: a stale skill an operator can delete is a
smaller harm than the crew's work disappearing silently, and the log says which of the
two happened. A symlink at a bundle-managed path is unlinked before that file is
written -- a pointer is not work, and its target is never opened -- while a link at the
skills ROOT is still refused outright, since that one redirects the whole install.

**The install marker is authenticated, because it lives where the crew can write.**
The record the prune reads sits in the data home, so its contents are an INPUT and not
state this code owns; constraining what the list may contain does not change that. It
carries an HMAC tag keyed on `SMC_CONTROL_SECRET` -- the one value the supervisor holds
that the worker provably does not, since `build_backend_env` removes it from the
environment the backend is launched with and the worker inherits that environment, and
the supervisor and the front, which keep it, are non-dumpable.
Relocating the marker instead is not available: the image runs the supervisor and the
worker as the same user, so no directory on the persistent volume is writable by one and
not the other, and a location in the read-only image layer cannot record what a previous
task installed, which is the marker's whole purpose. Every untrusted case -- no tag, a
tag that does not verify, no control secret to verify with -- prunes nothing and is
logged as itself, because "the tag is wrong" and "there is no marker" are different
things to be told.

**Every directory the container creates on that volume refuses rather than crashes.**
`mkdir(exist_ok=True)` raises `FileExistsError` when a regular file holds the path, and a
previous task can leave one where a skill directory belongs. Uncaught, that crashes the
supervisor, ECS restarts the task, and the next boot hits the same file on the same
volume -- a boot loop that spends the owner's money and never says what is wrong. A boot
loop is worse than a refusal for the reason a crash is worse than a refusal, so each
directory goes through one helper that names the path it could not create.

**The prune's bound is in the code, not in the record.** The marker lives in the data
home, which the crew can write, so what it says is an INPUT: an absolute entry, a
non-normalised one, one carrying `..`, or a clean-looking one whose parent is a symlink
would each turn "delete the bundle's own file" into "delete a file of the entry's
choosing". Pruning from a recorded list is narrower than replacing the tree and would
be strictly worse if the list decided where the deleting happens.

So the bound is enforced twice. Any entry that is not a plain relative path is refused
by name, and one bad entry discards the WHOLE record rather than only itself: a
malformed entry means the record is corrupt or hostile, which says nothing good about
the entries beside it, so the install falls back to pruning nothing and logs an error.
It does not fail the boot, because refusing to start over a corrupt bookkeeping file
would be a worse outcome than the residue. Then each deletion walks descriptors from
the skills directory with `O_NOFOLLOW | O_DIRECTORY` and unlinks relative to the last
one, so a component swapped for a symlink is refused by the kernel as it is traversed
and the directory verified is the directory deleted from -- there is no window in which
the path is re-resolved by name. A resolved-containment check runs first as well, not
because the walk needs it but because it turns "this entry leaves the tree" into its
own named refusal instead of a bare `ELOOP`. The leaf's own type is read by `lstat` on
that descriptor, so a link at the recorded path is left alone rather than followed.

**A transcript entry that is not a file is refused, not opened.** Boot restores no
transcripts, so what is on disk was put there by an earlier turn or by the restore,
and the restore's bytes and keys come from the backup bucket -- names and files from
outside the container. Before the backend is handed a path it will open and append to,
the entry's shape is checked: a directory, a FIFO, a socket, a symlink or a
hard-linked file is refused by name with `TranscriptUnavailable`, which fails that one
turn. A crash mid-turn on whatever `open()` raises would be worse, because a refusal
is auditable and a crash is not.

Shape is decided on the DESCRIPTOR, never on the name. `Path.exists()` follows a
symlink, answers true for a directory, and is a separate resolution from the open that
follows it, so a check by name plus an open by name is the check-to-use gap every
finding in this area lives in. The probe opens with the link refused and `O_NONBLOCK`
(a FIFO open would otherwise wait for a writer and hang the turn rather than answer),
then `fstat`s that descriptor, so the entry validated is the entry that was opened.
`st_nlink > 1` is refused as well as a non-regular type, because a hard link is a
regular file and the backend appends to this path. This mirrors
`hooks.safe_read_file_bytes_nolink`, which the container cannot import, the way
`supervisor/bundle.py` mirrors the agents-dir resolver. The write side refuses a
symlinked sessions directory for the same reason `mkdir(exist_ok=True)` cannot be
trusted, and still installs by `os.link` so an existing target is never clobbered.

A publish COLLISION goes through the same check. `os.link` failing means the entry the
turn will use is not the one just written and has had none of these checks applied to
it, so the winner is validated by the same helper before it is accepted. Keeping it is
still right when it is a transcript -- whoever wrote it has the newer history -- and a
shape that fails the check fails that turn rather than being handed to the backend.

**The container writes the sandbox settings rather than inheriting them.** The
gateway reads `agent.sandbox` and two unsandboxed-fallback flags from the same
`config.json`, so a file supplied to the task could turn the sandbox off while the
supervisor's refusal reported nothing wrong. All three are forced -- `sandbox` to
`auto`, both flags to false -- and forcing rather than defaulting matters because
`sandbox_allow_unsandboxed_exec` resolves an undeclared value through a platform
default, so silence is not a constant. The rule is by PREFIX rather than by that list
of three: `test_crew_container_config_isolation.py` requires every `AgentConfig`
field whose name begins with `sandbox` to appear in `FORCED_AGENT_SETTINGS`, with the
value checked as well as the key, so a sandbox knob added to the gateway reds CI
until the container decides what to write for it.

**The config is published atomically.** The file's failure is in the future: nothing
reads it during the write, and a truncated write is read at the NEXT start, on a
container that boots on a config it cannot parse and with the run that produced it
already gone. So the write is a sibling temp in the destination's own directory
opened `O_EXCL | O_NOFOLLOW`, fsynced, then one `os.replace`, with the directory
fsynced after so the rename itself survives a power loss. A symlink at the
destination is refused rather than replaced: `rename` would unlink the link rather
than follow it, so nothing would be written through it, but a link there means
something else chose the path and consuming it silently hides that.

**A link planted where the boot secret goes stops the task.** The gateway writes
`run/gateway-<port>.secret` itself, with an ordinary link-following open, and
truncates it on every start; the model worker can write inside the data home and
what it writes is driven by prompt content. Nothing in the container can make the
gateway's writer link-safe, so the supervisor refuses to start when the run
directory or the secret path is a symlink, or when the secret path is not a regular
file. The checks are `lstat`-based, because `exists()` follows the link they are
looking for. The container's own writes into the data home already refuse a link at
the destination (`bundle._write_nofollow`); this is the same guard for a file
another process writes.

### Sandboxed by default, and why removing the credential does not change that

kiro-cli runs the model subprocess inside an unprivileged user namespace, and
without one `wrap_argv` fails closed. This container is sandboxed by default: the
supervisor refuses to start on a host that cannot provide one, loudly, rather than
answering its port and failing every turn. The one exception is a deployment that
declares the internal-only trust boundary (`SMC_INTERNAL_ONLY`, derived from
`cloud.json` `fargate.internal_only`; see [Security model](#security-model)): there a
DENIED verdict starts the model subprocess unsandboxed, and
`INTERNAL_ONLY_AGENT_SETTINGS` sets `sandbox_allow_unsandboxed_exec` to `true`.

The credential is nevertheless kept out of the worker's environment, because that is
worth doing on every host. `build_backend_env` withholds both shapes. The delivered
identity arrives in the SUPERVISOR's environment as `KIRO_IDENTITY`, is written into
the crew's encrypted vault by `seed_model_identity`, and is then popped along with
`KIRO_API_KEY`, which nothing delivers. `acp_backend` is forced to `kas` for the same
reason: the harness strips the key from the relay's environment and the relay asks the
host for a token over `_kiro/auth/getAccessToken`, answered by
`acp/kas_host_auth.answer_get_access_token` inside the backend process.

Seeding the vault is all the sign-in a task needs. The image carries no kiro-cli,
so the backend spawns Kiro Crew's own KAS engine directly: there is no login check in
front of the engine's credential request, and no second credential store to seed. The
vault `seed_model_identity` fills is the engine's only credential, exactly as on a
desktop ([kas-auth.md](kas-auth.md)). Whether the engine is installed is not checked
here: the gateway installs the pinned engine into the data home at the first spawn, and
its own readiness gate (`kiro_prerequisite_service`) names an engine it cannot install.
The supervisor once wrote a sentinel row into kiro-cli's own store so `kiro-cli acp`
would pass its login check; with no kiro-cli in the image that seed is gone
(`test_supervisor_main.py`, `test_the_supervisor_ships_no_kiro_cli_login_seed`).

**That is defence in depth, not a licence to drop the sandbox.** What decides whether
an auto-approved worker is safe is whether it can REACH a credential, not whether one
is resident in its own environment, and the vault is a route the container cannot
close. The backend answers the token request from the vault, so the backend's uid must
be able to decrypt it, and the worker is a child of the backend under that same uid. A
uid-1000 process reads and decrypts that vault directly. So a clean environment cannot
be traded for the sandbox: `sandbox_allow_unsandboxed_exec` stays false unless the
deployment declares the internal-only boundary, and that declaration accepts exactly
this exposure — an unsandboxed worker that untrusted content can inject can reach the
vault and read the model credential. It is the operator's statement that these are their
own crews and that they bear that risk.

`verify_sandbox` therefore does two separate things, and the split matters. It ASSERTS
that the environment handed to the backend carries no credential, refusing on any
verdict, because that withholding is an invariant this code maintains rather than a
property of the host — and a value there means it was removed or defeated. It then
DECIDES on the host's sandbox verdict alone. Taking the posture decision from the
environment it was handed would be the builder confirming itself: the code that fills
that dictionary is the code that empties it, so the check could never fail.

The probe returns an available verdict, a denied verdict, or an `undetermined: <why>`
verdict. Available proceeds; denied proceeds only under the internal-only boundary,
because it is a definite answer that boundary can accept. Undetermined refuses on every
deployment and names what could not be
determined, and so does any verdict the guard does not recognise. Reading "could not
determine" as "probably fine" fails open as new hosts appear, which is the same defect
as reading the environment through a denylist.

Consequence for Fargate: unprivileged user namespaces are not available there
([aws/containers-roadmap#2102](https://github.com/aws/containers-roadmap/issues/2102)),
Fargate offers no `privileged` flag and no custom seccomp profile, and
`linuxParameters` admits only `CAP_SYS_PTRACE` — so no task-definition field can
supply one. The crew container runs on Fargate only under the internal-only boundary,
unsandboxed. Closing the remaining route is not something this module can do: it needs a user namespace, a worker under a
different uid from the BACKEND (the gateway's own spawn path, not this container's), or
a credential not worth stealing — short-lived and narrowly scoped, issued to the task
rather than to a process. Tracked in
[#9355](https://github.com/kirodotdev/KiroCrew/issues/9355).

### Shutdown

A kiro-cli worker spawns with `start_new_session`, so it `setsid`s into its own
process group and ESCAPES a `killpg` on the backend. Only the backend's own SIGTERM
handling reaps it, which makes the drain window load-bearing rather than a
courtesy: too short a drain SIGKILLs the backend before it finishes reaping and
orphans a worker that goes on to finish its turn. Teardown order is front, then
backend, then the backup sidecar -- stop new turns arriving, let the backend drain and
flush, then let the writer's final cycle upload what that flush produced -- and anything
still alive afterwards is an escaped worker, which the teardown sweeps by
process group over bounded rounds, because a killed process's children reparent to
PID 1 and surface in the next round.

The drain windows are 5 s for the front, 25 s for the backend and 75 s for the sidecar,
declared in the image's `container/common/config.py`. The platform must wait for all of
them plus a 10 s reap margin before it SIGKILLs the supervisor, so the task definition
sets `stopTimeout` to their sum, 115 s, which stays under Fargate's 120 s cap; Fargate's
30 s default would kill the writer before its final cycle starts. The gateway's
`CREW_STOP_TIMEOUT_SECS` is a deliberate copy of that total, because the image tree
cannot be imported there, and a test pins the two equal.

A child in the supervisor's OWN process group is withheld from that discovery. The sweep's
remedy is a group signal, and on its own group that SIGKILLs the supervisor -- so the
remaining rounds never run and every real orphan is left alive. One such child is enough,
and it is a reachable shape: a library the supervisor itself uses can hold a pool of helper
children (the sensitive-path resolver keeps several), and those are its children in its own
group. Nothing the sweep exists to reach is lost, because every one of those is in a group of
its own -- an escaped worker by `setsid`, the front and backend by being spawned into theirs
-- and a same-group child dies with the supervisor when it exits, which is the next thing to
happen. The group is read from the same `/proc` line the parent is, so a candidate has one
source of truth and no second syscall on a pid that may already be gone.

The exit code distinguishes the reasons, because it is the only thing the
platform reads: a stop signal and a spent task lifetime are the success cases, and
any other reason, including one this code cannot account for, exits non-zero.
Reporting all of them as 0 told ECS that a crash loop was a clean shutdown.

The lifetime is a cost bound the launcher derives into `SMC_TASK_TTL_SECONDS`, and
the supervisor's wait carries the deadline: an unattended task then stops billing
with no scheduler and no further launch, which is the case the launcher's own sweep
cannot reach. Zero, and an absent variable, mean unbounded. A stop on that deadline
is ORDERLY -- the task ran for as long as it was allowed -- so it exits 0 and says
why in the log, rather than sitting on the console beside a crash.

An orderly reason is success only when the sidecar's final cycle also committed. That
cycle runs after the backend's flush and holds the only copy of the turns in it, so a
non-zero status from it -- a refused upload, or a kill when the drain window elapses
mid-upload -- exits non-zero, and so does a status that could not be read. This applies
to a spent lifetime as much as to a signal: both stop a task that was serving turns a
moment earlier. A task with no bucket has no sidecar and nothing to weigh.

## Hosts an app launches

An enabled app that holds the owner-approved hosts grant (`permissions.hosts`) lists,
launches and removes hosts through this launcher from its agent tools, through
`ctx.hosts` (`apps/hosts_sdk.py`; [app-kit-platform](app-kit-platform.md) section 40).
Decision: [2026-12-20](../../decisions/2026-12-20-an-app-with-a-hosts-grant-launches-and-removes-its-own-hosts.md).

* **Same work as the owner's routes.** `dashboard/cloud_launch_start.py` holds the locked
  launch sequence (`start_launch`), the cancel (`cancel_launch`) and the destroy
  (`destroy_crew`) that `POST /api/cloud/launch`, `POST /api/cloud/launch/{id}/cancel` and
  `DELETE /api/cloud/{tag}` run; the seam calls the same bodies on the gateway's
  `DashboardState`, so there is one launch lock, one "one launch at a time" check and one
  job store. On a lane with its own teardown, `destroy_crew` finds the crew's job by tag and
  lane and tears it down in the job's own profile and region with what its lane kept
  (`_teardown_job`): an empty `profile` or `region` in the request takes the job's, and one
  that differs is refused `invalid_cloud_parameter` with nothing deleted. It runs in the gateway process, which carries no agent marker, as the owner's
  dashboard launch does. The agent's own shell is refused exactly as before.
* **Owner on the job.** `LaunchJob.launched_by` names the app (`""` for the owner and for
  a job file from before the field), with `label`, `expires_at`, `removed_at` and the
  removal retry state `removal_requested_at`, `removal_failures` and `removal_retry_at`.
  An app reads and removes only a job that names it, and the tag, profile and region come
  from the job. `LaunchJob.app_install` names the install that launched the host
  (`hosts_attach.current_install`, written with the job): a later install under the same
  name does not see it, count it or remove it, and it is removed at its lifetime. A record
  with no install (written before the field, or when it could not be read) is matched by
  name alone.
* **Deleted by the stack id.** `LaunchJob.stack_id` is the id of the stack the launch
  created. `ec2.deploy(create_only=True)` takes it from the answer of its `create-stack`
  call (`_create_new_stack`), never from a lookup by name, and `run_launch` writes it to
  disk (`on_stack_id`) before the wait, so a restart minutes into the setup still finds
  it. The wait and the failed events go by the id. A cancel ends the wait, never the
  short create call, whose answer carries the id. Before a retry in another zone creates
  a new stack the id is cleared (the refused stack is deleted by it), then the new one's
  is written; a create whose answer was lost keeps no id and is not retried. A restart's
  `resume_provision` reads by the kept id, and records nothing a lookup by name finds;
  an app's launch a restart stopped before its id was kept is not resumed by name but
  fails (`NO_STACK_ID_RESUME`), deletes nothing and stays counted for the owner. The
  lifetime removal, the app's `remove`, its checks, a launch's rollback
  (`RealLaunchEngine.teardown`) and the retry pass the id to `find_stack`,
  `delete-stack`, `describe` and the wait (`ec2.validate_stack_id` refuses an id of
  another stack or Region). A stack deleted outside Kiro Crew and rebuilt under the same
  name has a new id, so none of them reaches it; the old id reads `DELETE_COMPLETE`,
  which is absent. The source archive's key is the tag, so a removal by id deletes it as
  soon as `delete-stack` is accepted, while the host's own stack still holds the name,
  and never after the wait. A stack already gone or already going keeps it, since it may
  be the new stack's. An id of another account (the profile now points elsewhere) is an
  AWS error, never absent, so that host stays live. An app's built-in host with no id is
  never deleted by itself (`LaunchJob.may_delete_unattended`, read by
  `hosts_sdk.deletes_by_id` and the rollback), nor read by name: its removal fails with
  `stack_id_missing`, and it stays live and counting until the owner removes it and
  forgets the record. The cleared id before a retry must reach the disk, or the retry
  ends. The owner's Delete goes by the id too: the one kept by the only launch job for the
  tag in the asked profile and Region (`cloud_launch_start.destroy_crew`), which also
  gives the instance id to unregister. A crew with no such id (launched by the CLI, or
  before ids were kept) is deleted by name, and so is the rollback of an owner's launch
  that kept none. A delete that finds the stack already gone removes the crew's registry
  row before it answers.
* **Removed means confirmed.** A host is recorded removed (`removed_at`) only once its lane
  confirms it gone: an engine `teardown` that answers `True`, or, for the built-in lane, a
  delete that finds the stack already absent. The EC2 delete is accepted at once and
  then checked on a schedule of its own (`LaunchJob.removal_checks`, the next check in
  `removal_retry_at`): about 30, 60 and 120 seconds after the request, then every 300
  seconds. A check reads the stack (`ec2.find_stack`) and, while it is still there, sends
  no second delete and starts no second teardown watcher; once it is gone the destroy runs
  once more and finds it absent, which runs its cleanup. The owner's Delete of an app's
  built-in host counts as that accepted delete (`hosts_sdk.note_owner_removal` reads its
  answer), so the sweep checks it and sends no second one. A host whose launch worker still
  runs (a cancel's rollback waiting on its delete) is left to that rollback, with the ask
  kept so a later pass removes it if the rollback does not confirm. The sweep wakes for a due check (`cloud_app_hosts_sweep.next_wait`, at least 10
  seconds apart, and at once when a lane accepts a removal: `_mark_pending` sets
  `state.app_hosts_sweep_wake`), and `ctx.hosts` `status`, `list`, `overview` and `remove` run a due check
  of the app's own host before they answer, so a caller that is watching sees the host go
  as soon as the lane confirms it. A `remove` while a check is pending and not yet due
  answers the host as it is (`removing` true) and asks the lane nothing, so calling it
  again neither starts another delete nor brings the give-up closer; a `remove` whose due
  check just failed raises that failure and makes no second attempt before the backoff.
  The sweep deletes an app's record `FAILED_HOST_RETENTION_SECS` after its host was
  confirmed gone (`removed_at`). A check that finds the host still there writes no audit
  row; the confirmation, or a failure, writes one `hosts.confirm` row. Each change to a
  host's removal state pushes a `refresh` frame of kind `cloud_launches` (no job data;
  `cloud_launch_start.announce_launch_change`), so an open Remote Crew panel, which polls
  no finished launch, re-reads them; while the removal is under way and not failing, the
  host's row reads "Deleting…". One still
  unconfirmed on a check at least 10 minutes after the lane accepted the delete counts as
  failed. The 10 minutes are counted on the clock from that acceptance
  (`LaunchJob.removal_accepted_at`), so time the gateway was down counts too, with the sum
  of the waits between the checks as the floor (`hosts_sdk.accepted_for_at_least`, all
  an older record has): a delete refused for hours first still gets the whole wait. A host being removed
  still counts against `max_live_per_app` (it exists and bills until the lane confirms it
  gone), and `host_limit_reached` says how many are being removed and since when. A failed removal leaves the host live (it still counts against the
  limit), raises `host_failed` to the app, writes a `failure` row, logs a warning, and is
  retried by the sweep after a backoff of 5 minutes doubling up to an hour; any error the
  teardown raises counts so. A record the owner forgot while a pass held it is not
  deleted by that pass. The owner's own delete of an app's host from Remote Crew
  (`DELETE /api/cloud/{tag}`, aimed at the job's own profile and region) records the ask
  on the app's job (`hosts_sdk.note_owner_removal`), so the sweep confirms it gone and
  frees the slot. A request that leaves the profile or region out is recorded in the place
  the lane's teardown ran in, which `destroy_crew` answers (the job's `profile` and
  `region`). Each failure
  keeps why on the record (`LaunchJob.removal_error`, the plain cause cut by
  `clip_words`, and `removal_error_detail`, the whole text with AWS's own words, both
  credential-redacted and home-scrubbed by `launch_failure_log.kept_text`), and a
  confirmed removal clears both; an unconfirmed teardown keeps
  `hosts_sdk.TEARDOWN_UNCONFIRMED_TEXT`. A lane whose
  teardown deletes the job record itself still counts as removed: the answer carries the
  host's last known fields.
* **Limits.** `app_hosts.max_live_per_app` (2), `app_hosts.lifetime_hours` (4) and
  `app_hosts.sizes` (`light`, `light-x86`), in `config.json`
  ([config](config.md)). One config load answers each check (`hosts_sdk._limits`): a load
  that found a config file it could not parse, a name that read as absent, or a discarded
  section leaves the limits unknown, and a new launch is refused `limits_unreadable`
  (`limits()` then answers 0 hosts and no sizes; a removal still runs). Before schema
  validation the loader reads a malformed `app_hosts` as its tightest value
  (`sections_app_hosts.fail_closed_app_hosts`): a section that is not an object as 0
  hosts and 0 attached machines, a limit (`max_attached_per_app` included) that is not a whole number as its lowest value, a `sizes` that is not a
  list as none. The live count is checked inside the launch lock through
  `start_launch`'s `admit` hook. A host counts from the moment its provision step starts
  (`hosts_sdk.counts_against_limit`): a launch still in preflight (`in_preflight`) has
  made no create call and counts for nothing, a preflight that refuses leaves
  `created_nothing`, and a second launch meanwhile is refused by the one-at-a-time rule
  (`launch_already_running`), never by the limit. That refusal tells an app whose launch
  runs and what it can do (wait; remove its own with `ctx.hosts.remove`; cancel another
  app's from that app; the owner's on its Remote Crew card), not the owner's wording, and
  `launch_record_unreadable` names no record (it may be another app's or the owner's).
  `profile` is an AWS profile and must be in the deploy profile registry (the registry's
  default too, and a name or region EC2 would refuse is refused before a job exists).
* **A launch that created nothing.** `LaunchJob.created_nothing` is set by `run_launch`
  only on proof: the provision step never ran (an earlier step failed), or it raised an
  exception carrying `created_nothing = True`. `ec2.deploy` sets that on a failure before
  its `cloudformation deploy` call (boundary, host policies, source upload, network,
  resolver: the shared boundary is account-wide and kept, the uploaded source is removed
  on the way out), on its own stack lookup (`find_stack`) failing for any reason before
  anything is asked of CloudFormation (`deploy` runs only for a launch's first provision; a
  later one resumes), and on a create AWS refused: for a fresh tag's `create-stack`, an
  answer in `ec2.CREATE_REJECTED_CODES` (the stack quota, a denial, an ended sign-in, an
  invalid request; not throttling or a failure of AWS's own, which the CLI sends again),
  and for the CLI's deploy a first attempt refused at `ec2.CREATE_REFUSED_ACTIONS`
  (`CreateChangeSet`, `CreateStack`). A `DescribeStacks`
  refusal from inside `cloudformation deploy` is no proof (the CLI also reads the stack
  after the change set ran), and neither is a refusal of any later call or any failure
  after the create was accepted. Such a record still runs the provision rollback delete
  and its card says what that delete found, as for any failed provision
  ([2026-11-10](../../decisions/2026-11-10-a-failed-cloud-launch-says-what-it-left-in-aws.md));
  it reads `left_nothing`, is not live and counts for nothing, and an app's remove or the
  sweep drops it without calling the lane again. An engine of another lane
  may set the same attribute on its own refused create.
* **A fresh tag that names a stack already there.** `run_launch` draws a new tag (`kc-`
  and 16 hex digits, `launch_job_model.new_tag`) for each launch, and the EC2 engine's
  `provision` calls `ec2.deploy(create_only=True)`. `deploy`'s first AWS call is its
  `find_stack` lookup, after the input checks and the instance-policy check only, so any
  failure up to and in it (a bad value, a refused or throttled lookup) carries
  `created_nothing`. When the lookup finds a stack with the name, `deploy` raises
  `ec2.TagInUse` before anything else is asked. The tag counts as this launch's only
  once the lookup found no stack: `deploy` then calls `on_tag_checked`, and
  `RealLaunchEngine.provision` marks any failure before that call (its own setup, a
  check, the lookup, `TagInUse`) `tag_unverified` and `created_nothing`. `run_launch`
  clears an unverified tag, and keeps a `created_nothing` proof, before it reads a
  cancel, so neither the failure path nor a cancel's rollback has a name to delete: that
  stack is another launch's, and the owner launches again for a new name. A stack that
  takes the name after the lookup is refused by the create itself: `create-stack` never
  updates an existing stack, and its `AlreadyExistsException` is `TagInUse`, marked the
  same way. Each create sends its own `--client-request-token`, so a request the CLI
  sends twice is not read as a name in use. The source archive's key is the tag as well,
  so its upload goes out with `--if-none-match` (`upload_source(new_only=True)`) and an
  archive already there is kept. S3's SHA-256 of it tells whose it is: the same bytes
  are this launch's own upload, which the CLI sent twice, and other bytes end the launch
  as `TagInUse`. An AWS CLI from before that option uploads nothing: the launch fails,
  with `created_nothing`, and says to update the CLI. The template travels in the call,
  so it stays under CloudFormation's 51,200 bytes (`test_cloud_ec2_create_stack.py`), and
  every parameter the launcher sends is one it declares (`test_cloud_launch_leftovers.py`).
  A resumed provision uses `resume_provision`, never `deploy`. The CLI's own `cloud
  launch` creates the same way; on `TagInUse` it clears its saved pointer, and after a
  failure that created nothing it names no stack. A new built-in EC2 job is written
  `tag_unchecked`, and `run_launch` writes it false through `on_tag_checked` before the
  create runs. A job a restart stopped mid-provision while it is still true
  (`launch_job.stopped_before_tag_check`) is ended before anything else reads it, by
  `run_launch` on resume and by `reap_orphans`: failed (cancelled when a cancel was
  recorded) with `created_nothing` and no tag, so no resume, cancel rollback or app
  removal reaches a stack by that name, since no create can have run. A record written
  before the field existed reads false and resumes as before.
* **A launch worker that cannot start.** `_start_worker` registers the job's cancel and
  skip events and adopts it before `Thread.start()`. When the start raises (the process is
  out of threads) it releases both events and `LaunchJobStore.disown`s the job, so the
  orphan reap fails a resumed one as before. `start_launch` then writes the fresh job
  failed with `created_nothing` (no cloud call ran) and refuses with
  `launch_worker_unavailable` (503). Left pending, it would refuse every later launch as
  `launch_already_running` with no worker to end it. For the same reason `start_launch`
  runs its locked check, create and worker start as one task the caller only waits on
  (`asyncio.shield`): an app call that times out, or a route whose client goes away,
  leaves the launch to start its worker. An app host's teardown is one task per host
  the same way: a cancelled remover leaves it running and holding the host, and every
  waiting caller gets its answer. An app call cancelled while either runs on writes no
  Security Event Log row itself: the task's own end fills the row in (allowed with its
  job, or the refusal or failure) and writes it.
* **The owner forgets a host whose removal keeps failing.** Without that proof a host
  whose removal failed keeps counting. `POST /api/cloud/launch/{id}/forget`
  (`handlers_cloud_launch_close.api_cloud_launch_forget`, route label
  `cloud.launch.forget`) forgets an app's record once `hosts_sdk.forget_allowed_at` has
  passed: at least one failed removal, and `REMOVAL_CONFIRM_GRACE_SECS` (10 minutes) since
  the removal was asked for. It writes one `cloud_launch_forget` row and answers
  `{"deleted", "forgotten": true, "may_remain"}`, `may_remain` naming the lane (never the owner's profile name, which an app page must not read),
  region, tag and instance id, and on the built-in lane the stack, role and instance
  profile names, for a check by hand. Before that, and while a teardown of the host is
  asking its lane (`hosts_sdk.tearing_down`; one runs at a time per host, and a second
  caller waits for it and answers with its outcome, its failure included), it answers `409
  launch_job_kept` with `forget_allowed_at` when there is one. It is the only way to forget a record:
  `DELETE /api/cloud/launch/{id}` removes only an owner's launch that `left_nothing`, and its `409
  launch_job_kept` carries the same `forget_allowed_at`. The route has its own path so an
  app's page can declare `/api/cloud/launch/*/forget` in `permissions.api` and offer the
  owner the button without declaring the launch, cancel or delete routes; the page calls
  it on the owner's own dashboard session, and an app token (backend or agent) is refused
  `403 cloud_owner_only` by the owner gate whatever the app declares. An app cannot
  forget: one that could would launch past the owner's limit while the machines it lost
  track of keep billing. A relayed instance pane does not reach it (deny-other in
  `.github/pane-route-class-baseline.txt`): the dashboard's own pages never call it, and
  it removes the record of a machine that may still bill.
* **Error text.** Every one-line launch error and step text is cut by
  `launch_failure_log.clip_words`: at a word boundary, ending in ` …`; the whole text,
  scrubbed, goes to `error_detail`, which the card's Details shows. The rollback and
  interrupted-launch texts of an app's host say to remove the host from the app that
  launched it (and, if that keeps failing, that the owner can delete it in the cloud
  account and forget the record), not to delete it from the crew list.
* **A failed launch stays readable.** `LaunchJobStore.create` deletes an earlier failed
  record that left nothing on the same lane only when it is the owner's and the new launch
  is the owner's; an app's record is retired only by the sweep, a day after the app removed
  it (`removed_at`), so a removal's answer can be read again. So an
  app's failed launch stays in `ctx.hosts.list()` (`status` `failed`, `live` false, its
  error and `error_detail` redacted and with the account masked), counting against no limit, until the app removes it or the sweep
  retires it `hosts_sdk.FAILED_HOST_RETENTION_SECS` (24 hours) after it ended. The owner's
  dashboard lists it as before.
* **Lifetime.** `dashboard/cloud_app_hosts_sweep.py` runs every 5 minutes and removes each
  app host past `expires_at`, and each one whose removal was asked for and not yet
  confirmed once its backoff has passed, whether or not the app is still enabled or
  granted. The ask is `removal_requested_at`, written through
  `LaunchJobStore.keep_removal_request`, which writes it again on every later save of a
  launch still running (its worker saves its own copy without it). `save` keeps the
  confirmation (`removed_at`) against an older copy the same way. The ask and a sign-in
  restart's claim share the launch lock: a restart after the ask answers `409
  launch_crew_removed`, and a teardown that finds the job claimed first keeps the ask and
  leaves the host to the next pass, which cancels that sign-in. The owner's cancel
  (`cancel_requested`, a `cancelled` launch) is not an ask: it may stop only a sign-in
  retry, and a host it leaves goes at the end of its lifetime. A gateway that is stopped
  removes nothing until it starts again.
* **Lanes.** A lane that asks the owner to confirm a credential recipient, and
  `kiro_managed_env` (which deletes through its own route), are not offered to apps.
* **Sign-in.** An app launch skips the Kiro sign-in by default. With
  `skip_signin=False` the owner finishes it on the Remote Crew card; the code never
  reaches the app. With `sign_in="api_key"` the host signs in with this computer's saved
  Kiro API key ([Sign-in with this computer's Kiro API key](#sign-in-with-this-computers-kiro-api-key));
  the app names the mode only, and the key never crosses the seam.

## Sign-in with this computer's Kiro API key

A launch can end with the new host signed in with the `KIRO_API_KEY` this computer saved
in its data home's `.env` (Settings > Kiro account), with no device code. Decision:
[2026-12-20](../../decisions/2026-12-20-a-new-host-signs-in-with-this-computers-saved-kiro-api-key.md).

* **Choosing it.** `POST /api/cloud/launch` takes `sign_in`, whose only value is
  `api_key` (anything else is a 400 `invalid_body`), whatever `skip_signin` says; absent,
  `skip_signin` chooses between a skip and the device code. `api_key` with a non-default `login_target` is a 400
  `invalid_login_target`: a key signs in as its own account. `ctx.hosts.launch` takes the
  same `sign_in`. The job records the mode as `LaunchJob.signin_mode` (`device_code` or
  `api_key`; a job file without it, or with an unknown value, is `device_code`); skipping
  stays `signin_skipped`.
* **Refused before a job exists** (`dashboard/cloud_launch_start.start_launch`, shared by
  the route and the seam): `no_saved_key` (409) when the `.env` holds no `KIRO_API_KEY`
  that `kas_api_key.key_problem` accepts, or one a container launch wrote
  (`config/launch_cred_keys.py`), and `api_key_sign_in_unsupported` (400) when
  the lane's engine has no `sign_in_with_api_key`. Only the built-in EC2 engine has one.
  `ctx.hosts` publishes both answers from the same checks: each `providers()` row's
  `api_key_sign_in` is `cloud_launch_start.lane_takes_api_key` (the launch's engine
  resolve and `launch_api_key.engine_takes_api_key`), and `limits()`'s `has_saved_key` is
  `launch_api_key.has_saved_key`, a presence boolean only.
* **No skip during the hand-over.** The sign-in step closes skip admission before an
  `api_key` hand-over starts: a skip that was accepted before that is honoured (no key goes
  over and the step reads `skipped`), and a later one is a 409 `signin_skip_unavailable`.
* **Telling the outcome apart.** A launch whose hand-over failed reads `status: done`,
  `sign_in: "api_key"`, `signin_skipped: false` and its `signin` step `failed`; a skipped
  one reads `sign_in: "skip"`, `signin_skipped: true` and the step `skipped`. A caller
  needs no `error` text to tell them apart. The host view's `signed_in` is the job's
  `signin_detected`: whether the host is signed in, whichever way.
* **The pod key goes along** (`cloud/pod_key_seam.py`). When `pods.sign_in` is
  `api_key` and a key the Settings form accepts is saved as `POD_KIRO_API_KEY` in this
  computer's `.env`, the `api_key` hand-over seals `{"kiro_api_key", "pod_key",
  "pod_mode"}` (JSON) instead of the bare key, and the host's `--api-key-sealed` saves
  the engine key first, then the pod key and `pods.sign_in` as its own
  `POST /api/pods/sign-in` would (`.env` at 0600 under its lock, the mode put back when
  the `.env` write fails, one `pods.sign_in.save` row naming `cloud_launch`). A key the
  form accepts holds no `"`, so the two forms cannot be confused. The host prints
  `__KIROCREW_POD_KEY_SAVED__` once it saved it; a host without the pod sign-in, or one
  that refused, still keeps the engine key. The job records `pod_key_sent` and the
  host view shows it: the host saved the pod key and set its `pods.sign_in` to
  `api_key`. It does not say a pod is signed in: a pod built from older code than the
  host's can still boot signed out. `ctx.hosts.limits()`'s `has_saved_pod_key` is
  `pod_key_seam.has_pod_key_to_send`, the check the hand-over makes. The pod key is
  read from `.env` and never put in this gateway's environment. Every read and write of
  the pod sign-in goes through `pod_key_seam._pod_sign_in`.
* **The owner's device code for an app's host.** `ctx.hosts.launch(...,
  skip_signin=False)` parks the launch at `awaiting_signin`. The host view then reads
  `awaiting_owner_signin: true` and `signin_waiting_since` (when the code was shown,
  `SigninPrompt.shown_at`); it never carries the code. The code is read only by the
  owner's own session, from the routes the Remote Crew card uses: `POST
  /api/cloud/launch/{id}/signin` (the prompt, or a re-probe of the box once the wait has
  ended), `POST /api/cloud/launch/{id}/signin/restart` (a new code) and `POST
  /api/cloud/launch/{id}/signin/skip`. They act on an app's job as on the owner's, and
  `_guard` refuses an app token. The wait is `login.SIGNIN_WAIT_SECONDS` (150 s); then
  the step reads `skipped` with `signin_skipped: false`, the job ends `done` with the
  code kept, and the one-launch lock is free. A restart holds it again for one more
  wait. A gateway restart mid-wait resumes the step with a new code, or `reap_orphans`
  ends the job, so no wait outlives its budget.
* **The step.** In `api_key` mode the sign-in step runs `launch_api_key.ApiKeySignin`: the
  launch worker reads the key from the `.env` and calls
  `engine.sign_in_with_api_key(instance_id, profile, region, api_key)`. No device code is
  started, so a cancel or a skip has nothing to stop. Done: step `done`,
  `signin_detected` true. Not done (no key at run time, an old host, a refusal on the
  host, an SSM failure): step `failed` with a fixed sentence, and the launch still
  registers the crew and ends `done` with that sentence on `job.error`, as a missing
  registry row does. The card's own sign-in still works then.
* **The channel** (`cloud/api_key_handoff.py`, `cloud/api_key_seal.py`). The launcher's
  only way into an unregistered host is `ssm send-command`, and AWS keeps its parameters
  and its output in the account's command history. An `ssm start-session` does not help:
  an account can turn on Session Manager logging (S3, CloudWatch or disk) at any time, and
  AWS then stores what the session's terminal reads and prints. So the key is sealed to
  a key pair the host makes: `kirocrew kas login --api-key-receive` on the host writes an
  X25519 private key to `<data home>/run/kas-api-key-receive.key` (0600, owner only on
  Windows too) and prints only
  the public key; the gateway seals the key to it in memory (ephemeral X25519,
  HKDF-SHA256 with both public keys in its `info`, AES-256-GCM); and
  `printf '%s\n' <payload> | kirocrew kas login --api-key-sealed` on the host deletes the
  private key, opens the payload and saves the key as `POST /api/kas-login/api-key` does
  (`.env` at 0600, `agent.acp_backend=kas`,
  `agent.kas_api_key_sign_in`). AWS keeps a public key, a payload nothing it holds can
  open, and two fixed lines. A payload replayed later finds no private key. A host whose
  `kirocrew` predates the flags answers argparse's exit 2, and the step says the host is
  too old.
* **Where the key is.** Only in the launch worker's memory, as one argument. Never in an
  argv (the `aws` argv carries the payload), a job file, a log line (failures log their
  exception type only), an audit row, an HTTP answer or an exception text; the host's own
  refusal is quoted on the step with the key taken out.
* **Agents.** `hand_over` starts with `aws.assert_human_action`, as `ec2.deploy` does, and
  `run_aws` refuses `ssm send-command` from an agent session. A launch an agent's tool call
  starts through `ctx.hosts` runs in the gateway, which carries no agent marker, so it
  passes, bounded by the app's grant and the owner's limits; the agent never holds the
  key, and the sandbox masks `.env` from its own shell.
* **The box build.** The host must run a Kiro Crew that has the two flags. The EC2 lane
  installs the local checkout the gateway runs from (`cloud/source.py`), so a gateway
  run from a checkout that has them gives the host them.

### Pods on an app's host

`ctx.hosts.pod`, `pod_api`, `pod_open` and `pod_close` (App Kit level 109,
`apps/host_pods_sdk.py`) run a pod of a local commit on a host the app launched, on any
lane whose descriptor declares a `pod_transport`. Core reaches the host only through the small transport the host's lane hands
out (`platform/interfaces_pods.py`): `run` a script and `forward` a loopback port. A lane
declares which of the two its hosts offer on its descriptor
(`RemoteProvisioner.pod_transport`: `()`, `("run",)` or `("run", "forward")`; `pod_parts`
reads any other value as `()`), and its engine's optional `pod_transport(instance_id=,
tag=, profile=, region=)` returns the object; a lane that declares nothing, or whose engine has no such method, is
refused `pods_unsupported`. A lane that declares `run` alone refuses an `up` that needs a
bundle and the reads `status`, `logs` and `pod_api` (`pod_send_unsupported`, before any
script runs), and `pod_open` (`pod_open_unsupported`): a forward carries the bundle, the
pod's token and every answer that holds the pod's own text, and core has no other way to
send any of them without a script's output carrying it. The built-in lane declares both, and `RealLaunchEngine.pod_transport`
returns `ec2_pod_transport.Ec2PodTransport`, so none of this adds an AWS call: `run` goes
through `ssm.run_command` and `forward` through `ssm.open_port_forward`. Core treats every
lane as one whose script text and output others may read, so no script and no answer holds
a secret on any lane. Core bounds each call into the lane itself
(`host_pod_transport.bounded`, a daemon thread it abandons when late): a `run` gets the
verb's wait plus `RUN_GRACE_SECS` (15 s), a `forward` its 30-second ready time plus
`FORWARD_GRACE_SECS` (5 s), a forward's `close` 5 s. A call past that fails the app's call
as `host_failed` with `transport_timed_out` on the audit row, and a forward that comes back
late is closed when it does. Anything else a lane raises fails the call as `host_failed`
with the exception's type name on the row and its redacted text for the app. Core reads
the first 24,000 characters of a script's output (`OUTPUT_KEPT`) and no further. The attach lane
reads both pipes with a bound: it keeps four bytes for each of those characters of stdout
and ends the run at the first byte past that, and keeps the first `RUN_STDERR_BYTES`
(64 KiB) of stderr, reading and dropping the rest.

| Module | Owns |
|---|---|
| `host_pod_upstream.py` | The URL rules for the repository a host clones: `UPSTREAM_RE` accepts `https://host[:port]/path` with no userinfo, `ssh://[user@]host[:port]/path` and `user@host:path`, at most 300 characters, and nothing else (no password or token, no `http`, `git`, `file` or `ext::` transport, no query, no whitespace or shell character, no value starting with `-`); `BRANCH_RE` the default branch; `shown` the URL as an app sees it, host and path only. The host job carries copies of both patterns, pinned equal by a test |
| `host_pod_bundle.py` | `upstream(checkout)` is the one place that decides which repository the host fetches from, read from the checkout's own git config, never from the app: a remote that names the public repository (`is_public_remote`, https and ssh spellings) with a fetched `main` is the canonical `ec2.PUBLIC_REPO_URL` and `main`, as it always was; otherwise the remote the current branch tracks (`branch.<name>.remote`), then `origin`, then the others by name, the first whose URL `host_pod_upstream.allowed` accepts and whose default branch is fetched (`refs/remotes/<remote>/HEAD`, else `main`, else the older default branch name `host_pod_bundle` falls back to). A remote whose URL is off the rules is refused `upstream_not_allowed`, named without its URL; none at all is `no_public_base`. `build(checkout, commit)`: refuses unless *checkout* is a git top level (its path compared as git prints it, less only the line end) whose `HEAD` is *commit* and, when `HEAD` names a branch (read whole, never `--short`), that branch's tip is *commit* too, so the branch whose upstream is read is one *commit* is on; finds that upstream and packs `<commit> --not <upstream commit>` into a v2 bundle (every walk reads *commit* and the upstream's commit id, resolved once, never `HEAD` or the ref's name, so a checkout that switches branch or fetches during the build cannot change what the bundle carries), carrying the upstream's URL and branch (`Bundle.upstream_url`, `Bundle.branch`), capped at `MAX_BUNDLE_BYTES` (64 MiB): a bigger one comes back with no data and `Bundle.too_large` set, its `asks` read first, and `up` still asks the host with a `start` of size 0, so a commit the host keeps runs and a better base it keeps is cut against; only `not_kept` refuses `bundle_too_large` (a lane with no forward asks the same way before `pod_send_unsupported`). A shallow checkout whose range reaches its shallow cut (a commit of the range that `rev-list --parents` shows with no parent while its own object names one) is refused `shallow_checkout` before any pack, since the bundle would name no prerequisite for the parents it hides. It writes the bundle header itself and packs with `pack-objects --revs --missing=allow-promisor`, so a partial clone (`--filter=blob:none`) ships while `git_command_env()` keeps lazy fetching off. It is cut against public `main` and against the commits sent to that host before (`build(..., sent=)`: `LaunchJob.app_pod_tips`, the last `MAX_SENT_BASES` (8) commits a bundle carried there, each present in the checkout and named to the host in the same `start` call, which refuses `bases_gone` before anything runs unless the host keeps every one; the gateway then drops only the commits the host named and builds and starts again, at most three tries; on `bases_pending` it cuts this up against the other bases and keeps the pending ones in the record; on `bases_better` it adds the named commits and cuts against them. The record is a hint and the host's refs are the truth: a bundle cut against no sent commit carries `asks`, the commit's first-parent ancestors the upstream lacks (up to 8), which `start` checks), so a second `up` of a checkout carries only what is new since the last send, and an `up` of a commit the host already holds sends nothing (mode `present`, started as `github`). It packs a thin pack (each changed file a delta against its version at the boundary, which the host has or its partial clone fetches from the public repository while it indexes the pack) unless the checkout lacks one of those versions: `missing_bases` reads them from commits and trees alone (the paths each commit of the range writes a new version to, by `diff-tree --stdin -r -m`, so a version a later commit deletes counts and a change of mode alone does not, then each boundary commit's file at those paths by `ls-tree -r`, then `cat-file --batch-check`; a listing that fails, is cut by its cap or meets more than 32 boundary commits raises `ProbeIncomplete`, never an empty answer, and the thin try's fallback note then says the check did not finish), and when any is absent the bundle is packed whole at once, without a doomed thin try, and its `note` gives the bundle's size, how many versions are missing, a few of their paths, about how many bytes filling the ones found absent costs (estimated from the same files' current versions, with a second estimate that counts the unchecked ones too, which a fill also asks for) and ONE shell command (`fill_command`), which the note says to run in that same clone because it names that clone's `HEAD`, that fetches every one, whatever the count (its parts also travel as data, `Bundle.fill`, checked by `checked_fill`: the resolved checkout, the head, the boundary ids, the first remote name and `remotes`, every one the command asks, each id 40 or 64 lowercase hex; one bad part drops the whole value; the `up` answer carries it as `fill` beside `pack_note`, outside the redactor): it lists them as the check does (`_fill_listing`: the same `diff-tree` and `ls-tree` reads, then `cat-file --batch-check` with lazy fetching off) and hands the ids to `git fetch --no-prune --no-prune-tags --filter=blob:none --stdin <remote>` from each promisor remote in turn while any is still missing, the way git fills a partial clone itself, and runs no fetch when none is (a `fetch --stdin` given no id fetches the remote's configured branches). A version the probe did not settle (it ran out of time, a reply was cut before its first whole line, or git stopped early for any reason but the older git's lazy-fetch refusal, which names the version it refused) is reported as not checked, never as absent (a reply its output cap cut resumes at the first version it did not answer): the pack still goes whole and a fill still fetches it, but when no version was found absent the note promises no thin bundle from a fetch, does not offer `fetch_bases` again, and says the next bundle checks them again, giving the fill command only for fetching any that are absent now. With `fetch_bases=True` (off by default) `build` runs that fetch itself first (`fill_missing`): only those ids, by id, from the upstream URL `upstream()` checked (`Upstream.url`, never a promisor remote's own URL; one off `host_pod_upstream.allowed` fetches nothing, and `--` comes before it; a checkout whose own config `update_governance.repo_exec_config_reason` refuses (checked after the cheap object and size caps, with every probe git run through `_git`, so through the sandbox and within `FILL_SECS`, by its `run=` seam), a `url.<x>.insteadOf` rewrite among it, fetches nothing either, since the rewrite would move the fetch off the URL checked), with no ref written or pruned (`--no-prune --no-prune-tags`, whatever the checkout's `fetch.prune` and `fetch.pruneTags`), with the checkout's `fetch.bundleURI` emptied for the call (`-c fetch.bundleURI=`), so no bundle feed is downloaded from a URL other than the one checked, refused over `MAX_FILL_OBJECTS` (20,000) or `MAX_FILL_BYTES` (512 MiB) as estimated from the current versions, then bounded by what git receives, since the earlier versions can be far larger (a large file replaced by a small one): git keeps the whole fetch as one pack file (`-c fetch.unpackLimit=1`, with `gc.auto=0` and `maintenance.auto=false`) and runs under `sh -c 'ulimit -f'` at the cap (`_size_limit`), so the kernel refuses a write past it and the fetch fails (a partial `tmp_pack_*` of at most the cap stays until git prunes it); with no trusted `sh` nothing is fetched; killed after `FILL_SECS` (180 s); what it could not do goes at the front of the note, a fill that times out or cannot run included (`not fetched: git did not finish within 180 seconds`), and the bundle then goes whole. A thin pack that still fails is packed whole once, with a note too. A partial clone is found from every config git reads as one (`promisor_remotes`): `extensions.partialclone` or the older `core.partialclone`, `remote.<name>.promisor` read as git reads a boolean (`--bool`, so a valueless key is true), and `remote.<name>.partialclonefilter`; each config read is `-z` and refused `git_failed` past its 1 MiB cap rather than read as empty, and a remote's URL is `remote get-url`'s whole answer less its one line end, so the URL checked is the one the checkout fetches: when every promisor remote is the public repository, the blobs it lacks are left out and the host, a partial clone of the same repository, fetches them on checkout; otherwise a needed object that is missing (`rev-list --objects --missing=print`, read up to `_LISTING_BYTES`, 16 MiB, and refused `git_failed` past it rather than read as complete) refuses `partial_clone_missing` at once, naming the one command that fills it, a loop over the promisor remotes that hands `git -C <checkout> rev-list --objects --missing=print HEAD --not <upstream ref> <sent commits> | sed -n 's/^?//p'` to `git -C <checkout> fetch --no-tags --no-prune --no-prune-tags --stdin <remote>` while it still prints any, which lists the ids itself and names each sent commit by its first 16 digits, so it holds no whole id the redactor would replace. All the git calls of one `build` share a 60-second deadline (`BUILD_SECS`), after which a call is killed. Each call's stderr is read on a thread of its own alongside stdout and only its last 8 KiB are kept (`_drain`), so a git that writes more than a pipe holds there never stalls. Each call runs in a session of its own, and a call stopped at its deadline or its output cap is killed with that whole session (`platform_compat.kill_popen_tree`), so the git a sandbox launcher forks dies with the launcher. A `_text` read over its cap refuses `git_failed`; the boundary listing (`rev-list --boundary`) and the missing-object listing count only the lines they keep (`-` and `?`) against that cap. A call's timer runs to its deadline, not for the time left before the sandbox spawn, and a call whose timer or reader thread cannot start kills the git it started and refuses `git_failed`. Mode `github` with no bytes when `main` already has the commit. Trusted `git`, `git_command_env()`, through `sandboxed_spawn_argv` Every git call it makes runs with `GIT_NO_LAZY_FETCH=1`, and every one but `fill_missing`'s fetch with `GIT_ALLOW_PROTOCOL` empty, so no transport starts even on a git too old to read `GIT_NO_LAZY_FETCH` and reading a partial clone contacts no promisor remote: an object it lacks reads as missing, and the one fetch is `fill_missing`'s from the checked upstream. | <!-- wokeignore:rule=master -->
| `host_pod_scripts.py` | `script(verb, *args)`: the script for the lane's `run`. It first checks that `base64`, `gunzip` and `git` are on `PATH` (`TOOLS`) and otherwise prints a `no_tools` result naming the missing ones and exits 69; then finds a Python 3.7 or later with `host_python.find_python` (`python3`, the interpreter of the host's own `kirocrew` launcher, then `python3.X`) and otherwise prints a `no_python` result and exits 78; only then writes the job and the sibling it imports (`JOB_FILES`: `host_pod_job_env.py`, `host_pod_job_probe.py`, `host_pod_job_stop.py`, `host_pod_job_token.py`, `host_pod_job_up.py`, then `host_pod_job.py`; gzip, Base64 decoded with `base64 -d`, or `-D` where `-d` is refused as on an older macOS) into `~/kirocrew-host-pods/job-<sha256 of both>/`, each renamed into place from a temp folder of the script's own, the job last, and runs `<that python> host_pod_job.py <verb> <args>`. Either refusal runs nothing and reaches the app as `host_failed` with its code on the row. `VERBS` maps each verb to the patterns of its arguments; a value off them raises `ScriptRefused`, and each is `shlex.quote`d |
| `host_pod_job.py` | The program the host runs, stdlib only, Python 3.7 or later, never imported by the gateway. How a job outlives the script is the host's to decide (`backend`): a `systemd --user` unit on a host booted with systemd (`/run/systemd/system` exists), as below; otherwise, or with `KIROCREW_POD_BACKEND=detached`, a detached process (`launch`: this file under the same interpreter, in a session of its own, its pid, its start time (`/proc`, or `ps -o lstart` without it; a child whose start cannot be read is killed and `job_not_started`) and a random mark every process of it inherits (`KCHP_JOB`) in `pods/<name>/<unit>.proc.json`, which the child waits for on a pipe before it runs anything (`KCHP_GATE_FD`), so no job runs without that record, its output appended to `<unit>.log`, its exit status and monotonic exit time written to `<unit>.exit.json` by the job itself). A detached job stops itself at its deadline (`SIGALRM`, `job_stopped`), is alive while that pid runs with that start time, reads `failed` with result `killed` when it died without writing its exit, and is stopped with `SIGTERM` to its session, then `SIGKILL` after 10 s (`stop_job`, `host_pod_job_stop.stop_group`); a `down` whose group is still there after that answers `down_failed`, and a process that cannot be read (`ps` missing or failing, a record with no start time and no exit) is `status_failed`, never stopped or gone. A job ends what is left of its group as it exits (`end_own_group`: a command a timeout killed leaves its own children), and a stop of a job whose leader is gone signals the group only while a member carries the job's mark (`left_over`), since an empty group's id can go to another program. A systemd launch writes `{"runner": "systemd"}` there, so a job is read and stopped by the runner that launched it (`runner_of`), whatever `KIROCREW_POD_BACKEND` says later; on systemd `stop_job` runs `systemctl --user stop`; `KIROCREW_POD_BACKEND=systemd` forces the unit path. Lingering is a systemd host's concern only. On systemd, `start` first makes sure lingering is on (`ensure_linger`): Run Command reaches the job through `sudo -u ec2-user -i`, a login that starts a user manager and its bus, and without lingering logind stops that manager and every unit in it when the login ends, so the job reads `loginctl show-user <user> -p Linger`, runs `sudo -n loginctl enable-linger <user>` when it is not `yes`, reads it again, and fails `no_linger` (its detail names neither the user nor sudo's text; naming the command an administrator runs) when it is still not `yes`; no unit starts without it. It then runs `run` as the user unit `kchp-<name>` (`systemd-run --user`, with the script's `PATH`, `RuntimeMaxSec=3600`, kept loaded when it fails so its result can be read). `run` listens on `127.0.0.1:<port>` for 300 seconds and keeps the one stream of the given size and SHA-256 (answering `ok`), clones the checkout's upstream (`start`'s `REPO` and `BRANCH` arguments, checked against the same patterns again) once with `--filter=blob:none --origin origin` into a clone of that upstream's own (`~/kirocrew-host-pods/repos/<first 16 hex of the URL's SHA-256>`, `host_pod_job_env.clone_dir`; the folder must be absent or empty, and a folder with something else in it is never deleted), or sets that clone's `origin` back to the one URL when it has any other, and with no bundle fetches the branch, with this user's own git config and credentials (git's messages in the C locale and no replace refs, `host_pod_job_env.git_env`), fetches the bundle's missing prerequisites from it by id, fetches the bundle and checks its head, checks it out at `~/kirocrew-host-pods/wt/<name>` (a folder there that is not a worktree of one of the job's clones, `host_pod_job_env.worktree_clone`, fails `checkout_failed` untouched; a worktree of another clone is removed and added again from this one), and runs `kirocrew pod up <name> --checkout <wt> --provision --json --no-token`. Each phase (`starting`, `receiving`, `fetching`, `provisioning`, `up`, `failed`) goes to `pods/<name>/state.json` with the time it began, and each has a deadline (`PHASE_SECS`: 120 s, 360 s, 1,200 s, 1,800 s) that also bounds the job's own commands; a `SIGTERM` from systemd writes `failed` (`job_stopped`). `status` checks a phase that is not final from one `systemctl show` reading: the job is alive while its unit runs and the unit's `MainPID` is not 0 (the job is the main process, and systemd clears `MainPID` the moment it exits, while the unit can stay `active` or `deactivating` until the processes it started stop). A job that is not alive makes that same read write `failed` with `job_gone`, the unit's `Result` and exit and the last 20 journal lines (`log_tail`), and stop the unit; only `starting` may have no process yet, for 30 seconds, and after that it is judged only with the pod's name held (`name_lock`) and the job read again, so a `start` still launching it is never judged; while another verb holds the name the state is left as it is. A phase past its deadline is stopped and written `phase_timed_out`, also when the job wrote that stop as its own `job_stopped`; a phase is aged on the monotonic clock (`phase_mono`, written with the phase), so a wall-clock step never ends one early. A phase the job moved past before that write is left as the job wrote it. `job_running` comes from the same reading. On a `job_gone` failure `phase_since` is when the job's process exited (`ExecMainExitTimestampMonotonic`, converted to wall time), or when the failure was found if systemd does not say; on `phase_timed_out` it is when the job was stopped; `updated_at` is always when the state was last written, so on a failure the time it was found. The job log leaves out the `Failed to open …/transient/kchp-<name>.service` line systemd logs on each `daemon-reload` after the unit has stopped. A phase `up` whose `kirocrew pod status` says the pod is not up reads `failed` in that answer (`host_pod_job_probe.gone_since_up`): `host_restarted` when the boot id recorded at `up` (`/proc/sys/kernel/random/boot_id`) differs from this boot's, else `pod_stopped`. The recorded `up` is not rewritten, since `pod status` also reads `down` while systemd waits to restart the unit and during a `restart`: a later read of the healthy pod reads `up` again, and `start` still finds it `already_running`. `status` also returns `phase_since` (the phase's start, `phase_at`; `updated_at` for a state file without it) and `updated_at`, and passes on `status`, `port`, `health`, `build` and, when the host's build prints them, `sign_in`, `sign_in_problem`, `backend`, `not_enforced` and `process`. `restart` waits up to 60 s for health 200 and reports the pod its last status read found (`unknown` when that read named no status). `logs` returns the pod's own log (`pod logs --json`, the text form when that has none) and the job's journal. `api` and `url` run the matching `kirocrew pod` verb. Every verb that acts on a pod by name (`restart`, `logs`, `api`, `url`, and the token `serve` mints for `handout`) runs its `kirocrew pod` verb with `--expect-checkout ~/kirocrew-host-pods/wt/<name>` (`guarded`, `own_run`): the pod CLI compares the pin under the pod's name lock and acts inside that lock, so no `down` and `up` of another checkout can take the name between the compare and the act, and its refusal is `not_this_apps_pod` with nothing done (`NotOwnPod`, carrying the pin it read). There is no separate ownership read before an act. The reads that only report (`status`, the `already_running` answer) read `pod status --json` and count a pod only when its `pin` is `pinned` to this job's worktree (`own_pod`, `pinned_here`: the same directory by the file system's identity); `status` then reports no pod, except that no pod of the name at all (pin `absent`, as after a `pod down` by hand) reports it `down` and so `pod_stopped`, a `pod status` read that fails reports its `status` as `unknown`, never `down`, and `logs` refused with pin `absent` returns the job's own journal with an empty pod log, as
does a `logs` whose record says no `pod up` ran (`stopping_bin`), with no driver run. A pod driver whose `pod token` lacks the option is not used (`able`), so these verbs fail closed rather than run unguarded. `start` with no bundle to upload answers once the job is launched; only a bundle start waits for its receiver to listen, up to 30 s. A receiver not listening after that is `job_not_started`. A name the app reserved proves nothing: a failed first `up` leaves it, while the owner's pod of that name is pinned to the owner's checkout. `down`, and a rebuild's stop, run `kirocrew pod down <name> --expect-checkout ~/kirocrew-host-pods/wt/<name>` (`stop_own`), so the pod CLI refuses, before anything stops, a pod of that name pinned to any other checkout: an owner's pod of the same name is never stopped, even after a failed first `up` left the job's worktree behind. A refusal with pin `absent` (no pod of that name at all) reads as stopped; a stop counts only with exit 0, and any other answer is `down_failed` and keeps the checkout, state and name. A `start` records `pod_up_ran: false` for a pod name with no worktree yet, and the job sets it true just before its first `pod up` (`host_pod_job_up.up_pod`); a retry keeps it, and a rebuild sets it false again once its
stop of the old pod is confirmed, so a failed install after that stop leaves nothing to
stop. A job whose record says no `pod up` ran has no pod to stop, so a later `up` or `down` runs no driver at all, even one that is there (`stopping_bin` reads the record first); a record without the field, or with it true, keeps the refusal. A name with neither a record (`state.json`) nor a worktree on the host never got its `start` (or its folder was deleted by hand), so a `down` of it with no driver there answers `nothing_found` once its pin (`pin_file`) is absent too: the name goes back, and no stop is claimed; a place that cannot be read counts as one with something in it (`absent`). A `down` with no worktree still runs the guarded `pod down`, so a pod pinned to that removed path is stopped and any other is left alone. `start`, up to its launch, and `down` each hold the pod's name on the host (`name_lock`, `pod-<name>.lock`, which a `down` that ends removes; a lock file that cannot be opened is `lock_failed`, after which the gateway gives the name back): the gateway can lose a `start`'s answer while that `start` goes on, so a `down` waits for it and then stops what it launched, and a `start` beside a running `down` is refused `pod_busy`. Every script names the gateway's host record (`KCHP_OWNER`, the job id, from `host_pod_transport.owned_by`) and when the gateway built it (`KCHP_SENT`, milliseconds of its clock). Under the name's lock a `start` or `down` sent before the latest one of the same record seen there is refused `superseded` (`fence`, `pod-<name>.sent`, which outlives the pod's folder and goes with a clean), so a `start` the lane delivers after the `down` that gave its name back, or after a newer `start`, starts nothing. A pod a `start` wrote for one record (`state.json`'s `owner`) is refused `not_this_apps_pod` to every verb of another record (`check_owner`): two gateways, or two apps, on one account of one host share pod names. A `down` whose guarded stop is refused because the pod of that name is pinned to a checkout outside `~/kirocrew-host-pods/wt` (the owner's own) removes the job's worktree and folder and answers stopped (`PinnedElsewhere`): this job's first `pod up` was refused, so nothing of it runs, and the app gets its name back. A `down` ends within `DOWN_SECS` (540 s), its waits for both locks included, or answers `down_failed` with the name kept; the gateway waits longer (`host_pods_sdk.DOWN_WAIT_SECS`, 600 s), so no `down` removes files after the gateway gave up. A read (`answer`) never stops another read's job: a port one still holds answers `port_busy`, and the gateway draws another. Reads launch their jobs one at a time for a pod (`answers_lock`, `pod-<name>.answers.lock`, waited for 30 s, else `handout_failed`), and a `down` holds that lock while it stops every answer job the pod's folder records (a read's phase file or the job's record) and removes the folder. Each step of a `down` has what is left of `DOWN_SECS`: it removes the worktree and the folder with `/bin/rm -rf` and checks they are gone, drops its own worktree's registration in the clones by path once nothing is left at that path (`git worktree remove --force --force`, so a registration a killed `worktree add` left locked goes too; never a repository-wide sweep), and leaves a folder there that is not the job's and what names it and runs `update-ref -d refs/kchp/in/<name>`, and any of them that fails or is left undone is `down_failed` with the name kept. A `pod up` the job ended (its timeout, or a stop of the job) is killed before its own rollback runs, so the job stops the pod pinned to its worktree (`roll_back`, the guarded `pod down`) before it writes `failed`. The host's `kirocrew` is the first executable of the install locations the remote mint searches (`KIROCREW_CANDIDATES`, the same paths as `token_mint.REMOTE_BIN_CANDIDATES`), then `PATH`. `last_document` reads the documents the host's CLI prints, single-line and the indented `pod api` envelope alike. `handout` hands the pod's token over a forward (below). A `start` names an upstream other than the public repository by `sha256:<SHA-256 of its URL>` (`host_pod_scripts.upstream_ref`); the URL comes first on the receiver's stream, on a line the receiver keeps only when its SHA-256 is that one (`receive_upstream`), for a bundle and for a commit the host keeps alike, so no script or job argument carries a URL that may grant access by itself. `url` runs within `URL_SECS` (60), under the gateway's `URL_WAIT_SECS` (90), and `logs` within `ANSWER_WORK_SECS`. An `api` read whose path has a query gives it to the pod CLI on standard input (`pod api NAME GET - --path-stdin`), never in its arguments, and a host CLI without that option refuses the query. A bootstrapped `kirocrew` that lacks what `able` asks of an installed one is refused `driver_unsupported` before it boots a pod, and `answer NAME PORT SHA256 READ` hands the answer of a read whose text is the pod's own (`status`, `logs`, `api`: an API body, a log, a failure's reason) the same way, the read's own arguments (its line count, or its method and path with the query) coming over the forward after the secret (`read_request`), never in the script, one job per port (`answer_unit`, `kchp-NAME.answer-PORT`: the `.` is a name no pod's own or token job can have), computed only for the connection that proves the secret (`serve`, `answer_of`), so a script's output, which the built-in lane keeps in the account's command history, carries the phase alone; a failure whose detail quotes a command's output (`JobError.quoted`) prints its code only. Pods of one upstream share its clone, so every job fetches its commit into a ref of its own (`refs/kchp/in/<name>`, read back from there, never from `FETCH_HEAD`) and holds the clone's lock (`repo_lock`, an `flock` on `~/kirocrew-host-pods/repo.lock`, waited for until the phase's deadline) from its fetch through its checkout, and while it keeps a commit or removes a worktree; a rebuild stops its own pod first (`stop_own`, with the driver its up chose, inside the `fetching` phase and its deadline) and changes its worktree only once the pod reported stopped, and a first up stops no pod of that name; two ups started together on one host each run their own commit. After fetching a bundle the job keeps its commit at `refs/kchp/sent/<commit>` (`keep`); a commit counts as present when the clone holds it, read with `rev-list --missing=print` so a commit it lacks is never asked of the promisor (`has_commit`), and a `refs/kchp/sent/` ref contains it (`mode_present`, `for-each-ref --contains`; `start`'s probes and its wait for a pending base share one deadline, 90 s, and fail `timed_out` past it), as the gateway reads presence, so a rollback to an ancestor a bundle carried is checked out locally with no fetch. `start` takes `NAME COMMIT MODE PORT SIZE SHA256 REPO BASES BRANCH ASK` and decides in this order: `pod_busy` while the pod's own job runs or its unit still drains (`deactivating`); `already_running` (no job started, the pod left as it is, the state written `up` on `COMMIT`) when its `kirocrew pod status` says `up`, pinned to the job's worktree, and that worktree's `HEAD` is `COMMIT`, whatever the state says (a failed `up` of another commit leaves its phase while the pod it did not replace still serves); a `pod status`, or the `HEAD` of a serving pod's worktree, that cannot be read refuses the start (`status_failed`), since a job launched then would stop that pod; `present` (started with no bundle) when the host keeps `COMMIT`; `bases_better` naming the commits of `ASK` it keeps (the gateway's guesses, below) when the bundle was cut against none; `not_kept` for a `bundle` start of `SIZE` 0, which only asks (the gateway sends it for a bundle it cannot send, over `MAX_BUNDLE_BYTES` or on a lane with no forward, and refuses that up with `bundle_too_large` or `pod_send_unsupported` on this answer); then the commits of `BASES` (up to 8, or `-`): one another pod's live job is still receiving or fetching is waited for up to `PENDING_WAIT_SECS` (60 s), and `start` refuses `bases_gone` with the ones nothing brings and otherwise `bases_pending` with the ones still on their way; last, for a `github` start on a host that already has its clone, `not_upstream` naming the commit the upstream's `BRANCH` is at when the upstream refuses `COMMIT` by id (`host_pod_job_probe.upstream_lacks`, under the clone's lock, at most `UPSTREAM_ASK_SECS` (20 s) for the lock and each fetch; a lock still held, or an upstream that cannot be reached, asks nothing): the gateway's copy of the branch was out of date (a force-push), so it builds again with `upstream_tip=` that commit and sends a bundle cut against it (against the sent commits alone when the checkout lacks that commit). Its answer carries `outcome` (`already_running`, `rebuilding` with `previous_commit` when the pod was up on another commit (the commit the serving pod runs, whatever a failed attempt since wrote), or `starting`), before anything is rebuilt. A receiver or handout port another process holds on the host is refused `port_busy` before a job starts (and a job that still loses the race to bind it writes `failed` with `port_busy`, which `start` answers at once; any other `failed` before it listens is `job_not_started` naming its code, and the last read of the 30 s wait follows its last pause). A launch refused for certain (`job_not_started`) puts back the state the name had before that `start`; the gateway picks another port and tries again, at most three times. It prints one `KCHP-RESULT <json>` line, cut to 22,000 characters (logs lose their oldest lines). A read's answer crosses its forward instead: an API answer fails `answer_too_large` past 24,000 characters of its reply (`API_ANSWER_CHARS`), the answer job lives `ANSWER_WORK_SECS` (150 s) past its connection for the read to finish, and the gateway waits `host_pod_transport.ANSWER_REPLY_SECS` (180 s) for the reply after it connected |
| `host_pod_job_env.py` | Shipped beside the job and imported by it, stdlib only: where each tool is, and the small reads the job's driver choice makes (`launcher_python`, the Python a `kirocrew` launcher runs; `linger_now`; `project_hash` and `read_mark`, a bootstrap's install mark). A script's `PATH` is the fixed non-login one (`~/.local/bin:/usr/local/bin:/usr/bin:/bin`), and a per-user version manager often puts a newer Python or Node.js on the login `PATH` alone, so the job also reads the user's login shell's `PATH` (`$SHELL -l -c`, standard input the null device, a session of its own, 10 s) and looks for each tool on both, the fixed one first (`which_all`): `kirocrew`, the bootstrap's Python, `git`, `npm` and Node.js (the first of `NODE_MIN`, the gateway's `MIN_NODE_VERSION` 22.12.0, or later, else the newest; its folder leads the `PATH` the job's children get). The preflight reads the login `PATH` afresh and keeps it in `~/kirocrew-host-pods/login-path.json`; every later verb reads that file and starts no shell, and a job hands it to the jobs it starts (`KCHP_LOGIN_PATH`). Every command the job runs keeps all of its standard output and only the newest `ERR_KEEP` (1 MiB) of its standard error (`run_bounded`) |
| `host_pod_job_stop.py` | Shipped beside the job and imported by it: what a detached job leaves in its process group and how a stop and the job's own exit end it (`stop_group`, `left_over`, `end_own_group`, by the job's mark), the pod's answer-job lock and stop (`answers_lock`, `answer_units`), a `down`'s bounded removal (`remove`), the stop of a pod a killed `pod up` started (`roll_back`), and the `down` verb's teardown (`down_pod`). It takes the job module as its first argument |
| `host_pod_job_probe.py` | Shipped beside the job and imported by it: the `probe` verb, the attach preflight's one read of a host (platform, tools and where each came from, the runner and pod driver, egress, free disk). It takes the job module as its first argument and reads every helper from it at call time |
| `host_pod_job_token.py` | Shipped beside the job and imported by it: `handout`, `answer` and `serve`, which hand the pod's token or a read's answer to the one connection that proves the secret, over the forward only (below), and `receive_upstream`, which takes the bundle stream that comes the other way. It takes the job module as its first argument and reads every helper from it at call time; the job module keeps `handout`, `answer` and `serve` as its verbs |
| `host_pod_job_up.py` | Shipped beside the job and imported by it: the pod driver and its `pod up` (`able`, `choose_driver`, `bootstrap`, `up_pod`), the installed `kirocrew` when it has every option, verb and runner the job needs, else the sent checkout's own install, with the one fallback from an installed driver that fails for a missing option or runner, and on an attached host the wait for the pods' key first. It takes the job module as its first argument and reads every helper from it at call time; the job keeps a wrapper of each name |
| `host_pod_transport.py` | `run_verb` (the script through the lane's `run`, the answer parsed; `HostPodError` for the job's own refusal, `TransportFailed` for none, which is also what an answer past `OUTPUT_KEPT` gets, `TransportTimedOut` past core's time), `open_forward` (a free `127.0.0.1` port picked by core, accepted only when the lane's forward reports that port and is alive), `open_browser_forward` (the forward `pod_open` hands a browser: a link relay, `host_pod_link_relay.LinkRelay`, listening at the pod's own port on `127.0.0.1` and `[::1]`, since the pod accepts its link's name `pod_link_origin` there alone, refused when either is taken here, in front of an `open_forward` on a free port, passing on only a connection whose first request head carries exactly one `Host` equal to the link's name and closing any other before a byte goes upstream, `BrowserForward`), `send_bundle` (over such a forward, 30 seconds to connect and the rest of the 240-second budget for the write, tried again until it passes), `fetch_token` (sends the one-time secret to the handout over such a forward and reads the token back, waiting `TOKEN_REPLY_SECS` (90) for it, past the host's `TOKEN_MINT_SECS` (60) for the mint; a mint the host refused comes back as a `{"ok": false, "code"}` line and raises `HostPodError` at once), `fetch_answer` (the same exchange for an `answer`: the secret, then the read's `{arg, path}`, then one JSON line of at most `ANSWER_BYTES` back), `close_forward` (never raises) and `bounded` |
| `host_pod_link_relay.py` | `LinkRelay`: the listeners at the pod's own port (`listen`: `SO_REUSEADDR` on POSIX, so the next open binds the port again while connections it ended are in `TIME_WAIT`, `SO_EXCLUSIVEADDRUSE` where it exists, `IPV6_V6ONLY` on `[::1]`), each connection's first request head read within `HEAD_SECS` (10 s) and `HEAD_BYTES` (16 KiB), passed on to the lane's forward with every byte after it in both directions only when it carries exactly one `Host` (`request_host`) equal, ignoring case, to the link's name (on port 80 also without `:80`); a `GET` of the armed hand-over target (`hand_over`, `?kc_open=<random>`) is answered by the relay itself with a `303` to the pod's sign-in URL and goes nowhere upstream; `admitted_name` asks the pod once, before the relay is made, whether it serves the tagged name (an older pod's `403 Host header not allowed` gives the untagged one); any other is closed before a byte goes upstream. `close` ends the listeners and every connection it carries |
| `ec2_pod_transport.py` | `Ec2PodTransport(instance_id, profile, region)`: `run` is `ssm.run_command`, reading the result every `POLL_SECS` (1 s) rather than the default 3 s, `timed_out` when Run Command reports `TimedOut`, and sent with `--timeout-seconds` (`ssm.run_command`'s `start_within`) of the call's wait less `START_MARGIN_SECS` (30 s), at least 30: SSM drops a command not started by then, so no verb (a `down` above all) runs after the gateway stopped waiting for it, and one that started has 30 s to take the pod's lock before the gateway gives up; `forward` is `ssm.open_port_forward`, ready only once the plugin printed the port open and the child runs (`Ec2PodForward`: `alive` while the child runs, `close` kills it) |

A fetch that fails is `fetch_failed`; when git's output says why, the detail starts
`cannot reach <host>` (no route, no name, a refused or timed-out connection) or `not
allowed <host>` (authentication, permission, a repository not found) (`fetch_reason`). A
host with no egress to its upstream fails this way; there is no offline mode.

What AWS keeps: the parameters and the output of each Run Command in the account's
command history. The parameters hold the job's source, the pod name, the commit id, the
receiver and handout ports, the bundle's size and SHA-256, the SHA-256 of a one-time
secret, the upstream's URL (which carries no credential by the rules above) and default
branch and an API path; the output holds the job's answer.
Neither holds a token, a secret or a byte of the bundle.

The pod's sign-in token for `pod_open` crosses a forward only. The gateway makes a
one-time secret and starts the host's handout (`handout <name> <port> <sha256 of the
secret>`), a user unit `kchp-<name>.token` that listens on `127.0.0.1:<port>` for 90
seconds. To the one connection that sends a line whose SHA-256 is the digest it was
started with (a constant-time compare) it mints the token (`kirocrew pod token <name>
--ttl 2h`), writes it back and exits; any other connection gets nothing. The gateway
sends the secret and reads the token over its own short forward to that port
(`fetch_token`). The dashboard tokens minted over SSM (`connect.mint_token` and the
Instances SSM mint) take the same shape through `ssm_handout.py`.

### Attached hosts

The attach lane (`ssh_attach`, `cloud/attach_engine.py`) is core's own and needs no code from
an edition: `hosts_sdk.offered_lanes` adds `ATTACH_REMOTE_PROVISIONER` on every POSIX gateway
whatever `remote_provisioners` provider is composed. Its hosts are machines the owner already
has, which the owner attaches for one app by typing an ssh destination; nothing is launched
or billed. The record is a `LaunchJob` with `provider_id="ssh_attach"`, `launched_by` the app,
`profile` the destination, `label` the owner's or else `<remote user>@<host>[:<port>]`,
`status=done`, no region, size, instance or lifetime, and
`LaunchJob.attach` holding the port, the time, the remote user, the acknowledgement and the
last preflight. Attached hosts count against `app_hosts.max_attached_per_app` (default 3,
counted under the launch lock), never against `max_live_per_app`; the lifetime sweep skips
them (no `expires_at`), and the owner's launch list (`GET /api/cloud/launch`) leaves them
out. `ctx.hosts.launch` on the lane refuses `attach_only`.

`ssh_pod_transport.py` is its `PodTransport`, reusing the Instances ssh code
(`instances/validation.validate_ssh_host`, `instances/token_mint`'s spawn env, group leader
and `popen_one_shot_ssh`, the tunnel manager's `_build_ssh_tunnel_argv`):

| Call | argv and behaviour |
|---|---|
| `run` | `ssh -T -o BatchMode=yes -o RequestTTY=no -o ConnectTimeout=60 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ForwardAgent=no -o ForwardX11=no -o PermitLocalCommand=no -o ClearAllForwardings=yes -o LogLevel=ERROR -o ControlMaster=auto -o ControlPath=<data home>/ssh-attach/%C -o ControlPersist=60 [-p N] -- <destination> 'exec sh -s'`, the script on stdin, prefixed `KCHP_SUDO=no`. A command-line option beats the owner's configuration, so a configured `RequestTTY yes` never reaches it. The socket folder (`ssh_pod_transport.CONTROL_LEAF`, mode 0700) is masked in every agent sandbox and fenced from file tools (`sandbox_leaves._CREW_HIDDEN_LEAVES`, precreated, and `security._CREW_SECRET_LEAVES`), never the agent-visible `run` folder: a connect to the socket runs commands on the attached machine as its SSH user. `ControlPath=none` when the socket path would be 87 bytes or more (macOS allows 104, and ssh binds a master at the path plus 17 characters). Exit 255 with no result line is named from stderr; a wedged shared connection is ended (`-O exit`) and the run made once without it; past its time the leader's group is killed (`timed_out`). The leader of a shared run signals its group after ssh exits only on exit 255 (`token_mint.under_group_leader(shared=True)`), so the proxy command the shared connection keeps is not ended with its first client | <!-- wokeignore:rule=master -->
| `forward` | `_build_ssh_tunnel_argv(destination, local, remote, compression=False)` (loopback `-N -L`, `ControlPath=none`) plus the same no-forwarding options, `-p` and `--`; ready when the local port answers while the child runs |
| `read_config` | `ssh -G [-p N] -- <destination>`, connecting to nothing: `user`, `hostname`, `port`, `host_key_checked` (false for `stricthostkeychecking no`/`off`/`accept-new` or a `/dev/null` known hosts file) and `via_proxy` |

The ssh child gets the gateway's own `PATH` with the one widening rule every ssh and `aws`
child shares (`token_mint.ssh_spawn_argv_env`: trusted install folders appended), and then,
for this lane's ssh children only (`ssh_pod_transport._spawn`), the folders of the owner's
login `PATH` appended after it (`cloud/owner_login_path.py`: the owner's login shell
printing its `PATH` once a process, no terminal, its own session, 10 s). Appending never
changes which program a name that already resolves runs; it only lets a per-user
ProxyCommand helper be found. A login folder that is one of the install folders the trust
check left off (`deploy/engine.untrusted_aws_bin_dirs`: not approved, or holding a refused
tool), by its own name or through a link, is not appended. No other child of the gateway gets those
folders. A proxy
command whose helper is on neither fails `proxy_tool_missing`, and the sentence names the
helper from the shell's or ssh's stderr (`missing_command`, also on the preflight as
`missing_command`) and says to give the proxy command its full path.

Host keys are the owner's known hosts and checking settings as they are: no argv adds an
option that weakens them, and a lax configuration is reported, not refused. The destination
passes `validate_ssh_host`, comes after `--` and is one argv element.

`apps/hosts_attach.py` creates the record (`create`, refusing `already_attached`,
`attached_for_another_app` (the same address, `user@host` and port as typed, host without
case, or the same SSH account `ssh -G` resolved, user, hostname without case and port,
stands attached for this app or another: pods on one account share its pods folder and
their names, so another alias of that account is refused; another alias of one machine
that resolves to another account is another address), `attach_limit_reached`, and
`launch_record_unreadable` while a launch record cannot be read) and detaches it
(`detach`): it closes forwards, cancels the pods' key deliveries to the host, takes the
pods' key off it when it may hold one (`host_pods_key.remove_on`, see below), and runs
`down` for each recorded pod (an unreachable host stops the attempts), and once more at the
end for a pod whose `down` the host refused: one that ran out of its time waiting for the
shared clone's lock, which another pod's fetch can hold for minutes, has stopped the pod. With `clean`, it runs `host_pod_scripts.CLEAN_SCRIPT` only when every
pod stopped. The script deletes only the pod unit files `UNIT_FILES` names (the template
and the pod CLI's own drop-in, a drop-in folder only once empty, so the owner's overrides
stay), then `~/kirocrew-host-pods`; it refuses a symlink or any other non-folder there and answers `clean_failed` (not
cleaned) when any removal fails. When every pod stopped and no clean succeeded (none asked, or
one that failed or gave no answer), it removes the folder's claim file (`RELEASE_SCRIPT`), so
the next attachment can claim the folder. A clean whose answer was given up may still run
there, so the script reads the claim file again right before it takes the folder and answers
`clean_refused` when the folder is not this attachment's any more. Then it ends the shared
connection and marks the record
removed. A pod it could not stop is named in `pods_left`, and `left_behind` gives the
command that stops it there: the host job's own `down` from the newest
`~/kirocrew-host-pods/job-*` folder that holds the job (`hosts_attach.recover_down`; a host the
detach could not reach may never have received this gateway's job version), run with the
Python the job wrote beside itself on its first run (`host_pod_job_probe.note_python`), else
`python3`, not a bare
`kirocrew pod down`, which reaches the machine user's ordinary pods. It never deletes,
stops or changes the machine; the answer's `left_behind` says what stays. A host on which
nothing was ever made (no preflight the host job answered or whose answer was lost after
sending, `attach.folder_made`, and no pod or sent commit on the record) reads "Nothing was
made on the host: this product never reached it." instead of the folder sentence, and runs
no clean. Every refusal the host job answers counts as answered (`reached: true`) except
`no_tools` and `no_python`, which the script gives before it makes the folder.
`ctx.hosts.remove` on an attached host is detach without clean. One detach runs per host
(`hosts_attach.detaching`): a second caller gets the first one's answer; one that begins
once another has ended (the record is gone or removed when it is marked) does nothing more
and says so (`ALREADY_DETACHED`), and the sweep
(`expire_hosts`) passes that host by. The second caller's wish to clean counts until the detach decides whether it cleans; after that it is refused `host_not_ready`. A detach waits `UP_SETTLE_SECS` for an `up` or `down`
that was let through before it, and for a check of the machine (`check_and_record`, the
attach's first one included, which may still be making the pods folder) that runs; when one outlasts that, it is refused `pod_busy`, stops
nothing and keeps the record. The ask stays on the record, so no new `up` is let in and the
sweep, which passes the host by while such an `up` or `down` runs, detaches it later. An app's uninstall asks the same for every machine attached
for it (`ask_to_detach`, from `routes_uninstall._run_uninstall`):
it reaches no machine, puts `UNINSTALLED` behind the app's name on the record, so an app
installed later under that name does not get the machine, and answers a warning for each
that names the pods and what stays there. The CLI's own uninstall, which no gateway answered,
only tells (`write=False`): beside a gateway its write could lose a pod's name from the record. What was not asked for is found by the
sweep: before each pass `ask_for_gone_apps` does the same, under the app's lifecycle lock, for
every attached host whose app is gone. It stops pods on the owner's machine, so gone has to be
known (`app_is_gone`): the apps folder can be read, the app has no install record and no update of it
runs or was cut off, on two passes `GONE_SECS` apart. An app whose lifecycle lock is held is left for a later pass. The record
of an attached host names the install it was made for (`attach.install`, from `crew_api_grant.install_of`: a hash of the app's gateway secret, which an update keeps, a new install does not, and no sandbox can write).
One that names another install than the app has now is not the app's (`AppHostsSDK._mine`), and the next pass asks for it. While the current install cannot be read, the app does not get the host, nothing is detached and an attach is refused `install_unreadable`: a built-in with neither a backend process nor a loopback MCP server has no secret, also after its adoption. A built-in whose copy left the package
has a record until its registry copy replaces it, so it is never gone. An attach holds the app's lifecycle lock from its look at the app to the
record, and asks once more under the launch lock that the same install is there, so one that ends after the uninstall is refused `unknown_app` (400) and an app installed under the same name in between gets nothing, also when the command line installed it. When a detach that the sweep runs, or one of an uninstalled app's machine, leaves a pod it could not stop, the bell names the pod and the command that stops it, and the pods' key when that may still be there (`_tell_of_what_stays`). A disable and an update ask nothing, and
neither does the adoption of a built-in by its registry copy, which is no uninstall. Until the
sweep is through, a new attach of that machine is refused `still_detaching`. An `up` reads the record again right before each `start`
(`host_pods_sdk._record`, which also puts the name on it) and sends none once the host was asked to go. A `start` on an attached host whose `~/kirocrew-host-pods` is gone (a clean took it, and the script arrived late) is refused `host_folder_gone` before the script makes the folder again.

**Nothing outside the folder.** The attach lane's transport exports `KCHP_CONFINE=1` and
`KCHP_SUDO=no`, and `systemd_run` passes them by name (`host_pod_job_env.unit_controls`, with
`PATH` and the login's `KCHP_LOGIN_PATH`) into the transient unit, whose environment is
otherwise the user manager's, so a job started as a unit is confined as a detached one is.
Every `kirocrew pod` verb the job runs there, the bootstrap's `venv` and `pip` too, gets
`host_pod_job_env.confined`'s environment: `KIROCREW_HOME`, `KIROCREW_POD_ROOT`,
`KIROCREW_POD_ENV_DIR`
(`<folder>/crew/pods`), the four
`XDG_*` folders, `npm_config_cache` and `PIP_CACHE_DIR` inside `~/kirocrew-host-pods/`, and
`HOME` itself (`~/kirocrew-host-pods/home`) unless the pod runs as a systemd unit; any
`KIRO_API_KEY` or `POD_KIRO_API_KEY` the job inherited is dropped. That `KIROCREW_HOME`
also reaches the pod's service definition (`pod.config.environment_vars` pins an override
other than the default home), so the boot's own data-home work and audit rows stay in the
folder. The job's own `git`,
`systemctl`, `loginctl` and `journalctl` keep the user's environment, so a fetch uses the
user's own git config and credentials. The one exception is a user unit, used only where
lingering is already on: the pod CLI's unit prefix there is `kchp-pod`
(`KIROCREW_POD_UNIT_PREFIX`), so its template `~/.config/systemd/user/kchp-pod@.service`
and each pod's `kchp-pod@<name>.service.d/` are ours alone, and the cleaning detach removes
them with the folder.

**Can it run pods.** Every host view carries `can_run_pods`: the lane carries pods and, on
an attached host, the last preflight passed (`ok`). An `up` on an attached host whose last
preflight did not pass (a driver `none`, an old git, no Node.js, too little disk, or a host
that was never reached) is refused `host_cannot_run_pods` with the preflight's `missing`
sentences before anything is built or sent; the owner fixes the host and presses Check.

**Sign-in.** A pod on an attached host never reads the machine's own sign-in: its product
home is inside the folder and an inherited key is dropped (above). A launched host's pods
read that host's own Kiro Crew, which its launch set up. On an attached host the pod signs
in only with the Kiro API key saved for pods, carried by `apps/host_pods_key.py`, and only
when all three hold at the `up`: pods sign in with that key (`pods.sign_in` is `api_key`
and a key is saved), the owner acknowledged the key sentence for that host
(`attach.key_acknowledged`, below), and the host is attached.

- **The two sentences.** `attach_engine.ATTACH_NOTICE`: "A pod there runs as {user} and
  can read and change that user's files." While pods sign in with the key,
  `ATTACH_KEY_NOTICE` instead: "A pod there runs as {user}, can read and change that
  user's files, and receives the pods' Kiro API key." The attach route's
  `not_acknowledged` answer, the owner action's card (`request_kinds._line_attach`, with
  the mode as the fact `key`) and `providers()` (`attach.key_notice`) use the same words.
  Each has a stable id, `attach_notice` and `attach_key_notice` (`ATTACH_NOTICE_ID`,
  `ATTACH_KEY_NOTICE_ID`): every answer that carries `notice` (the English sentence) also
  carries `notice_id` and `notice_params` (`{"user"}`), `providers()` carries `notice_id`
  and `key_notice_id`, and the owner action card's facts carry `notice_id`. Core has no
  catalogue for owner-facing text, so a page renders the sentence in the owner's language
  from its own catalogue under that id (the dashboard's is
  `components.changeCards.owner_action_notice.<id>`, which the `owner.action` card shows).
- **The acknowledgment.** An attach records `key_acknowledged: true` only while pods sign
  in with the key, when its `notice_id` argument is that sentence's id (the words are never
  compared, so the sentence may be shown in any language; a wrong or missing id does not
  count), and when its
  question was answered for the owner (`Actor.answered_for_this`: the owner on a page, a
  card or a channel, or the chat's approval mode, as the standing approval-mode rule lets
  a live YOLO and an owner-set Trust answer every confirm; never a standing grant or a
  question-free read). A host attached otherwise gets it from `host.check` with
  `acknowledged: true` (page route and owner action; as an action it is a `high` approval
  whose card carries the sentence, `RequestKind.asks`, so a mode answers it where
  `grant_answers.owner_action_answered_by` says and the audit row reads
  `via=mode:<mode>`): without the sentence's id it answers 400 `not_acknowledged` with
  `notice`, `notice_id` and `notice_params`; while pods do not use the key it is refused 409 `pod_key_not_used`; for any
  other answer 403 `owner_must_read`. An app token, a page that is not the owner's own
  session and a turn the decider does not answer never reach it.
  A plain check never sets it. The key goes to the attached host over the lane's own
  transport, as every pod verb does, with the owner's proxy and host-key settings.
- **The hand-over.** The `up` starts the host job with `start`'s eleventh argument `key`.
  Once the pod driver is chosen and before `kirocrew pod up`, the job waits in the phase
  `key_wait` (`host_pod_job_key.wait`, at most 90 s, `PHASE_SECS["key_wait"]`): the
  driver's own Python (the installed launcher's, or the bootstrap venv's; it has
  `cryptography`) runs `host_pod_key.py receive`, which keeps the private half in
  `pods/NAME/key.private` (0600), and `status` answers `key_run` (32 hex) and `key_public`.
  The gateway's delivery task (`host_pods_key.start_delivery`, reading the verb
  `key_status` every 10 s, which answers the phase and those two and nothing of the pod's
  error or log, restarted by an app's `status` that sees `key_wait`) checks the three again, seals
  `api_key_seal.pod_pack` (the pod key alone, no engine key, bound to that run, that pod and
  that public key) and sends it with the verb `key NAME RUN`, whose pack is the script's
  heredoc, the job's standard input, never an argument. Under the host-wide `key.lock` the
  job refuses `key_not_waiting` unless this pod waits in that run, its worker still runs
  and the wait is within its deadline; `host_pod_key.py open`
  deletes the private half first (and refuses `key_not_waiting` when it cannot), opens the pack, refuses `key_pack_refused` for another
  run, pod or key, and writes `POD_KIRO_API_KEY` into `<folder>/crew/.env` and
  `pods.sign_in: api_key` into `<folder>/crew/config.json` (0600, no symlink, the
  `KIROCREW_HOME` the pod CLI reads). A replay finds no private half. A wait nobody
  answers ends `key_wait_timed_out`; a host that is not attached `key_not_confined`; no
  usable Python, or a helper that times out or cannot start, `key_python_unusable`: in each
  the pod goes up signed out. The key files
  (`host_pod_job_key.py`, `api_key_seal.py`, `host_pod_key.py`) travel only in the attach
  lane's scripts (`SshPodTransport.job_files`), so a launched host's script is unchanged.
- **Signed out otherwise.** `host` changes nothing in a pod boot's environment, and a pod
  run as a `systemd --user` unit (lingering on) boots with the user manager's environment:
  the machine user's real `HOME` and any `KIRO_API_KEY` that manager holds; an `api_key`
  pod with no key saved falls back to `host`. So every `pod up` on an attached host passes
  `--sign-in` (`host_pod_job_key.up_sign_in`): `api-key` only when this pod's wait
  delivered a key that is still saved, else `none`, with the key lock held shared across
  the call. Deliveries share this lock with boots and serialize their file writes with a
  separate lock. Wait cleanup joins any in-flight delivery before expiring its state.
  An installed driver whose `pod up` lacks `--sign-in` is not used there (the
  bootstrap is), and a commit sent without `src/kiro_crew/pod/sign_in.py`
  (`host_pod_job_up.SIGN_IN_MODULE`), whose boot would not apply the option, is refused
  `driver_unsupported` before its `pod up`. On macOS each `pod up` gets
  `KIROCREW_POD_BIN` set to the driver it chose, and each `restart` the pod's own driver
  (`pod_bin`), so the plist boots that driver and not a
  `kirocrew` found on `PATH`. `test/test_host_pod_attached_sign_in_floor.py` boots both runners
  against a machine user with a key of their own, with no key ever carried and after a
  removal.
- **What the app reads.** The `up` answer carries `key_delivered: false` and
  `sign_in_code`/`sign_in_note`: `pod_key_pending` when the key goes, `pod_key_not_carried`
  when pods do not use it (or the pod was already running without it, whose note, `KEY_NOT_CARRIED_RUNNING_NOTE`,
  says the pod and its sign-in were left as they were),
  `pod_key_not_acknowledged` with a note that names `host.check` with
  `acknowledged: true`. `status` on an attached host carries `key_delivered` (`true` while
  this pod's wait delivered the key, or its last boot in phase `up` recorded `api_key`, and
  the host still holds it, `key_saved`: the rule its
  `pod up` follows; a key withdrawn since reads signed out once the pod boots again, and
  until then, on a `status` and on a same-commit `up` that left the pod running, a pod in
  phase `up` whose last boot recorded `api_key` (`pod.sign_in`, a record the removal does
  not change) reads `key_delivered: true` with `pod_key_held_until_restart`, also when a
  rebuild that has not replaced it yet blanked its delivery history (`key_state`); a pod in
  phase `up` whose last boot recorded another sign-in reads signed out even while another
  pod's delivery put the key back on the host; a pod in phase `up` whose boot recorded no
  sign-in mode reads `key_delivered: true` with `pod_key_boot_unrecorded` when its wait
  received the key, never the plain signed-in note), `sign_in_code`, `sign_in_note` and, when it
  did not arrive,
  `key_error` (`key_wait_timed_out`, `key_pack_refused`, ...). The host view's `attach` carries
  `key_acknowledged`, `key_delivered`, `key_remove_pending` and `key_remove_error`, so the
  owner's `GET /api/hosts/attached` list shows them too.
- **Removal.** A pod sign-in change that leaves no key to send (a mode other than
  `api_key`, the key removed) is never refused for the hosts: once saved, and before
  another choice can be saved, `host_pods_key.mark_for_removal` marks every attached host
  that may hold the key `key_remove_pending`, and `remove_marked` runs the verb
  `key_remove` on them at once (the line goes, an
  `api_key` mode goes back to `host`, every pod of the job records `SIGN_IN='none'` in
  its env file before the key is deleted, so it boots again signed out, every pod's earlier
  delivery ends `key_removed`, so a key another pod receives later signs none of them in,
  and every waiting private half goes; one that cannot be deleted fails the removal). A pod of the attached host's registry (`runtime_boot.ATTACHED_UNIT_PREFIX`)
  whose boot read `api_key` before that write and finds no key starts signed out too
  (`runtime_boot._boot_sign_in`), never with a key the service manager's environment carries. Removal also updates existing records in the detached CLI's former
  default registry inside the folder. If an older live pod's registry cannot be identified,
  removal stays pending until the operator stops that pod in its original registry. The answer names
  them in `attached_hosts: {removed, pending}`, with `unreadable` for a launch record that
  could not be read. A host it cannot reach keeps the mark and
  its last error (`key_remove_error`); the removal runs first on its next pod verb or
  check. Both `up` and `restart` refuse `pod_key_remove_failed` while removal fails.
  The sender records the possible holder before its final key read, and a digest of the
  key it sends (`key_sent_fps`) before it sends it; every record write is synced to disk
  first. A host owes the removal while its record holds the mark, while the saved mode is
  not `api_key`, or while it may hold a key other than the one an `up` sends now, so a key
  changed by any writer (the command line, `.env` by hand, a gateway stop between a save
  and its marks) is taken off at the next contact. A mode that cannot be read (a config
  file that does not parse, a discarded `pods` section) is no withdrawal: the removal
  waits with `MODE_UNREADABLE_NOTE`. One lock per host orders its deliveries and removals,
  and a removal that waited reads the record again and runs only while one is still owed,
  so it never takes off a key delivered after its obligation was met. Switching back to key
  mode and a new key (`pod_sign_in.set_key`) withdraw the key the hosts may hold: the hosts
  are marked before the save, a refused save takes back the marks it made, and either is
  refused `launch_record_unreadable` with nothing written while a launch record cannot be
  read; the key is taken off them once it is saved, so the next `up` delivers the key
  again and no pod boots with the old one. An actor that is not the machine owner gets
  only the counts, never the ids, as those can name other apps' hosts.
  Every detach runs removal before anything else, and once more after it stopped the pods
  when the first one failed, because a build that still runs can hold the key's lock; when that fails too the answer says `key_left: true` and its
  `left_behind` names `~/kirocrew-host-pods/crew/.env`, unless a clean took that folder,
  which the record then says as a removal would. A removal whose outcome the record could
  not keep answers `record_unreadable`. Deliveries, removals and a detach's
  `down` and clean go through the lane's own transport, like every other call to the host.
  A pod already running keeps the key it booted with until it stops. One removal of a host
  runs at a time (`host_pods_key.remove_on`); once a detach marked the host, only the
  detach's own runs there, so no removal reaches the host after the detach drained it. A
  preflight that finds a key in the host pods folder records `key_found`, so a withdrawal
  and the detach take it off whichever attachment, under whichever address, left it.
- **Never seen.** The key is in no script, ssh argument, job argument or file the job
  writes beyond those two, no audit row (`hosts.pod.key`, `hosts.pod.key_remove` name the
  job, the pod and the outcome), no log and no answer
  (`test/test_host_pod_attached_key.py`).

**Preflight and the pod driver.** An attach and the owner's Check run one script, the host
job's `probe` verb (`hosts_attach.preflight`, at most 120 s; a call to the host like a pod
verb), and read its answer into
`{ok, code, platform, arch, systemd, linger, runner, pod_runner, kirocrew, driver,
driver_reason, python, git, node, free_gib, egress, tool_paths, missing, warnings,
checked_at}` (`read_preflight`); `tool_paths` says for `git`, `node`, `npm`, `kirocrew`
and `python` (the bootstrap's) which `PATH` each came from: `non_login`, `login` (the login
`PATH` alone) or `""` (not found). Each lack is one sentence in `missing`: a platform other than Linux
or macOS, git older than 2.25, no driver, no Node.js 22.12.0 or newer with npm (a pod builds its
dashboard; the sentence names the version found), under 5 GiB free; a script answer of `no_tools` or `no_python`, an ssh failure
(its code) and a Windows host (`platform_unsupported`, read from a failed `exec sh -s`) read
`ok: false` with one sentence. No egress to the public repository is a warning: each up
checks its own upstream. The driver is decided on the host by capability, never by version
(`host_pod_job.choose_driver`): the installed `kirocrew` is used only when `pod up --help`
lists every option the job passes (`--checkout`, `--provision`, `--json`, `--no-token`),
`pod --help` lists every verb it runs, and its own interpreter (from its `#!` line, else a
`python3` beside it) finds the module of the runner this host needs (`kiro_crew.pod.unit`
for systemd, `.launchd` on macOS, `.detached` otherwise). An installed `kirocrew` that
cannot start (its interpreter gone) reads as no version and as a lack, so the choice goes
on. Otherwise the driver is
`bootstrap`: the sent checkout installs itself into its worktree's own `.venv` with a
Python 3.12 or newer found on the host that can import `ensurepip` and `venv`
(`python -m venv`, then `pip install -e`), refused `driver_unsupported` when the commit
sent has no module for that runner; and `none` when there is no such Python, or on a Linux host booted
with systemd whose job chose to run detached (no lingering, and no
`KIROCREW_POD_BACKEND=detached` asking for it): the pod CLI there runs a pod as a
user unit, which stops with the last session, so that host reads `none` and its sentence
says to turn lingering on. On macOS, before either driver is chosen, the job runs
`launchctl print gui/<uid>`: a pod runs in that user's `gui/<uid>` launchd domain, which
exists only while the user is logged in to the desktop, so when it fails the host reads
`none` and its sentence names the user who must be logged in
(`host_pod_job_up.gui_domain_missing`), and the probe says so as `desktop_session: false`, so the preflight's one sentence is to log in to the desktop, with that reason, never to install anything. A sent checkout carries every runner (`CHECKOUT_RUNNERS`), so a
Linux host without systemd needs only the Python. A rebuild reuses the `.venv` only while
the commit's `pyproject.toml` and `setup.cfg`, where the dependencies are declared, hash to
the value recorded in `.venv/.kirocrew-installed`; otherwise it removes that mark before
the venv changes and runs
`pip install -e` again, writing the mark only once the install succeeds, so a new commit
never boots on the old one's dependencies and a failed install is never reused. The
job's environment carries `KIROCREW_NODE_BIN_DIR`, the folder of the Node.js the preflight
read (`host_pod_job.env`), so the provisioner builds with that one and not an older one a version manager keeps
under `~`. An installed driver whose `pod up` fails naming a missing option
or runner (`INCAPABLE_RE`) is replaced by the bootstrap once, and the pod's state records
`driver`, `driver_reason` and `driver_bin`, which every later verb of that pod uses
(`pod_bin`). The attach lane's scripts run with `KCHP_SUDO=no`: the job never runs `sudo`,
uses a systemd unit only when `Linger=yes` already, and the detached runner otherwise. The
pod follows its job: when the job runs detached, every `kirocrew pod` verb it runs gets
`KIROCREW_POD_BACKEND=detached`, so the pod CLI never picks a user unit on a host booted
with systemd whose user manager stops with the last session.

**Owner routes** (`dashboard/handlers_hosts_attach.py`). No path ends in a host id:

| Route | Body | Answer |
|---|---|---|
| `POST /api/hosts/attached` | `{app, destination, port?, label?, acknowledged, notice_id?, page_app?, remote_user?, hostname?}` | 201 `{job_id, host, preflight, remote_user, notice, notice_id, notice_params, key_acknowledged}` |
| `GET /api/hosts/attached` | none | `{hosts, unreadable}`: every standing attached host, each with its `app`, and the ids of launch records that cannot be read (a per-host call on one is refused 409 `launch_record_unreadable`) |
| `POST /api/hosts/attached/{id}/check` | `{app, acknowledged?, notice_id?, page_app?}` | `{host, preflight}`: the preflight again (a pending removal of the pods' key first, `key_remove_error` when it failed); with `acknowledged: true` and the key sentence's id as `notice_id`, `key_acknowledged` too |
| `POST /api/hosts/attached/{id}/detach` | `{app, clean?, page_app?}` | `hosts_attach.detach`'s answer |

Every route is the owner's own dashboard session only: an app token is refused
`app_token`, a teammate `owner_only` (the `hosts.attach` row of `teammate_rules.OWNER_RULES`). The
generic launch routes keep the record from a teammate too: the attach lane is in
`handlers_cloud._TEAMMATE_HIDDEN_LANES`, so `GET /api/cloud/launch/{id}` and every other
per-job route answer a teammate 403 `owner_only`. A page
reaches them through three `permissions.api` entries (`PAGE_ENTRIES`):
`=/api/hosts/attached`, `/api/hosts/attached/*/check` and `/api/hosts/attached/*/detach`,
which reach these routes and no other route the gateway registers. An attach reads
`ssh -G` first and, without `acknowledged: true`, refuses `not_acknowledged` with
`remote_user` and `notice` (`ATTACH_NOTICE`: the pod runs as that user and can read and
change their files; `ATTACH_KEY_NOTICE` while pods sign in with the key saved for them,
see **Sign-in**), with its stable id (`attach_notice` or `attach_key_notice`) as
`notice_id` and its `notice_params` (`{"user"}`), so the page shows that one line (in the
owner's language, from its own catalogue under the id; core has no catalogue for
owner-facing text, and the dashboard's is `components.changeCards.owner_action_notice.<id>`,
which the `owner.action` card shows) before the owner confirms, and sends the id back as
`notice_id` for the key to count. A confirmation that sends back the `remote_user` and
`hostname` it showed (the owner action card's always does) is refused `not_acknowledged`
again, with the new account, when `ssh -G` resolves another by then. `providers()`'s `attach` carries `notice_id` and
`key_notice_id`, and the owner action card's facts carry the id. Other
refusals: 400 `invalid_destination`, `invalid_port`, `unknown_app`, `ssh_config_unreadable`,
`unknown_provider` (the attach lane is not among `hosts_sdk.offered_lanes`, as on Windows,
checked before `ssh -G`, and before an owner action card is shown; `host_pods_sdk.lane_pod_parts`
reads no pods for a lane `hosts_sdk.runs_here` refuses);
403 `target_not_granted` (the app's `hosts` grant, `hosts_sdk.grant_refusal`); 409
`attach_limit_reached`, `already_attached`, `attached_for_another_app`, `still_detaching`, and for a detach
`pod_busy` (an `up` or `down` outlasted its wait; the host stays attached); 404 `unknown_host`; 403 `not_this_app` when the
host is attached for an app other than the body's `app`. The gateway cannot tell an approved
page from the owner's Settings (both are the owner's session), so `not_this_app` is an
in-page guardrail, not a boundary: the audit row records the app the host is for and the
`page_app` the caller claimed. Audit operations: `hosts.attach`, `hosts.attach_list`,
`hosts.attach_check`, `hosts.detach`; a `hosts.attach` row names the destination's host part
and its port (`port=<n>`, or `port=config` when the owner's ssh configuration picks it).

From a chat, an app's agent tool asks for the same actions as owner actions
(`host.attach`, `host.check`, `host.detach`, `host.forget`, `host.sign_in_code`): core
runs the routes' own functions (`owner_actions.kinds_hosts`) once the owner said yes on a
card, on the channel or through a standing grant, and the audit rows carry the actor's
`via= session= app= tool=` words. A tool may ask for another app's host with `for_app`
when its app holds the approved `=/api/hosts/attached` entry.
[owner-actions](owner-actions.md) is the contract.

IAM: nothing new. The launcher policy (`iam.py`) already grants `ssm:SendCommand` with
`AWS-RunShellScript`, `ssm:StartSession` with `AWS-StartPortForwardingSession` on managed
instances, and `ssm:GetCommandInvocation`; the instance clones from public GitHub over the
egress the template gives it.

## The Lightsail lane

`aws_lightsail` (`cloud/lightsail_engine.py`) makes an app's pod host on one Amazon
Lightsail Linux instance in the owner's account. It is always listed
(`LIGHTSAIL_REMOTE_PROVISIONER`: `pod_transport` `("run", "forward")`, `billed_to_owner`,
short label "Lightsail", `billing` `("instance", "run_command", "session")`, `size_shapes`);
no Set-up renderer claims its kind. The worker passes the job's `launched_by` to preflight;
an empty value refuses the owner's own launch (`lightsail_apps_only`), because the host runs no gateway. It adds no App Kit level: its row
is the EC2 row with its own id, kind, labels, sizes and the two optional facts below.

**Ports.** Lightsail opens TCP 22 and 80 to every address on a new instance, and refuses
`PutInstancePublicPorts` while the instance is `pending` ("You cannot change the ports of an
instance while it is in transition."); `CreateInstances` takes no ports. So the ports are open
for a short window after the create, up to about a minute (10 to 40 seconds on a real
machine). The engine tries the close about every 2 seconds from the accepted create (a 1 s
sleep after each refused call, which takes about a second itself), at most 120 s (else the
launch fails and its rollback deletes the instance), reads the rules back after each
accepted close until none is left (an accepted change is not proof it took effect), writes the
measured window, which ends at the accepted close and not at the read, to the
launch's `lane_state` (`ports_open_secs`) and shows it on the provision step. The create time
is a wall-clock timestamp so a reboot counts toward the window. Each worker uses a monotonic
deadline for the time left. Without a saved wall-clock timestamp it still closes the ports
and reports the window as unknown. The user data's
first lines stop and mask the ssh service; ssh on 22 would take only the account's own
Lightsail key, and the lane runs nothing on 80. In a test in December 2026, nothing answered
on either port during the window (four TCP probes, no banner and no refusal). From the close
on, every firewall rule is gone and the host has no open port; its Systems Manager agent
registers through a one-time hybrid activation (`ssm_hybrid.py`: registration limit 1, an
hour to live, tags `kirocrew:managed`, `kirocrew:launch` and `kirocrew:lane=aws_lightsail`,
which Systems Manager copies onto the node). The pod transport is the EC2 lane's (`Ec2PodTransport`: Run Command under
`sudo -u ec2-user -i`, Session Manager forwards) with a status period added
(`LightsailPodTransport`).

**Launch phases**, each with its deadline: preflight (the local Session Manager plugin,
which every pod forward needs: `session_manager_plugin_missing`; credentials only:
`iam.reachability_check(service_reads=False)`, since this policy grants no EC2 or
CloudFormation read; the Region's zones, the `amazon_linux_2023` blueprint, the node
role checked against the printed documents: `node_role_missing`, `node_role_mismatch`);
activation; create (the user data by a 0600 file in the masked staging directory, never an
argument); close ports (above); running (300 s); online (600 s; the read filters on the
activation id alone, because the service refuses a tag filter next to any other: "Cannot mix
tag or inventory filter with any other filter"); identity (three checks: the node's own row
names this launch's activation, the activation registered exactly one node, and the EC2
instance id the node reads from its metadata service equals the one in the instance's support
code: `host_identity_mismatch`); install (one Run Command that starts the install once and
waits up to 1,500 s for the host's state line: `host_install_failed`; the owner sees "about 10
minutes"). A failure before requesting any resource created nothing, and so does an
activation create refused the same way (`AccessDeniedException`, ...); a timed-out or failed
one does not, so the rollback still looks for it. A refused instance create
(`AccessDeniedException`, `InvalidInputException`, ...) also counts as creating nothing once
the instance is confirmed absent and its activation is deleted. A timed-out create does not. A deadline that passes is `phase_timed_out`; a size with no bundle
is `size_not_offered`; a Region without Lightsail is `lightsail_not_offered` (such a Region
has no Lightsail endpoint, so the Region list is then read from `us-east-1`). The install's
Run Command wait counts the time each read takes, and a cancel stops it between reads.

**A gateway restart.** The launch job hands the engine a `LaneState` over the job's
`lane_state` (`launch_job_model.LaneState`; a `put` syncs the file and its directory before
returning). Before creating an activation it checks that the instance name is free. If the name
is occupied or the lookup fails, it creates nothing and clears the unverified name so rollback
cannot delete that instance. The engine writes down the AWS account the profile reaches
(`account`), the activation id, the wall-clock start of the create (`create_started_at`,
before the call), the instance's ARN (`instance_arn`, read after the first port-close try, so a slow read never delays the close, and read
again for up to `CREATE_SETTLE_SECS` when the create's answer is lost; an instance whose
`createdAt` is not within `CREATE_SLACK_SECS` of that start is another one and is refused),
the port window, then the proven node and its EC2
id BEFORE it deletes the activation, and `installed` at the end. `resume_provision` never
creates, and it takes the job's cancel as `provision` does; with no recorded activation id the launch stopped before its create, so an instance
under the name is not this launch's: it raises "never created" before touching its ports or
writing down its ARN, and the rollback keeps it. An instance whose ARN differs from the
recorded one is a replacement (`host_identity_mismatch`): its ports are not touched. With a proven node it reads that node by id (`Key=InstanceIds`), waits for it to be
Online within the same bound, and goes on with the install, which the host starts only once
(`lightsail_install.run_script` starts it only from `registering` or `prepared`, or from an
`installing` whose unit is not running, after a host reboot; a wait that sees the unit end
without a final state reports `failed: install stopped`). After `installed` is written down a
resume sends no install and uploads no source. A proven
node that is gone fails the launch (`host_node_gone`) and its rollback removes the instance.
A restart after the create, the port close, the node coming online, the proof, the
activation's deletion, during the install or after it ends in `done`
(`test_cloud_lightsail_engine.py`).

**The product on the host.** The host takes it the way the EC2 lane does (`ec2.deploy`): a
gateway that runs from a checkout ships its own source (`source.upload_source`, here under the
key `lightsail/<node role id>:<managed node id>/<tag>/kirocrew-src.tar.gz`) once the node is
proven, the host reads it with its node role's credentials (root's shared credentials, which
the agent writes; the run user's would be the provider's own instance role), and the object is
deleted when the install ends, every stored version and delete marker of its key too, so a
bucket the owner put versioning on keeps no copy. The job records the key before uploading; a refused delete fails
the step and leaves the key for removal to retry. A released gateway installs its own release tag from the public
repository. So the host speaks the gateway's sign-in hand-over and `api_key` sign-in works on
a development build as on a release. The user data only prepares the host (swap, packages, the
AWS CLI, Node.js from the EC2 template's pins).

**Sizes** (`lightsail_sizes.py`, and the descriptor's `size_shapes`): the shared keys map to
x86_64 IPv4 bundles: `light` and `light-x86` to `xlarge_3_0` (4 vCPU, 16 GB, about $0.113 an
hour), `balanced*` to `2xlarge_3_0`, `power*` to `4xlarge_3_0`. The lane row offers each
bundle once, under the first of its keys the owner allows, with `shapes` (`machine`, `vcpu`,
`memory_gb`) beside it.

**Removal** first checks that the profile still reaches the recorded `account` (or the
account in `instance_arn`); another account removes nothing (`host_account_changed`). It then
reads the instance. If one exists and the job has a proven EC2 instance id,
its support code must match that id or removal stops without deleting anything. Without a
proven id (a rollback before the identity phase), its ARN must match the recorded
`instance_arn`; without either, its `createdAt` must match `create_started_at`, and a create
Lightsail does not list yet is looked for until `CREATE_SETTLE_SECS` after that start; with
none recorded, the instance is kept and removal says so (`host_cleanup_failed`). An instance
with an add-on the owner turned on (automatic snapshots) is kept too (`host_add_ons_kept`),
because deleting it deletes those snapshots. Removal deletes
an existing instance (`--force-delete-add-ons`), revokes its activation by the recorded
`activation_id` (by name and launch tag only when no id was recorded), deregisters the
recorded `node` and the nodes registered through that activation (never by tag), and retries
any pending source delete. Each of those steps runs even when an earlier one failed. It
confirms only after those deletes succeed and the
instance, nodes and activation are absent. The
lane makes no static IP, snapshot, key pair or add-on, and never stops an instance, so nothing
of a removed host still bills. A host whose removal failed carries `may_remain` on its view:
`lightsail_instance`, `region`, `managed_node` and `delete_by_hand` (the Lightsail console
instance to delete, the Fleet Manager node to deregister, any activation or source object
left, and what the launch recorded to match first), so the Forget confirm names what
may still cost money. After a `host_identity_mismatch` the name belongs to an instance removal
kept on purpose, so `delete_by_hand` says to keep it and lists what the launch recorded (the
Lightsail resource id from `instance_arn`, the EC2 instance id, the managed node, the
activation, the source object; never the account id, which an app may not see) to match
before deleting anything; `managed_node` falls back to the recorded `node`.

**Security notes.**
- The tag grant: a tagged `CreateInstances` is also authorized as `lightsail:TagResource`, so
  the launcher policy grants it with the request tag `kirocrew:managed=true` and only the
  lane's two tag keys. Lightsail has no condition key that tells a create from a later tag
  call, so `DenyTagOfAnExistingInstance` denies `lightsail:TagResource` on
  `arn:aws:lightsail:*:*:Instance/??*`, a resource with two or more characters after the
  slash. Its premise was observed on the service in December 2026, not documented: the
  create-time check names the literal `Instance/*`, and a later tag call names the instance's
  generated id. So the grant is usable at create only, and its holder cannot put
  `kirocrew:managed` on an instance the lane did not make (or re-tag one it did) to bring it
  under the tag-gated delete and port change. If the service ever names the new instance at
  create, the launch fails closed: it is refused with an explicit deny on
  `lightsail:TagResource` and nothing is created. The owner then reads that a Deny statement
  refused it, in the service's words, not a request to grant what they hold
  (`aws.grant_remedy`, used by every "grant" remedy in the package).
- The provider's metadata service gives local processes on the host, the pods' user included,
  credentials of a role in the provider's own account, with no access to the owner's account.
  Root's credentials are the node role's: the agent's calls and the read of its own source
  object, nothing else.

**Cost notes.** Run Command and Session Manager on a hybrid node bill per call. A launch is
three Run Commands (identity, install, the connect check) and no session, plus two for an
`api_key` sign-in, plus one for each gateway restart during the install (the resumed install
Run Command only waits for the running one). One `up` of a commit the upstream lacks is one Run Command and one session;
one Open is two of each, and the open link's one session carries every request; each status
read that reaches the host is one Run Command and one session (one more Run Command each time the host's handout port is taken, `port_busy`), status reads of one pod that overlap share one read, so one hour of a page polling a
running pod's status is one Run Command and one session per 600 s (six of each), and a read
the status period answers uses neither (`test_host_pod_status_cache.py`). Any State Manager association in the owner's account that
targets all managed nodes also runs on this host, and each run on a hybrid node is billed. The
status period: `ctx.hosts.pod(..., "status")` reuses a host's last answer for as long as the
lane's transport says (`status_cache_secs(answer)`: 30 s while the host's job runs, 600 s once
it ended; at most 900 s on any lane), kept on the gateway's state
(`apps/host_pods_status_cache.py`) and dropped by `up`, `restart` and `down`. A lane whose
transport says nothing (EC2, an attached host) reads the host on every call. The bundles are
burstable and a new one starts with almost no credit, so the first-boot install runs on the
baseline: the 1,500 s bound holds a measured 587 s install.

**IAM** (`iam_lightsail.py`, printed by `kirocrew cloud iam-policy --lane aws_lightsail`):
its own launcher policy, and the node role `kirocrew-lightsail-node` (trust: Systems Manager
for this account; one inline policy with the agent's calls and `s3:GetObject` on
`kirocrew-src-<account>-*/lightsail/${aws:userid}/*`) that the owner makes once.
Both node documents use the saved launch profile and Region unless the CLI flags override them.
Preflight accepts a single action, resource or service principal as a string or a one-item list. Lightsail
scopes mutation by tag only; its reads, `ssm:CreateActivation`, `ssm:DeleteActivation` and
`ssm:DescribeActivations` take no resource type. `DenyNodeTagging` denies the activation's
tagging grant on every resource `ssm:AddTagsToResource` takes otherwise (`SSM_TAGGABLE_ARNS`:
Systems Manager's own, EC2 instances, ECS tasks), so it marks no node as the lane's. The node
role sits at the root path, the one the printed policy reads; preflight says so when it
cannot read the role, and its fix names the launch's `--profile`, `--region` and account.
A statement's `Sid` is a label, so preflight ignores it when it compares the documents. `SsmOnManagedNodes` (Run Command, Session
Manager and deregistration) requires `kirocrew:lane=aws_lightsail` beside
`kirocrew:managed=true`, a tag only this lane's activations set (`SsmActivation` requires it),
so another lane's hybrid nodes stay out. The launcher puts and deletes source objects
only under `kirocrew-src-*/lightsail/` (`SourceObjects`), so it cannot replace another lane's
archive, and opens a Session Manager data channel only on the caller's own session
(`SsmOwnDataChannel`: `ssmmessages:OpenDataChannel`, and `ssm:ResumeSession` for a forward
whose connection dropped, on `session/*` where
`ssm:resourceTag/aws:ssmmessages:session-id` is `${aws:userid}`). Both launcher policies carry the same
`DenyStartSessionOutsideTheLane` (`iam.START_SESSION_TARGETS`), so an owner who attaches one,
the other or both gets the same document fence.

## Where launch state lives

Two files, two owners. `cloud.json` is the OPERATOR's: they hand-write the `fargate` block
into it, and the product only reads it. `cloud_launch_state.json` is the PRODUCT's: the
launch path writes the profile, region and tag it decided, and nothing hand-edits it.

| | `cloud.json` | `cloud_launch_state.json` |
|---|---|---|
| written by | the operator | the launch path only |
| read for | the `fargate` block; the legacy pointer | profile, region, `last_tag` |
| product writer | none | `LaunchState.record` / `clear_tag` |
| sealed against agent writes | yes, defence in depth | yes: its tag selects a `destroy` target |
| an aliased name | refused where a launch consumes the block | refused where a command consumes the tag |
| lock | none: no product writer | one, serialising the launch write against `destroy`'s clear; a lock that cannot be taken RAISES rather than writing unlocked, and each writer's caller answers that `OSError` |

They were one file, and every collision followed from that. A post-deploy write into a file a
person may have left mid-edit has to choose between overwriting their bytes and refusing.
Refusing lands after the deploy is billed and before sign-in, so the command aborts over a
pointer; overwriting loses the block. Splitting the owners removes the choice.

**A stack the record does not name is offered, never chosen.** With no usable saved launch,
`cloud launch` lists the `kirocrew-<tag>` stacks (`ec2.list_stacks`) and offers one only
when it is neither failed nor in progress and a live instance carries `kirocrew:managed=true`
and `kirocrew:instance=<tag>` (`ec2.live_instance_tags`, one `describe-instances` call
however many stacks there are). Every other stack is named as not offered, with the
`cloud status --tag` for the Region and profile searched, since it may still bill or be this
machine's own interrupted launch. The menu's default is "Create a new installation", and
`--yes` keeps none: nothing yet tells this machine's stack whose record was lost from another
person's, and keeping one writes it into the record `destroy` acts on.

**`cloud launch` still re-attaches on an existing install.** Its pointer is in `cloud.json`,
so `LaunchState.load()` falls back to those fields when the record holds none. The fallback is
read-only -- migrating by writing would reintroduce the write being removed, and it would
write on a READ, so any `cloud` subcommand would touch the operator's file. Once a launch has
written the record, the record wins, so a stale pointer in `cloud.json` (which nothing clears
now) cannot outrank the launch that actually happened, and a tag `destroy` cleared stays
cleared.

**A write failure does not fail the command.** `wizard._record_launch` swallows `OSError`,
warns, and names the `--tag`, `--region` and `--profile` to pass. A new launch writes right
before provisioning, after the prior pointer is cleared, and a resume after it has reattached:
aborting the first would stop a first launch, which has no pointer to clear, on a full disk or
a mount without lock support, and the deploy, sign-in, the tunnel and the closing instructions
all matter more to the operator than a pointer -- and those flags reach the stack without it.

## Security model

- **The Fargate lane is internal-only, and that is a claim the operator makes.**
  The crew container is sandboxed-only and Fargate cannot be sandboxed: kiro-cli
  sandboxes the model subprocess in an unprivileged user namespace, Fargate's default
  seccomp profile denies one, and no task-definition field supplies it (no
  `privileged`, no `dockerSecurityOptions`, `linuxParameters` admits only
  `CAP_SYS_PTRACE`). Measured on a real task, which exited 1 at the sandbox check with
  every step before it succeeding. `cloud.json`'s `fargate.internal_only` is where the
  operator states that this lane runs their OWN crews and that they bear the risk of
  what those crews read; the launcher derives `SMC_INTERNAL_ONLY` from it, and with that
  set the container starts with the model subprocess unsandboxed.
  What claiming it ACCEPTS: that subprocess auto-approves every tool it calls and can
  reach the model credential in the crew's vault. Reachability, not residency, is the
  operative property — the backend answers the engine's token request from that vault so
  the backend's uid must be able to decrypt it, and the worker is a child of the backend
  under that same uid (measured: a uid-1000 process reads and decrypts it directly). So
  moving the credential out of the worker's environment does not close it.
  The accepted exposure is NOT limited to a prompt an outsider types, and the setting
  must not be read that way. An internal crew consumes untrusted CONTENT as a matter of
  course — tool output, fetched web pages, connector and API payloads, repository and
  ticket text — any of which can carry an injection, and all of which reach the
  unsandboxed worker regardless of who sent the prompt. With the flag on, a worker
  injected through any of those routes can read the vault. What the operator accepts is
  that whole exposure on their own crews, where the credential at risk and the account
  it belongs to are theirs. It is a judgement about who bears the risk, not a claim that
  injection cannot happen.
  The setting names the BOUNDARY and not the consequence, deliberately: an operator
  cannot ask for "allow unsandboxed", only state whose crews these are. Absent means
  not claimed, so a lane that says nothing keeps refusing, and no other lane and no
  local host is affected. It is not the multi-tenant answer — a user namespace is the
  real containment, and a Firecracker-based runtime is the answer for external or
  shared callers.
- **No stored credentials.** `cloud.json` holds profile name + region + tag, plus
  the `fargate` block's placement and its secret **names and ARNs** -- identifiers,
  never values. The task's execution role fetches each secret's value from Secrets
  Manager before the container starts. A name is carried beside its ARN because an
  ARN alone cannot say where the secret's name ends: the service appends a
  six-character suffix and nothing marks the boundary. The `aws` CLI resolves AWS
  credentials via its own provider chain. Env-var-only
  credentials are unsupported (the sandbox scrubs `AWS_SECRET*`/`AWS_SESSION*`);
  `env_credentials_hint()` detects that and prints an actionable message. The
  preflight also returns `env_credentials`, set when the check fails without a
  profile and those variables are present, and the dashboard's credentials row
  then says it in the reader's language with the CLI's own error folded behind
  Details under it.
- **The credential recipient is confirmed at launch.** `cloud.json` is dangerous
  only because of what it decides: `fargate.image` chooses the container a launch
  runs, and the task's execution role delivers the model credential into it. So the
  launch path resolves that recipient and requires the operator to have confirmed
  it. `FargateConfig.credential_recipient()` renders the pair that decides it --
  the digest-pinned image and the ARN of the secret carrying the credential -- and
  `POST /api/cloud/launch` carries the operator's confirmation as
  `confirm_recipient`. `FargateLaunchEngine.provision` resolves the recipient from
  the spec it is about to launch, compares it, and refuses an empty or differing
  value before `RegisterTaskDefinition` and before `RunTask`, naming both values.
  A rewritten block therefore produces a **refused launch the operator sees**
  rather than a silent substitution. The confirmation does not come from the file
  and is not persisted, so nothing here depends on a filesystem property; one
  renderer serves both sides, so the shown value and the launched value cannot be
  spelled differently. A launch job resumed after a gateway restart carries no
  confirmation and is refused, because persisting one would put the answer on disk
  beside the file it is meant to be independent of.
- **Nothing in the product writes `cloud.json`.** The launch path's own profile,
  region and tag live in `cloud_launch_state.json` (`launch_state.py`), so there is
  no post-deploy write into the operator's file: nothing to refuse, nothing to
  clobber, and no cross-process lock to hold. `config.py` exposes no writer at all,
  which is asserted on the module rather than on one path -- no function in it calls
  a writing primitive.
- **`cloud.json` is also sealed against agent writes**, as defence in depth rather
  than as the property the design rests on. It is in
  `security.paths._WRITE_PROTECTED_HOME_PATHS`: readable, because the gateway reads
  it on every request to build the provisioner list, but not writable through an
  agent's file-edit tool. Nothing in the product writes it, so no product writer
  needs exempting from that gate. Known limitation, scoped separately: the crew-home
  leaf-seal mechanism this entry uses is per-leaf and shared by every governance
  leaf, so strengthening it is a change to all of them rather than to this one.
- **The launch record is sealed too**, on all three layers `cloud.json` uses: the
  file-write gate, the OS read-only seal, and absent-file pre-creation so the seal
  has a file to bind to. Its reason is its own rather than inherited -- the tag in it
  is what `cloud destroy` resolves when no `--tag` is given, so a writable copy lets
  an agent choose which stack a `destroy --yes` deletes. Moving the tag out of
  `cloud.json` moved that power with it, so sealing the record is what finishes the
  move rather than one more door. It is NOT in the strict no-alias list: that list is
  walked where a spawn is prepared, so a leaf in it refuses every sandboxed spawn on a
  host whose files legitimately carry a second name. The record's own alias refusal
  sits at its consume seam instead, in the bullet below.
- **A write to the record can only ever leave "no target", never "the wrong target".** The two
  halves are opposites deliberately. BEFORE provisioning a new stack, the pointer to the
  PREVIOUS one is cleared and a failure ABORTS the launch (`wizard._clear_prior_pointer`) --
  nothing is created and nothing bills, so an abort is free. The new tag's write comes next,
  still before provisioning, and like every later write it only WARNS (`wizard._record_launch`,
  and `destroy`'s own `clear_tag`) -- losing the pointer costs passing the `--tag`, `--region`
  and `--profile` the warning names, while failing would stop the launch over a file. Without
  the first half the second is destructive rather than lossy: a failed write of the new tag
  would leave the record naming the old stack while the new one is what exists, and a later
  `destroy` with no `--tag` would delete the old one. A DECLINED clear
  aborts the launch too when a different tag is saved: declining means another launch recorded
  its own stack, so provisioning would make that stack's tag the saved one. The decision uses
  the tag the compare saw (`LaunchState.try_clear_tag`, inside the same lock hold), not the
  bool, because a decline also happens when no pointer is saved at all -- which is the state
  the clear exists to reach and is safe to launch from.
- **An aliased launch record is refused where a command CONSUMES its tag**, in
  `LaunchState.load` (`sandbox.require_unaliased_launch_state`). All three seal layers
  name a PATH, and a symlink at the name or a second hardlink to the inode is reachable
  by a name none of them covers -- so a write through it puts any tag in the record and
  `cloud destroy --yes` deletes the stack it names, with `cloud launch` re-attaching to
  it as the same substitution one step quieter. **The legacy fallback is guarded too**: when
  the record holds nothing, `load` reads `cloud.json`'s fields, and that file is then the
  source of the tag, so `require_unaliased_cloud_config` runs before it is read. Its own
  launch-seam guard (`defaults.engine_for`) never runs on a teardown, and the empty record
  the sandbox pre-creates is the default state, so without that call the same hole stayed
  open through the old file. The refusal takes the path being read
  rather than deriving it, so the file checked and the file consumed cannot differ. It
  is a named refusal, not an escaping exception: `handle_cloud` catches it for the whole
  dispatch table and prints the file, the shape and one command that clears it. That command
  is rendered for the operator's own platform by `sandbox._delete_file_command` -- `rm` with
  POSIX quoting, or `del "<path>"` on Windows, which is a `cmd` builtin and a PowerShell alias
  where `rm` is neither and POSIX single quotes are not quoting characters. The platform is a
  PARAMETER, not only a read of `IS_WINDOWS`, so both renderings are testable from one host.
  `clear_tag` deliberately uses the unguarded read -- it runs after `destroy` has already
  deleted the stack, and a refusal there would abort a command whose irreversible work is done.
- **An aliased governance leaf WARNS on the spawn path, on every platform.**
  `_materialize_sealable_ceilings` runs from `namespace_argv` on every Linux
  sandboxed spawn, so a refusal there refuses all of the host's agent work -- chat,
  cron, subagents -- whenever a leaf carries a second name, which is what stow,
  chezmoi and `rsync --link-dest` leave behind. The strict refusal for `cloud.json`
  lives where a launch consumes the file instead
  (`require_unaliased_cloud_config`, called from the provisioner seam), so the alias
  costs one lane's launch rather than the box. The sealed directory leaves keep
  the strict DIRECTORY rule.
- **An aliased `cloud.json` is refused where a launch CONSUMES it**, in
  `DefaultRemoteProvisionerProvider.engine_for`, and only warned about on the
  universal spawn path (`sandbox._warn_aliased_strict_leaves`). Refusing on the spawn
  path failed every sandboxed spawn on the host -- chat turns, cron jobs, subagents --
  when the file carried a second name, which is what stow, chezmoi and
  `rsync --link-dest` leave behind. The exposure is one lane's launch, so that is what
  the refusal costs.
- **Injection closed in depth.** tag/region/profile/CIDR/repo/ref/run_as are
  charset-validated (`validation.FieldSpec`) before reaching argv; `ec2.validate_profile()` aliases `deploy.profiles.PROFILE_SPEC`, which admits `+` in IAM Identity Center-derived profile names while excluding option-shaped names, so valid profile names remain usable without weakening argv validation; **and** the
  template mirrors those charsets as `AllowedPattern`s so a direct
  `aws cloudformation deploy` can't inject shell metacharacters into the root
  UserData. SSM remote scripts are base64-wrapped so `AWS-RunShellScript` can't
  mangle them. `${!tail_ctx}` in the template is a `!Sub` literal escape, not a
  bug (guarded by a test).
- **IMDSv2 enforced** on the instance (`HttpTokens: required`, hop limit 1):
  KiroCrew runs a prompt-injectable agent, so an SSRF/injection that reaches the
  metadata endpoint must not read the instance role's STS credentials via IMDSv1.
- **No unverified remote scripts in bootstrap.** Node.js comes from the AL2023
  `dnf` repo when that meets the `NODE_MIN` floor (22.12.0, the build's
  compatibility floor). Otherwise the bootstrap installs a pinned official
  nodejs.org tarball (`NODE_V`, currently v22.24.0) over pinned TLS and checks
  its per-arch SHA-256 before extracting it as root. `NODE_V` tracks the newest
  security release of the 22.x line, because host vulnerability scanners flag
  an older patch release (for example v22.12.0) as an outdated Node.js. The
  weekly `.github/workflows/kas-node-watch.yml` keeps one issue open while
  nodejs.org lists a newer 22.x release than `NODE_V`; a person moves the pin
  and both sums, after the release's `SHASUMS256.txt.asc` verifies against the
  Node release keys. The box installs no kiro-cli: `install.sh` downloads Kiro
  Crew's own KAS engine, the release `acp/kas_pin.py` pins, from
  `kas.crew.kiro.dev` and checks its manifest against the pin's SHA-256, and
  the bootstrap then runs `kirocrew kas install` itself so a failed download
  fails the WaitCondition instead of handing over a box whose chats all error.
  That host sits outside every `*.amazonaws.com` service namespace, so no AWS
  service endpoint's private DNS zone (Amazon Q's owns
  `q.<region>.amazonaws.com`) can answer NXDOMAIN for it, and the launch's
  private-zone preflight (`ec2._BOOTSTRAP_DOWNLOAD_HOSTS`) checks it.
- **One session Deny for every lane.** `DenyStartSessionOutsideTheLane` denies
  `ssm:StartSession` on everything except `iam.START_SESSION_TARGETS`: the
  port-forward document and each session lane's target (an EC2 instance, a crew's
  Fargate task, a hybrid-activated node). IAM applies a Deny from every policy on a
  principal, so each lane's policy builds the statement from that one tuple, and a
  lane's target is listed in the EC2 policy even where only another lane's policy
  grants the session. No statement names a session ARN: neither `StartSession` nor
  `SendCommand` authorizes one.
- **Least-privilege, tag-/prefix-scoped IAM.** The RCE-adjacent SSM verbs
  (`ssm:StartSession` / `ssm:SendCommand` on instances) and the EC2 destructive
  verbs (`DeleteSecurityGroup` / `RevokeSecurityGroup{Ingress,Egress}` / `DeleteTags`)
  require `kirocrew:managed=true`; CloudFormation stack mutation/delete is scoped
  to `stack/kirocrew-*/*`, and the change-set verbs (which `aws cloudformation
  deploy` authorizes on the **changeSet ARN**, not just the stack ARN) are a
  separate statement scoped to both `changeSet/kirocrew-*/*` and
  `stack/kirocrew-*/*` (scoping to `stack/*` alone would deny the launch under
  the generated policy); only enumerate/`GetTemplateSummary` stay on `*`.
  `iam:PassRole` is scoped to `/kirocrew-ec2/kirocrew-ec2-*`; S3 is scoped to `kirocrew-src-*`.
  EC2 reads are one `ec2:Describe*` on `*`: CloudFormation's EC2 handlers call many Describe actions and none take resource-level scoping. The trade is a broader read of the account's EC2 metadata, with no added write. The reads that return secrets are denied explicitly: `DenyForeignUserData` blocks `DescribeInstanceAttribute` on any instance not tagged `kirocrew:managed=true`, and `DenySecretReads` blocks `DescribeLaunchTemplateVersions`, `DescribeSpot*Requests`, `DescribeTags` and `DescribeVpnConnections`. `DescribeInstances` stays allowed: the CLI and CloudFormation need it. `test/test_cloud_iam_cfn_schema.py` checks every permission the public CloudFormation schemas list for the template's resource types against the printed policy.
  Command-history
  read is minimal: `ssm:GetCommandInvocation` (needed to poll `send-command`
  results) is granted but `ssm:ListCommandInvocations` is NOT, so a leaked
  launcher credential can't blindly enumerate the command output that carries the
  minted dashboard token.
- **Create verbs require the managed request-tag (per-resource-ARN split).**
  `ec2:RunInstances` and `ec2:CreateSecurityGroup` require
  `aws:RequestTag/kirocrew:managed=true`, so a leaked launcher credential can't
  create untagged instances/SGs that sit outside the tag-gated
  Stop/Terminate/Delete/Authorize statements. Because these calls authorize
  **per-resource** across ARNs that don't carry the tag (RunInstances also creates
  an untagged volume + ENI and references an existing image/subnet/SG; this
  template's `TagSpecifications` tag only the instance), a blanket request-tag
  403s the launch — so the condition is split by ARN: `RunInstances` requires the
  tag on `instance/*` only (`Ec2RunInstancesTaggedInstance`) with the
  volume/ENI/referenced ARNs granted unconditioned
  (`Ec2RunInstancesSupportingResources`), and `CreateSecurityGroup` requires it on
  the new `security-group/*` (`Ec2CreateSecurityGroupTagged`) with the referenced
  `vpc/*` unconditioned. Proven with a least-privilege assumed-role `run-instances
  --dry-run` (tagged instance ALLOWED incl. the template-shaped call, untagged
  DENIED; tagged SG ALLOWED, untagged DENIED).
- **Escalation primitives constrained + immutable, pre-created permissions
  boundary.** `ec2:CreateTags` is gated by an `ec2:CreateAction` condition
  (`RunInstances`/`CreateSecurityGroup`) so it can only tag at creation — a holder
  can't tag an *existing* resource `kirocrew:managed=true` to pull it under the
  tag-gated Stop/Terminate/Delete statements. `iam:AttachRolePolicy`/`DetachRolePolicy`
  are pinned by `iam:PolicyARN` to exactly `AmazonSSMManagedInstanceCore`. The
  `PutRolePolicy` escalation is closed by a **required permissions boundary** that
  is now **shared, content-fixed, and immutable** — closing the earlier
  self-authorship gap:
  - The boundary is a **single** managed policy named `kirocrew-ec2-boundary`
    (NO per-`StackTag` suffix), created **once** by launcher CODE
    (`source.ensure_instance_boundary`, via the `aws.run_aws` chokepoint) —
    **not** per-launch CloudFormation. It is create-if-not-exists (tolerates
    `EntityAlreadyExists`) and NEVER re-versioned. Its content = the exact
    `AmazonSSMManagedInstanceCore` action set + `s3:GetObject` on
    `kirocrew-src-<account>-*/*` (region-agnostic — IAM is global; the
    whole-prefix read is safe because a boundary only *caps*, and the role's
    INLINE `SourceObjectRead` policy still pins the actual read to the single
    derived object).
  - The template no longer creates the boundary; the `InstanceRole` references it
    by a FIXED ARN via a new `PermissionsBoundaryArn` parameter (AllowedPattern
    `^arn:aws:iam::[0-9]{12}:policy/kirocrew-ec2-boundary$`), which the launcher
    fills with `arn:aws:iam::<account>:policy/kirocrew-ec2-boundary`.
  - The launcher policy grants only `iam:CreatePolicy` + `iam:GetPolicy` +
    `iam:GetPolicyVersion` on that **exact** ARN
    (`IamInstanceBoundaryCreateOnce`) — and NO
    `CreatePolicyVersion`/`DeletePolicyVersion`/`DeletePolicy`. This is the crux:
    `CreatePolicy` on a fixed name fails `EntityAlreadyExists` once the boundary
    exists, and with no version/delete verb a **leaked launcher credential cannot
    make an existing boundary permissive**. So the ceiling holds not just against
    the prompt-injectable on-box agent but against a leaked *launcher* credential.
  - `iam:CreateRole` remains gated on `ArnLike iam:PermissionsBoundary ==
    arn:…:policy/kirocrew-ec2-boundary` (`ArnLike`, NOT `StringEquals` — the
    latter would deny CreateRole under the generated policy; verified with the
    IAM policy simulator). `PutRolePolicy` is a separate role-ARN-scoped statement
    — a boundary set at CreateRole can't be removed by it.
  - **Residual (first-write race), tracked in as-built:** the very first
    `CreatePolicy` could be run by an attacker holding the launcher policy BEFORE
    the legitimate first launch, seeding a permissive boundary at that name. That
    is materially smaller than the old "author an arbitrary boundary at any time"
    hole. Operators who want it gone entirely run `kirocrew cloud iam-boundary`
    once as an admin, then remove the `iam:CreatePolicy` action from the
    `IamInstanceBoundaryCreateOnce` statement in the applied launcher policy — the
    launcher then only *references* the ARN. Keep the statement itself and its two
    read verbs: `_ensure_boundary` reads the boundary on EVERY launch to verify its
    content before reuse, so a launcher that cannot read it cannot launch at all,
    whatever order the calls are made in. The agent-shell deny-list also blocks
    `aws iam create-policy`/`create-policy-version`.
  - **`kirocrew cloud iam-boundary` creates all three boundaries the statement
    names**, in order: `kirocrew-ec2-boundary` (the instance ceiling above),
    `kirocrew-crew-boundary` (the Fargate task-role ceiling: the four
    `ssmmessages` channel actions, `iam.crew_boundary_policy_document`) and
    `kirocrew-crew-exec-boundary` (the Fargate execution-role ceiling: the crew
    secret read, two log-stream writes and four ECR reads,
    `iam.crew_exec_boundary_policy_document`). The documents are the content-fixed
    ones in `cloud/iam.py`; the step adds no permission of its own. Each goes
    through the same `_ensure_boundary` sequence a launch uses, so a re-run is a
    no-op for a boundary whose content matches, and a boundary that has drifted
    from its document is refused, never re-versioned or overwritten. The refusal
    says in plain words that a policy of that name exists with other contents and
    is not used, and that once the operator or their AWS admin deletes it a retry
    creates it again or names the admin step that does; it never offers this step
    alone as the fix, because a re-run meets the same refusal. The three
    are attempted independently, so one refusal still reports the other two; the
    step exits non-zero when any is not ready and then tells the operator to keep
    `iam:CreatePolicy` in that statement of the applied launcher policy (the one
    `kirocrew cloud iam-policy` prints), because the one statement covers all
    three names and removing the action while a boundary is missing leaves no
    principal allowed to create it. A launch whose `create-policy` is denied names
    this admin step at the head of its error, ahead of AWS's own text.
  - **Opt-in KMS for encrypted Session Manager (`launch --ssm-kms-key <key-arn>`).**
    An org that pins a KMS key in its Session Manager preferences needs the
    on-box SSM agent to call `kms:Decrypt` on the session data key, and the
    default boundary caps it away. The default boundary is NOT widened. With the
    flag, and only then, the launch uses a second content-fixed boundary,
    `kirocrew-ec2-kms-boundary` (`iam.kms_boundary_policy_document`): the default
    document plus one statement allowing `kms:Decrypt` on `arn:aws:kms:*:*:key/*`
    only when the encryption context carries both `aws:ssm:SessionId` and
    `aws:ssm:TargetId`. The agent calls KMS directly with the instance role, so
    there is no `kms:ViaService` to scope on; the encryption context is what
    marks a Session Manager key, and it keeps out Parameter Store SecureStrings
    and every other service's ciphertext. The boundary names no key because it is
    shared and never re-versioned. The grant is a separate conditional
    `AWS::IAM::RolePolicy` (`SsmSessionKmsPolicy`, on the template's
    `SsmKmsKeyArn` parameter): `kms:Decrypt` on exactly the passed key ARN, with
    `aws:ssm:TargetId` equal to the stack's own instance and a session id present.
    The CLI and the template's `AllowedPattern` accept one full `arn:aws` key ARN
    only (no alias, wildcard, bare id, other service or other partition).
  - **The launcher never creates the KMS boundary.** An admin does, once, with
    `kirocrew cloud iam-boundary --ssm-kms`. A launcher-held `iam:CreatePolicy`
    on that name would leave it claimable forever in every account that never
    opts in: a leaked launcher credential could author a permissive policy there
    and create a role capped by it, since `CreateRole` accepts the name. So the
    launcher policy gets only `iam:GetPolicy` / `iam:GetPolicyVersion` on it
    (`IamKmsBoundaryRead`), and `source.ensure_instance_kms_boundary` runs the
    same `_ensure_boundary` verify-before-reuse sequence with creation turned off:
    an absent boundary is refused with the admin step named. `CreateRole`'s
    condition lists exactly the two boundary names; the launcher still gets no
    `kms:*`, no `CreatePolicyVersion` and no `Put`/`DeleteRolePermissionsBoundary`.
    Without the flag the deploy argv, the default boundary document and the role
    are unchanged, and no launch names or reads the KMS boundary. The key is fixed
    at creation, like `--ami`: an existing stack refuses it under `--yes`. Using
    the flag needs the current launcher policy (`kirocrew cloud iam-policy`); an
    older applied policy still launches without it. The SSM status reads and
    `sts:GetCallerIdentity` share `CloudFormationAndResourceDiscovery` (same
    Effect, `*`, no Condition, so one statement grants exactly what two would),
    which keeps the policy under the 6,144-char cap.
  - **Edition host policies (the `cloud_instance_policy` seam).** An
    organization can require a host agent (monitoring, inventory, patching) on
    every EC2 instance, with its permissions in a managed policy that the
    organization puts into its accounts. The public build adds nothing. An
    edition returns a `CloudInstancePolicy` with `managed_policy_arns` (full policy ARNs,
    `{account}` for the launch account) and `boundary_statements` (`Allow`
    statements for the ceiling). Three places read it, all through
    `cloud/host_policy.py`, so they cannot disagree: the instance boundary
    document appends the statements (the KMS boundary inherits them, with its
    own statement last), a second launcher policy (`iam.host_policy_document`,
    printed by `kirocrew cloud iam-policy --host-policies` and returned as
    `host_policies` by `GET /api/cloud/iam-policy`) lets the launcher attach the
    ARNs and read them (`IamReadHostPolicies`, `iam:GetPolicy` on exactly those
    ARNs), and the template's `ExtraManagedPolicyArns` parameter attaches them
    beside Session Manager's policy. The read lists every ARN a second time, so
    the addendum carries it only while the whole document, measured as compact
    JSON because IAM does not count whitespace, fits IAM's 6,144-character cap
    (`iam.MANAGED_POLICY_MAX_CHARS`); eight valid ARNs with long policy paths do
    not fit, and IAM would refuse the attach grant along with the read. Without
    room the addendum is the attach statement alone, never a wildcard read, and
    `kirocrew cloud iam-policy --host-policies` says on stderr that a launch
    cannot check first and that a separate `iam:GetPolicy` grant on those ARNs
    restores the check. Before that deploy, after the boundary and
    before the source upload and the network discovery, the launch asks IAM for
    each ARN in the launch account (`host_policy.require_managed_policies`). An
    answer whose AWS error code is `NoSuchEntity` (an account that holds no
    policy at that ARN, for example one the program that provides the policy
    never onboarded) refuses the launch with a message naming the ARN, because
    CloudFormation's attach would otherwise fail with IAM's 404 and roll the
    stack back. The code is read from the CLI's `An error occurred (<Code>)`
    prefix (`aws.service_error_code`), never from the rest of the message, which
    quotes the ARN, so a policy whose name spells a code is not misread. A read
    that fails any other way (an addendum applied before it carried the read, an
    addendum with no room for it, throttling) is logged and the launch goes on:
    the attach still needs the policy, so no instance runs without it. The log
    line points at re-applying `--host-policies` only for an `AccessDenied`
    answer and only when the current addendum carries the read. The dry run
    makes no such read. The grant is a separate policy because the
    main one is within a few dozen characters of IAM's 6,144-character cap, and
    because it must reach only roles the boundary caps: its resource is the
    role path alone (the main attach statement also covers `LEGACY_ROLE_ARN`,
    whose root-path roles may predate the boundary) and it requires the
    `kirocrew:managed` tag, which only the launcher's boundary-gated
    `CreateRole` applies, so a role created out-of-band at that path cannot be
    given an edition policy, which would run uncapped.
    `host_policy.instance_policy` refuses a descriptor with a `Deny`,
    `NotAction`/`NotResource`, an action without a spelled-out service prefix
    (`*`, `*:*`, `?am:...`), any `iam:` or `sts:` action, a reserved or repeated
    Sid, a wildcard or comma in an ARN, a policy path over 512 characters, more
    than eight ARNs or more than sixteen statements; a refused descriptor fails
    the launch (dry run included) rather than launching with part of it. A seam
    read that raises is refused the same way by every reader (an empty read
    would launch without the required policies, and would make the upgrade
    call an out-of-date boundary current); a composition failure still
    propagates as itself. With an empty
    descriptor the boundary, the launcher policy and the deploy argv are
    unchanged, and there is no second policy.
  - **Moving an existing account to the widened boundary.** The boundary stays
    create-once for the launcher: it still has no `iam:CreatePolicyVersion`. A
    launch that finds the exact document this launcher created before the
    edition statements existed (`iam.previous_boundary_documents`,
    `previous_kms_boundary_documents`) runs `source.upgrade_boundary` itself and,
    when it succeeds, prints one line saying the boundary was upgraded and
    continues. That succeeds only from a terminal whose credentials hold
    `iam:CreatePolicyVersion`; a launcher-only credential, an agent session or a
    policy at its five-version limit gets the refusal naming
    `kirocrew cloud iam-boundary --upgrade` (`--upgrade --ssm-kms` for
    the KMS boundary, whose upgrade needs that flag). That admin step
    (`source.upgrade_boundary`, refused in an agent session) re-versions the
    boundary only when it holds that earlier document, sets the new version as
    default, audits it, and reads it back through the launch's own verify; a
    current boundary is left alone, and a hand-edited one is refused unchanged.
    The operator also applies the second policy from
    `kirocrew cloud iam-policy --host-policies` so the launcher may attach the
    new policies; a launch denied that attach says so. A crew launched before
    is not changed: resuming it (`kirocrew cloud launch`) does not redeploy its
    stack, so it gets the host policies only when it is destroyed and launched
    again, or when an admin attaches them to its `kirocrew-ec2-<tag>` role by
    hand (the upgraded boundary is what lets them take effect).
  - **Who needs which KMS grant in an encrypted session.** Two principals touch
    the key. The operator credential that runs the interactive
    `aws ssm start-session` (directly, or through `kirocrew cloud connect`, which
    uses the operator's own profile) calls `kms:GenerateDataKey`; that grant is
    the operator's own and kirocrew never issues it. The instance role calls
    `kms:Decrypt`, which is all the box side needs. Both calls carry exactly the
    `aws:ssm:SessionId` and `aws:ssm:TargetId` encryption context. The launcher
    policy is neither principal and keeps no `kms:*`. Verified live (2026-10-14,
    a key pinned in the Session Manager preferences): a box with the flag opened
    an encrypted shell; a box without it failed the handshake on `kms:Decrypt`.
  The instance role's inline `s3:GetObject` is still pinned to the **derived**
  launcher path (`kirocrew-src-${AccountId}-${Region}/${StackTag}/…`), not the
  `SourceBucket`/`SourceKey` deploy params — so a caller can't grant the box read
  on an arbitrary S3 object. `ec2:AuthorizeSecurityGroup{Ingress,Egress}` are
  tag-gated (`aws:ResourceTag/kirocrew:managed=true`) so a leaked credential
  can't open ingress on an unrelated security group.
  `ec2:RevokeSecurityGroupEgress` sits in the same tag-gated statement:
  CloudFormation revokes a new security group's implicit allow-all egress rule
  before it applies the template's declared `SecurityGroupEgress`, so without it
  every launch fails at `InstanceSecurityGroup`.
- **`PassRole` scoped by IAM path and service.** The template puts the instance role under the IAM path `/kirocrew-ec2/` (`cloud/iam.py` `ROLE_PATH`). `iam:CreateRole`, `iam:PutRolePolicy`, `iam:TagRole` and `iam:PassRole` are scoped to `arn:aws:iam::*:role/kirocrew-ec2/kirocrew-ec2-*`, and `PassRole` also requires `iam:PassedToService=ec2.amazonaws.com`. `PassRole` carries no `aws:ResourceTag` or `iam:AssociatedResourceArn` condition: AWS documents that `aws:ResourceTag` does not give reliable results for `iam:PassRole`, and with either key the launch fails at `Instance`. The path does the tag's job: the launcher's only way to put a role there is the boundary-gated `CreateRole`, so a pre-existing root-path `kirocrew-ec2-*` role can be neither passed nor edited. Residual: `PassRole` is gated only by path and `iam:PassedToService`, so a role created out-of-band AT `/kirocrew-ec2/` without the boundary is passable. The non-escalating role-management verbs and the SSM-core attach/detach keep the root-path pattern beside the path, so a stack launched before the path existed can still be stopped, started and destroyed. Re-launching such a stack under the same tag fails, because CloudFormation must replace a custom-named role to change its path; destroy it and launch again.
- **`PutRolePolicy` tag-gated (not just name-prefix).** `iam:PutRolePolicy`
  additionally requires `aws:ResourceTag/kirocrew:managed=true` on the target
  role — not just the `kirocrew-ec2-*` name prefix. Without the tag gate, a leaked
  launcher credential could target a **pre-existing** `kirocrew-ec2-*` role that
  a third party created out-of-band **without** our permissions boundary (so
  `CreateRole`'s boundary gate never applied) and inline an admin policy. The tag makes the
  constraint non-spoofable: only a role WE created via the boundary-gated
  `CreateRole` — which applies `Tags` **atomically** at creation (see the
  template's `InstanceRole.Tags`) — carries `kirocrew:managed=true`, and the tag
  lands in the same call, so there is no untagged window before CFN's subsequent
  `PutRolePolicy`. `aws:ResourceTag` (the global key, honored by `PutRolePolicy` —
  verified with the IAM policy simulator: allowed with the tag, `implicitDeny`
  without it; and live: role created + tagged + inline-policy'd + SSM Online). No
  `iam:PermissionsBoundary` condition is added to `PutRolePolicy` (that key isn't
  in its request context; it would deny the call).
- **`iam:TagRole` gated so the tag gate can't be self-defeated.** The tag gate
  above is only non-spoofable if the *same* launcher policy can't apply the tag
  to an arbitrary role — otherwise a leaked credential could tag a pre-existing
  unbounded `kirocrew-ec2-*` role `kirocrew:managed=true`, then inline admin into
  it. `iam:TagRole` is therefore **not** unconditioned in the role-management
  statement; it is gated on `aws:ResourceTag/kirocrew:managed=true` in the merged
  `IamPutRolePolicyAndTagRoleOnManaged` statement (which it shares with
  `PutRolePolicy` — same Effect, role ARN and Condition, combined to keep the
  policy under IAM's 6,144-char cap). `TagRole` is
  still *required* because CloudFormation's `CreateRole` passes the role's `Tags`
  inline and AWS authorizes that as `iam:TagRole` (`id_tags_roles.html`). The
  gate works because of an empirically-verified asymmetry (least-privilege
  assumed-role harness): at `CreateRole`, AWS evaluates the embedded `TagRole`
  authorization with `aws:ResourceTag` reflecting the tags **being applied**, so
  the boundary-gated create is **ALLOWED**; a **standalone** `tag-role` on an
  unmanaged pre-existing role finds the key absent and is **DENIED**. So the
  launcher can tag a role it is creating (already carrying the tag in context) but
  cannot add the managed tag to a role that lacks it — closing the full chain
  (`TagRole`→`PutRolePolicy`) at the first step. NB: a boundary
  (`iam:PermissionsBoundary`) condition does **not** work here — AWS does not
  propagate that key into the `CreateRole`-embedded `TagRole` check (it denied the
  legitimate create in the harness); `aws:ResourceTag` is the key that works.
- **Anti-squat bucket pin, end to end.** The launcher source bucket name is
  deterministic (`kirocrew-src-<account>-<region>`) and thus globally
  guessable/squattable. Every S3 op that could ship or reveal source pins
  `--expected-bucket-owner <account>`: `head-bucket`/`create-bucket`
  (`ensure_bucket`) AND the upload/delete — so a delete-and-recreate race between
  the check and the upload can't land the tarball in a stranger's bucket (S3
  returns 403, we fail closed). Upload/delete use the low-level `s3api
  put-object`/`delete-object` because only s3api accepts
  `--expected-bucket-owner`; the high-level `aws s3 cp`/`rm` reject it as an
  unknown option (caught in live-deploy testing). The owner value for
  upload/delete is **derived from the (fail-closed-resolved) bucket name**
  (`_account_from_bucket`), NOT a second `sts:get-caller-identity` — a transient
  STS `""` would otherwise silently DROP the pin and ship/delete without owner
  verification; if the account can't be derived (the `kirocrew-src-unknown-*`
  fallback), upload raises and delete returns `removed=False` rather than issue an
  unpinned call. The public-access block is
  enforced (fail-closed) on **every** `ensure_bucket` path — freshly-created AND
  reused — not just on create, so a pre-existing `kirocrew-src-*` bucket whose
  BPA was disabled can't silently receive private source (the call is idempotent).
- **SSM-only by default** — no inbound ports, no SSH key; the gateway binds
  loopback and is reached via tunnel + minted token. The dashboard token is minted
  through `ssm_handout.py`, so it crosses a second, short port forward and never the
  `send-command` output SSM keeps; a host with no Python for the hand-over gets no
  token at all, and `connect()` returns `ready=False` with the sentence "This host has
  no Python to hand the token over safely." `connect()` mints the token **only after** the
  tunnel is confirmed ready (the forward's own plugin reported that it opened the
  local port, the port answers, and the child is still running), so a failed
  connect attempt mints no token at all. If the mint then fails on a ready tunnel, `connect()` tears the tunnel
  down (`_terminate`) and returns `ready=False` rather than a ready-but-URL-less
  connection that would orphan the SSM child or hang the wizard.
  The on-box `kiro-cli login` log + FIFO under `/tmp` (device-code
  URL/code, OAuth callback) are created with `umask 077` (0600) so a second local
  user can't read them from world-readable `/tmp`. The optional `AllowSshCidr` is refused wider
  than /16 (use your own IP/32). EBS is encrypted; the source bucket blocks
  public access.
- **Port-forward safety.** `connect()` and `login`'s callback refuse if the local
  port is already occupied (`port_is_free`), so a dashboard token / OAuth code can
  never be routed to a foreign local listener. `login`'s callback URL says
  `localhost`, which a client may send to `[::1]` first while the tunnel binds
  `127.0.0.1`, so it also refuses a port held on `[::1]`
  (`port_is_free(port, host="::1")`) and then binds `[::1]:<port>` without
  listening (`hold_loopback_port`) until `LoginPrompt.close()`: no stranger can
  bind there, and a client trying `[::1]` is refused and falls back to IPv4. A
  host with no IPv6 loopback skips the hold. `connect()` checks IPv4 only,
  because its URL is pinned to `127.0.0.1`. Both capture the forward's stdout
  and count it as ready only once its own session-manager-plugin printed
  `Port <local port> opened for sessionId <id>.` (an exact port match, recorded
  for good by the stdout drain, see `ssm_forward_stdout.py`) **and** the port
  answers (`wait_for_local_port` with `opened=`). The plugin binds the port only
  after its session handshake, so during the handshake a running child does not
  show that the listener answering the port is the plugin's; a listener another
  process bound first makes the plugin's own bind fail, so that line never comes.
  The wait also passes `proc=` and ends when the child exits, and a final recheck
  closes the residual free-check→bind race: because only one process can bind the
  port, a listener answering while our SSM child has already exited is a foreign
  process that won the bind — so both paths refuse in that case rather than send
  the token/code. A forward that never reports the port, or whose wait times out
  (30 s), fails like any other unready forward, and nothing is minted or sent.
  Teardown kills the whole **process tree** (`killpg`, since `open_port_forward`
  uses `start_new_session=True`): `proc.terminate()` alone would signal only the
  `aws` wrapper and leave the `session-manager-plugin` child — which actually
  holds the forwarded port — alive after Ctrl+C or a mint failure. The shared
  `ssm.kill_port_forward` does the tree teardown, and **both** the dashboard
  tunnel (`connect.Connection.close`/`_terminate`) and the login callback tunnel
  (`login._close_process`) go through it, so neither leaves an orphaned
  plugin/port. **Windows** has no process groups (`start_new_session` is silently
  ignored and `os.killpg`/`os.getpgid` do not exist), so it reaps the tree with
  `taskkill /T /F` and falls through to the single-proc path only if that is
  unavailable. Both platforms escalate SIGTERM→SIGKILL when the graceful stop does
  not reap; signal numbers come from `platform_compat` (**never** `signal.SIGKILL`,
  which is undefined on Windows — naming it inside the escalation's own
  `except Exception` swallows the `AttributeError` and skips `proc.kill()`
  entirely, on the very platform that reaches that path). The plugin can
  **outlive the wrapper** — exiting on its own first, or dying on SIGTERM while
  the plugin ignores it — and `os.getpgid` of the reaped wrapper names nothing.
  So on POSIX `open_port_forward` records the group the wrapper leads
  (`proc.ssm_pgid`, read while it is un-reaped) and `kill_port_forward` signals
  that recorded group through `platform_compat.kill_process_group`: whenever
  members remain after the wrapper is gone, already-exited wrapper included, they
  get SIGTERM (unless the teardown already sent one), then SIGKILL, each followed
  by a bounded wait for the group to empty (`platform_compat.pgroup_exists`). Only
  that one group is signalled, so another forward's plugin is never touched; a
  Popen-like object without the record keeps the pid-resolved group signal. On
  **Windows** `open_port_forward` records the wrapper's creation time and the
  port, and every teardown ends by draining the tree the exited wrapper anchors
  through `kill_process_tree_pinned`, after a successful `taskkill /T` too (the
  wrapper can exit before `taskkill` walks it). One WARNING names the port when
  that drain cannot pin the wrapper or does not complete. Every
  no-URL exit reaps its tunnel too: `connect()` folds a mint failure — whether
  `mint_token` returns `""` **or raises** — into a `ready=False` Connection after
  `_terminate`; and the **social-login** paths close their callback tunnel on the
  url-less branch — `start_device_login` reaps `proc` in-function when the
  continued step yields no URL (leaving `port_forward` unset rather than handing
  back a live-tunnel-but-url-less prompt), and `wizard._verify_operational` calls
  `prompt.close()` on its no-URL return (mirroring the `launch()` branch) so no
  social-login path orphans a loopback callback port.
- **Secret hygiene in source shipping.** Both packaging paths ship only
  **tracked** files: `git archive` (which honors `.gitignore`), and the fallback
  builds from `git ls-files` — so an untracked/gitignored secret with an
  arbitrary name (`secrets.yaml`, `.envrc`, `local_settings.py`) is never
  packaged; the fallback **fails closed** if the tracked-file list is
  unavailable rather than walk the whole tree. `git archive` packages the
  *committed* tree, so when the tracked working tree is **dirty** (uncommitted
  edits) `build_source_tarball` switches to the `git ls-files` working-tree path
  — otherwise `cloud launch` would silently ship stale last-commit code. The fallback also adds each entry
  **non-recursively** and skips gitlink directories: `git ls-files` lists a
  submodule as a single directory entry, and a recursive `tar.add` on it would
  package the submodule's untracked/gitignored files — so we never let tar walk
  a directory for us. On top of that, both paths run the denylist (`.kirocrew*`,
  `.aws`, `.ssh`, `.gnupg`, `.env*`, `*.pem`/`*.key`/`*.p12`, credential
  filenames) and drop a custom-named `KIROCREW_HOME` (incl. nested) under the
  repo. `redact_token()` strips JWTs before any log line.
- **Tarball staging and upload pin.** The tarball is staged in
  `<data home>/cloud-src-staging`, never `TMPDIR`: a launcher-owned directory locked
  to its owner, refused when it is a link or does not resolve inside the data home,
  and refused when an ancestor is writable by others. Its SHA-256 is taken from the
  bytes as they are written and sent with the upload as `--checksum-sha256`,
  deliberately without `--checksum-algorithm`, so S3 refuses a tarball substituted
  between the write and the upload.

## Fargate task definitions as data

A second compute backend for remote instances runs a crew as a Fargate task
rather than an EC2 host
([rfc-remote-instance-on-fargate](../../request-for-change/rfc-remote-instance-on-fargate.md)).
`fargate/` produces the two AWS payloads that backend sends, as values. Nothing
in it calls AWS: `run_aws` refuses a non-read-only call from an agent session and
carries no `ecs` pair in its allowlist, so a launch engine performs the calls and
this package decides what they would say. That split is what makes the two
security decisions a crew task carries reviewable without a credential, because
each is a property of a `dict` that a test can state.

### What a revision is keyed on

One task-definition family per crew, one revision per (image digest, secret ARN
set, cpu architecture, log configuration, store), registered on demand against a
cached ARN. The key is dictated by the API, not chosen: `RunTask` can override
`cpu`, `memory`, `ephemeralStorage`, `taskRoleArn`, `executionRoleArn` and a
container's `command` and `environment`, and it cannot override `image`,
`secrets`, `logConfiguration`, `runtimePlatform`, `volumes` or `mountPoints`.
Those are therefore the only fields a launch cannot bend at run time, so they are
the only ones that can force a new revision. Steady state is one API call, two on
the first launch of a new digest.

Two consequences follow. Keying on size is wrong because size is an override, and
`TaskDefinitionSpec` carries no size field, so it is absent as an input rather
than excluded from a hash. The same now holds for both roles, which `RunTask` can
also override: nothing `RunTask` can override is a field of the spec at all, so
the key cannot read one. Registering per launch is wrong, because
`RegisterTaskDefinition` has no upsert and leaks a revision on every call.

`portMappings`, `networkMode`, `requiresCompatibilities` and the container's `stopTimeout` are equally beyond
`RunTask`'s reach and are still not in the key: the key is the fields that are
unoverridable **and** variable, and the front port is a constant of the image.
`FRONT_PORT` is a module constant for that reason, and a `RunTask` environment
override naming `SMC_FRONT_PORT` is refused, since a task whose front port
disagrees with the declared `portMappings` is unreachable and an unreachable task
is indistinguishable from a slow one. The container's `stopTimeout` is `CREW_STOP_TIMEOUT_SECS` (115 s, the three drain windows plus the teardown reap margin); it is unoverridable but constant, so it stays out of the key for the front port's reason. A constant that lives outside the hashed payload cannot tell two revisions apart on its own, so a revision registered before it would carry an identical key while running Fargate's 30 s default; `FINGERPRINT_SCHEME` is bumped whenever the document gains such a field, so the scheme and not the hash alone discriminates them.

A registered revision carries its own key as the `kirocrew:revision-key` tag.
That is not telemetry: without it a lost local cache has no witness, the launcher
re-registers, and the revision leak the key exists to prevent happens anyway.
The account can answer what a revision was keyed on.

Both emitted payloads carry `kirocrew:managed=true`, and its value is derived. The
rest of the code base matches this tag **by value**, not merely by key: `ec2.py`
discovers with `Key=kirocrew:managed,Values=true` and refuses a stack whose value
is not `true`, and `iam.py` conditions resource permissions on
`aws:ResourceTag/kirocrew:managed` equalling `true`. A task carrying any other
value is therefore a running task teardown does not enumerate and the teardown
role is not permitted to stop, billing in the owner's account with nothing
pointing at it. The caller's own correlation value has its own key,
`kirocrew:launch`, because the two answers have opposite requirements: the marker
must be constant for teardown to match it, and the correlation value must vary for
a caller to find one launch. `ec2.py` already separates them the same way, tagging
`kirocrew:managed=true` beside `kirocrew:instance=<tag>`; collapsing both into one
key let a caller's value displace the marker.

### The data home is a declared volume, or the sessions end with the task

A task's own disk is erased when the task stops, and the only storage knob a
`RunTask` request can set is `ephemeralStorage`, which is that disk. The image is
built for the other arrangement: it creates `/var/lib/kirocrew/sessions/archive`,
`artifacts` and `run`, chowns them to its non-root user, and points
`KIROCREW_HOME`, `SMC_DATA_HOME` and `SMC_CONFIG_DIR` at that directory, so a crew
that keeps its data home on the task's disk loses every transcript, the session
archive and the installed bundle the moment it stops -- and comes back looking
healthy. `volumes` and `mountPoints` exist only on the task **definition**, so the
definition is the one place the store can be named.

`StoreSpec` names it: an EFS file system id, and optionally an access point id.
Both are validated where the store is **constructed**, not where the document is
built, so an unusable id cannot sit inside a spec whose fingerprint a caller then
computes -- that would be a key for a document that can never be registered. An
absent id and a malformed one are both refused, and the refusal names the cost
rather than only the shape, because the field is not obviously load-bearing. Both
live id lengths are accepted (8 and 17 hex); a re-cased or space-padded value is
refused rather than repaired, since the account holds exactly one spelling of an
id and a value needing repair came from somewhere other than the file system it
names.

`transitEncryption` and IAM authorization are not caller fields. Both are forced
on. `transitEncryption` defaults to DISABLED at AWS and the traffic is the crew's
transcripts. Mount authorization without `iam` falls back to the file system's own
policy plus network reach, so any task that can reach the mount target can mount
it; with `iam` ENABLED the mount is authorized against the task role, which is
derived per crew. `accessPointId` is the only part of `authorizationConfig` that
varies, and an access point additionally fixes the POSIX user the mount operates
as and scopes what it can see to the access point's own root directory.

The volume and the container's mount point are produced together, or neither is:
a declared volume no container mounts registers and changes nothing, which is the
shape a reviewer cannot see. `CREW_DATA_HOME` is the container path, and a test
reads the image's own `ENV` to pin the two together, because a mount anywhere else
backs a directory nothing in the task reads and both sides stay valid alone.

Three obligations this leaves elsewhere, named so they are not discovered at first
launch. **One store per crew, single writer**: the volume mounts the file system
root, with no `rootDirectory`, so two crews pointed at one file system -- or two
concurrent tasks of one crew -- share one data home, and their session archives,
`run/` state and bundles collide with the same no-signal failure this section
exists to remove. A refusal cannot live here, because the document builder sees one
spec at a time and never the other crew's; whatever hands out file system ids owes
each crew its own file system or its own access point. **Root writability**:
without an access point the file system's own root must already be writable by the
container's non-root user, which belongs to whatever creates the file system. **The
role grant**: the per-crew task role needs `elasticfilesystem:ClientMount` and
`ClientWrite` for that file system, which belongs to whatever creates the roles.

`store` is `None` on every launch the engine builds today: there is no
configuration home for a file system id yet, so the engine states the ephemeral
answer explicitly rather than inventing an id.

### The credential reaches the container through the definition

The model credential arrives as `secrets[].valueFrom`, fetched by the **execution
role** before the container starts. `ContainerOverride` has no `secrets` field,
so the only way to put a credential in a `RunTask` request is `environment`, in
plain text, where it is written to the CloudTrail record of the request and can
be read back out of `DescribeTasks`. The value is a long-lived model credential.

Nothing downstream can tell a wrong identity from a right one. The container's
`require_model_identity` proves an identity was stored in the crew's vault, not that
it is this crew's, so a definition naming another crew's secret produces a task that
starts, answers, and serves turns under the wrong identity, silently at both ends.

**IAM is the primary control.** Each crew's execution role is derived per crew
(`kirocrew-crew-<crew>-exec`), so it can be granted that crew's secret and no
other, and a definition naming another crew's ARN fails when the role cannot read
it, before the container starts. **Refusing at generation is defence in depth**,
and it earns its place: a refusal names the problem, while the same mistake
reaching AWS surfaces as a permission error at task start that says nothing about
which crew was confused. It is neither the only barrier between crews nor
redundant with the one that is.

The refusal would be the whole of the guarantee for a deployment that shared one
execution role across crews, because such a role must hold every crew's secret
ARN and its fetch for crew A is then indistinguishable from its fetch for crew B.
This design does not share a role, and the cost of that choice belongs to the
deploy track: **one execution role per crew, not one for the fleet.**

The refusals, each stated as a property rather than as the case that prompted it:

- Every `secrets[].valueFrom` is a full, unambiguous, crew-bearing secret ARN.
  The six-character Secrets Manager suffix is required, because a partial ARN is
  resolved by search and a secret whose name ends in a hyphen and six characters
  resolves that search to a **different** secret. A version or JSON-key tail is
  refused too: a crew credential is the whole secret string.
- The variable a secret lands in is derived from the secret's own name, never
  supplied beside it. `TaskDefinitionSpec.secrets` is a sequence of ARNs, so
  nothing names the destination a second time and a container cannot receive one
  secret's value under another secret's name. Two ARNs deriving the same variable
  are refused, since one variable takes one value and a tie has no winner.
- `environment` is a **closed channel**, not a filtered one. Four review rounds on
  this module found one defect four times, once per variable: a caller could
  contradict the spec through an override, and each fix closed a single name.
  `task_definition`, then the model credential, then `SMC_CONTROL_SECRET`, then
  `SMC_CREW_NAME`. A guarantee that holds only for the names someone has already
  thought of is not a guarantee, so the channel is closed by set membership and
  this module writes the derived values itself.
- A name belongs to the closed set when a caller-supplied value could CONTRADICT
  what the request already asserts, on one of three limbs: it decides **what the
  task is**, which the spec's secrets fix through the crew they name, it
  decides **who may reach it**, which is the credential set and the trust-domain
  declaration, or it decides **what it may cost**, which is the lifetime the
  launcher also enforces. `SMC_CREW_NAME`, `SMC_SINGLE_PRINCIPAL`,
  `SMC_INTERNAL_ONLY` and
  `SMC_TASK_TTL_SECONDS` are derived and written here; `SMC_CONTROL_SECRET`,
  `KIRO_IDENTITY`, `KIRO_API_KEY`, `SMC_BUNDLE_DIR` and
  `SMC_FRONT_PORT` are refused and never written. Everything else stays the
  caller's: a bucket cannot contradict the spec, because the spec says nothing
  about buckets.
- `SMC_INTERNAL_ONLY` is the one derived name that LOOSENS a posture, so it is
  derived for a sharper reason than the others. With it the container starts the model
  subprocess unsandboxed, and it is the operator's `fargate.internal_only` claim that
  says so — a caller who could supply the variable could grant that posture to a lane
  whose operator never made the claim, which is the entire property the setting
  carries. It sits on the "who may reach it" limb: the claim is precisely that nobody
  outside the operator does. It is written as `"0"` or `"1"` and always present, for
  the reason the lifetime is — so the container never has to tell a launcher that did
  not claim the boundary apart from one that forgot the variable.
- `SMC_TASK_TTL_SECONDS` is derived rather than accepted because a caller who could
  raise it could keep a task past the bound the sweep enforces, which is opting out
  of a cost cap rather than configuring it. `0` is written when no lifetime is asked
  for and the container reads that as unbounded, so the variable is always present
  and its absence never has to be told apart from a launcher that forgot it.
- Writing `SMC_CREW_NAME` is what gives the container's own
  `manifest crew_name == SMC_CREW_NAME` refusal something to catch. When both
  values came from the caller they could agree with each other while contradicting
  the spec; now pairing one crew's secrets with another crew's image fails inside
  the container with a message naming both crews.
- The container's config module owns which names it reads. A test derives that set
  from `load()` and fails when a name is neither derived, refused, nor
  deliberately left to the caller, so the next variable added there is decided
  before it can arrive as an open channel. The caller-owned entries carry a
  written reason each, because an unexplained allowlist is the next thing to go
  stale.
- A placement with no security group. ECS substitutes the VPC's default group,
  which admits traffic from anything else in it, and the task's front process
  answers a turn and a liveness check without the control secret, so a workload
  sharing that group could take a turn on the crew using the crew's own model
  credential.

### A name is never recovered from a string that can contain its own delimiter

Three places in this module read an identifier out of a string it was handed, and
the same defect was found in two of them a review apart. The practice, stated
generally: **recovering a name by stripping a suffix is unsafe wherever the name
can itself contain the suffix shape.** All three are now on the safe side of it,
by two different mechanisms, because the strings differ in whether they are
derivable.

`parse_role_arn` strips `-exec` or `-task`. A role ARN has no service-generated
component, so re-deriving it from a candidate crew reproduces the input exactly
and the round trip IS the parse: a candidate is accepted only when it rebuilds the
input byte for byte. That is what makes a crew called `a-exec` unambiguous, rather
than a claim about how the pattern backtracks.

`parse_secret_arn` cannot be verified the same way, because Secrets Manager's
six-character suffix is chosen by the service and nothing here can reproduce it. A
secret named `.../KIRO_IDENTITY-AbCdEf` has the complete ARN
`.../KIRO_IDENTITY-AbCdEf-XyZ123`, and the string `.../KIRO_IDENTITY-AbCdEf` is both
that secret's partial ARN and a well-formed complete ARN for a different secret.
So the reader takes a `SecretRef` carrying the canonical name, verifies the ARN is
that name plus exactly one suffix, and reads the destination from the verified
name. A test asserts both readers' signatures require a reference, so a
plain-string entry point cannot arrive as a convenience.

Reading the CREW out of a secret ARN was never in the unsafe class and still is
not. A crew sits between two `/` characters and `/` is outside the crew charset,
so the segment's end is marked in the string rather than inferred. That is why the
document walk still establishes a binding from an ARN alone. It also refuses a
remainder that is not shaped like a name plus one suffix, which keeps the
partial-ARN refusal; checking that shape is a property of the string, while
deciding which part is the variable needs the split point that only a reference
states.

**What this does not do.** Nothing here can confirm that AWS resolves a secret
ARN to the named secret, because that depends on which secrets exist and only
`DescribeSecret` can answer it. This module checks that a reference is internally
consistent. Authority for the pairing belongs to the API that created the secret,
so a caller passes the ARN as `CreateSecret` returned it together with the name it
was given, and never a pair assembled by hand.

### Absent is not a value

Every field of every type in this module refuses empty, zero and unparseable
rather than letting it carry a meaning. The rule is written into the module
docstring because the opposite kept happening one field at a time, and each fix
was correct and too narrow: a missing task size let the registration floor become
the runtime shape, an open `environment` let a caller contradict the spec, an
unparseable ARN was readable to one parser and refused by the other, and an empty
`security_groups` made ECS substitute the VPC default group. Every one of those
produced a request that looked correct.

The sweep is enforced rather than performed once. A test reads
`dataclasses.fields` for each public type and fails when a field is not decided
by an emptiness test, so a field added later cannot arrive as an untested
permissive default. `CrewBinding` validates its partition, account and crew on
construction, so every derived name is well-formed because the binding exists
rather than because a parser was used. `LogSpec` refuses the values that leave a
task running with no readable log stream, and one `validated_region` governs both
an ARN's region and a log configuration's.

The package's EXPORT LIST is held to the same standard, because a name a consumer
cannot import is a name it re-spells. That is not cosmetic: a launch engine that
wrote its own `"kirocrew:task"` rather than importing `LAUNCH_TAG_KEY` classified
every managed task as foreign, so its teardown planner returned an empty delete
set and reported success while every task kept running and kept billing in the
owner's account. Absent from an export list read as a value, exactly as an empty
collection and a missing field had. A constant is therefore on the surface when a
caller cannot build an acceptable input without reading it, or cannot interpret a
produced payload without reading it, and a test derives both limbs from the source
rather than listing names: the refusal limb from the functions that raise, resolved
to a fixpoint through the helper they delegate to, and the payload limb from the
values that actually appear in a produced document and request. The derivation
prefixes and suffixes are deliberately excluded, each with its reason recorded next
to it, because the derived name is already a function and exporting the fragment
would offer a second way to spell what the function returns.

Fargate's valid CPU and memory pairs and its ephemeral-storage bounds are encoded
here rather than left to `RunTask`. Deferring to AWS turns a generation-time
refusal into a launch-time one, which is the failure this module converts.

Two defaults are deliberate exceptions, recorded so they are not later mistaken
for oversights:

- `assign_public_ip = False`, because false is the safe direction and the flag is
  not the boundary. A Fargate task in a public subnet with no NAT gateway cannot
  pull its image without an address, so what bounds who reaches the container is
  the security group.
- A task size equal to the registration floor, because requiring the field
  already removed the silence. The floor arriving because nobody chose was the
  defect; the floor's value was never wrong.

`Placement.cluster` is caller-owned but refused when empty, and the two questions
have different answers. An empty cluster means the account's implicit `default`
cluster, which is absent read as a value. It is not in the closed set, because
nothing in a task-definition spec says anything about a cluster and so no cluster
can contradict one.

- A container `command` override is not offered. Secrets are injected and the task
  role attached before any command runs, so replacing the image's command would run
  arbitrary code holding the model credential with none of the supervisor's sandbox
  verification or environment scrubbing. Pinning the override to the supervisor's
  own command instead would copy the image's entrypoint here and create two places
  to keep in agreement.
- Every crew-bearing ARN anywhere in the produced document resolves to one
  `CrewBinding`: partition, account and crew together, so another account's
  secret is refused by the same code path as another crew's. The check walks the
  finished document rather than reading named fields, so a field added to the
  shape later is covered without anyone extending a list.
- Neither role is an input. `TaskDefinitionSpec` carries no role ARN and no crew
  name: the crew comes from the secrets and both roles are derived from it, so a
  role naming the wrong crew, and a swap of the two, are unconstructible rather
  than refused. The swap matters and agreement on the crew would not have caught
  it, because both of a crew's roles name that crew. A container's model
  subprocess can read the task role's credential out of its own environment and
  act as it, so a task carrying the **execution** role can re-read secrets, and a
  shared execution role holds every crew's.
- The definition that runs is not an input either. `run_task_request` derives the
  family from the spec and takes only a revision NUMBER, so a caller cannot pair
  one crew's spec with another crew's family. That pairing would pass every
  refusal in the module, because each reads the spec while the identifier decides
  what executes. What the module does not establish, and says so in that
  function's docstring, is that revision N holds the content the spec describes:
  that needs the registered definition's `kirocrew:revision-key` tag, which is an
  AWS call. The caller verifies it, and a mismatch is a stale cache.
- The definition delivers the model credential, and a `RunTask` environment
  override may not name anything the definition delivers. Those two are one
  property: the credential always arrives, and it arrives only this way.
- The image is digest-pinned. A movable tag would let the content behind a
  revision key change after the revision was registered, and every property built
  on the key assumes it cannot.

`image` stays an input (digest-pinned), but the log GROUP is NOT a caller input.
Which way each fails is the reason. It argued a foreign group was
safe as an input because a per-crew execution role carries `logs` permission for
its own group only, making IAM the guard. No such role document exists in this
repository: the only `logs`-scoped policy here belongs to the deploy-app track and
is scoped to `/kirocrew-deploy-app/*`. The guard was an assumption about a document
the deploy track has not written, and until it is written a caller-supplied group
decides where the transcript of every turn is stored with nothing checking it.
Nothing else catches it either, because a log group name is not an ARN and so the
document walk that refuses a foreign crew's ARN never sees one. The group is
therefore derived from the crew where the document is built, and `LogSpec` carries
only the region and the stream prefix, which cannot name another crew: the region
selects a regional endpoint, and the prefix distinguishes streams inside a group
the crew already fixes. One image serves every crew by design, so its registry
account is not a crew-identity question, and the content behind it is pinned by
digest.

The task role holds no `secretsmanager` permission. That belongs to the role
documents rather than to these payloads, and the structural half is here: the two
roles are never the same ARN, and only `executionRoleArn` sits where a secret is
fetched.

`RunTask` accepts `executionRoleArn` and `taskRoleArn` as overrides, and neither
is ever emitted. Overriding the execution role would reopen exactly the hole the
document's agreement check closes, running a definition that names one crew under
another crew's fetcher. The override key sets are closed and are enforced against
the produced request, so widening them takes an edit to the allowlist in the same
change.

### What refusal does not cover

A `valueFrom` that agrees on the crew but names a secret that does not exist is
accepted, and that is deliberate rather than an omission. Existence is a property
of the account at task-start time, not of the document, so no pure function
decides it and a check would be a read that can go stale before the launch. More
to the point, the two failures are not the same shape. A nonexistent secret fails
the execution-role fetch before the container starts, so the task never runs,
`require_model_identity` never executes, no turn is served, and the operator sees
`ResourceInitializationError`. A crew disagreement succeeds. Only the silent
failure has to be unrepresentable; the loud one can be left to fail loudly.

The same reasoning covers an invalid Fargate cpu/memory pair, which `RunTask`
rejects outright, and is why the definition's registration floor
(`REGISTRATION_CPU`/`REGISTRATION_MEMORY`) is never allowed to become an
effective size: `run_task_request` requires a `TaskSize` and refuses one that is
not a positive integer of Fargate units. A floor that silently became the running
shape would be the quiet failure this module exists to avoid.

## Bootstrappers

`install.ps1` (Windows client) and `cloud-install.sh` (macOS/Linux) ensure the
`aws` CLI + `session-manager-plugin` + Python are present, then hand off to
`kirocrew cloud launch`. They install *client* prerequisites only — the gateway
always runs on the Linux EC2 box, never on Windows.
On Linux `cloud-install.sh` installs the two AWS tools with `sudo` where it is
there, for root too, and directly where it is not, so root without `sudo` works.
`cloud-install.sh --voice` additionally installs the existing `voice` extra in
the launcher's managed client venv; the EC2 bootstrap includes that extra by
default regardless of this client-side flag.
`install.ps1` takes the first of `python3.12`, `python`, `python3` and the `py`
launcher that is a 64-bit Python 3.12 or newer. It asks `py` with the Python
Install Manager's automatic install off, so the look itself installs nothing.
With none there it installs Python 3.12 from winget's own source (`--source winget`,
because a failing Store source makes winget install nothing), or with choco. When that
install fails it says so with the exit code; it asks for a new shell only when the
install worked and PATH does not have it yet.

`kirocrew cloud launch` runs `python -m kiro_crew`, which imports the whole CLI —
including gateway/cron/session modules (plus `apps/bridges` and the PTY
`dashboard/handlers/terminal`) that use POSIX `fcntl` (`flock` for advisory
locks, `ioctl` for PTY control). **All** such modules on the CLI import path
import `fcntl` through `flock_compat` (a shim that delegates to real `fcntl` on
macOS/Linux; on Windows `flock`/`LOCK_*` no-op and `ioctl` raises), letting the
Windows *client* path import the CLI and reach the cloud launcher without a
`ModuleNotFoundError: fcntl`. This is safe because the gateway/cron/PTY code that
actually locks or drives a terminal never runs on Windows — the client only
provisions a remote Linux box and exits. (Guarded by a simulated-no-`fcntl`
import test so a future bare `import fcntl` on the CLI path is caught.)

## Tests

`test/test_cloud_{aws,ec2,iam,ssm,login,connect,source,config,sizes,ui,wizard,cli}.py`
plus `test_update_git_guard.py`. AWS I/O is mocked at the `cloud.aws` chokepoint;
`kiro-cli` is never spawned for real.

`test/test_fargate_{identity,taskdef,runtask}.py` need no mock at all, because
the modules under test perform no I/O. Their assertions are written against the
property rather than an instance of it: the spec-field table that decides which
fields the revision key reads is checked against `dataclasses.fields`, so a field
added later fails the suite until it is classified; the cross-crew refusal is
parametrised over every ARN-bearing position and every part of the identity; and
the no-role-in-the-request check walks the whole produced request instead of
reading the two keys a defect was first found under.
