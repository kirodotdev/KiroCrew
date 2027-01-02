---
title: Remote Instance on Fargate
summary: "The Fargate launch path exists. Verified at `80bd0a81f`: `cloud/fargate/` carries `taskdef.py` (task-definition document), `runtask.py` (`run_task_request`, `Placement`, `TaskSize` and their refusals) and `identity.py` (`SecretRef`, `sole_binding`); `cloud/fargate_engine.py` is the engine with `TaskBounds` and `TaskSighting`; `cloud/config.py` consumes all of it, and `dashboard/handlers_cloud.py` / `handlers_instances.py` expose it. `launch_job.py` carries the `FargateSigninHandle` no-browser sign-in shape. Consult [`../system-specs/modules/cloud.md`](../system-specs/modules/cloud.md) and [`../system-specs/modules/instances.md`](../system-specs/modules/instances.md) for the shipped contract"
status: partial
kind: framework
author: Raymond Chen (chenmingwei23)
created: 2026-09-07
last-audited: 2026-11-19
audited-at: fc89562d69
doc-pr:
implementation-prs: [9223]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Remote Instance on Fargate

> **Partly shipped — current behaviour is specified in
> [`../system-specs/modules/cloud.md`](../system-specs/modules/cloud.md) and
> [`../system-specs/modules/instances.md`](../system-specs/modules/instances.md).**
> The single-task Fargate engine, configured provisioner lane, task-lifetime and
> population bounds, direct turn API, and `fargate` registry/SSM tunnel are on
> main. The body below predates registry parity. These sections still describe
> registration, the tunnel, and the relay as deferred, and those claims are
> historical: Goal 4 in §2, §6 "What stays the same", and the Phase 1 exit
> criteria in §8. `CONNECTION_METHODS` in `instances/registry.py` includes
> `fargate`. Phase 2's
> one-action fan-out and Phase 3's comparative measurements remain unbuilt.

## Summary

Add AWS Fargate as a second compute backend for Remote Instances, alongside EC2.
A remote crew becomes a **task** started from a prebuilt image, not a host that
builds its environment at boot, and the owner asks for CPU and memory directly
instead of choosing from three instance shapes.

The case that drives this is **fan-out**. An owner running a conductor locally
wants ten workers without those ten competing for the local machine, and wants
them gone when the run ends. Ten EC2 instances is the wrong unit for that: each
one bootstraps a host to run a container, and the launch cost is paid ten times.

This is not a proposal to change what a remote instance is or how it is reached.
The `LaunchEngine` seam, IAM as the authorisation boundary, and the existing
tunnel and relay surfaces all stay as they are. What changes is what sits at the
other end.

## 1. Problem

### Starting one takes too long, and the reason is structural

An EC2 remote instance builds its environment on every launch. Every claim in this
section was measured at `8fd5193e6`. The `UserData` block of
`src/kiro_crew/cloud/templates/kirocrew-ec2.yaml` does all of this before the
instance is usable:

```
dnf install -y git tmux python3 python3-pip
dnf install -y python3.12 python3.12-pip
dnf install -y ripgrep
curl ... nodejs.org/dist/$NODE_V/$NODE_TARB.tar.gz  → untar
git clone --depth 1 --branch $KirocrewRef $KirocrewRepo
systemctl enable kirocrew.service && systemctl start kirocrew.service
```

Package installs, a Node download over the public internet, and a full repository
clone, none of it cached between launches. On top of that the launcher budgets
`_SIGNIN_ATTEMPTS = 30` in `src/kiro_crew/cloud/launch_engine.py` at roughly five
seconds each for sign-in to complete, and that budget begins only after the
bootstrap has finished.

This is not a tuning problem. The work is real work; it is being done at the wrong
time. An image built once and pulled from ECR does the same work zero times per
launch.

### Sizing is three choices

`src/kiro_crew/cloud/sizes.py` fixes `light` to `instance_type="t4g.xlarge"` and
`balanced` to `instance_type="m7g.2xlarge"`; `power` is the third. A
workload wanting two vCPUs and 8 GB takes the nearest shape and pays for the gap.
Fargate takes CPU and memory as parameters, so the request matches the workload.

### The unit is a host when the work is a container

A remote crew is a process. Giving it an instance means provisioning, bootstrapping
and eventually terminating a host so that one container can run on it. For a single
long-lived instance that overhead amortises. For fan-out it does not.

## 2. Goals

- Launch a remote crew on Fargate through the existing `LaunchEngine` seam, so
  nothing above that seam learns a second backend exists.
- Make the launch cost low enough that starting ten and deleting them is an
  ordinary operation rather than a decision.
- Let the owner ask for CPU and memory rather than choose from three instance
  shapes.
- Keep a Fargate-backed remote crew visible and usable everywhere an EC2-backed
  one is. This is the end state, not phase 1: section 5 explains why the registry
  cannot hold a task today and section 6 records what is deferred with it.

## 3. Non-goals

- **Replacing EC2.** A long-lived personal instance with local state is what EC2
  is good at, and this adds a backend rather than migrating one.
- **Any second caller.** Nothing here makes a remote crew reachable by anyone but
  its owner, and no design decision below should be read as leaving room for one.
- **A service, a load balancer, or a scaling policy.** The unit is a task. See
  section 4.
- **Changing how a remote crew is reached, addressed, or relayed.** Those surfaces
  stay as they are.
- **Crew as a service.** Section 12 says what carries over and what does not.

## 4. The case this exists for: fan-out

The concrete shape:

> An owner runs a conductor on their laptop. The conductor needs ten workers. The
> owner does not want ten workers on their laptop's CPU. They want ten remote
> workers to start, do the work, and be deleted.

Read against the current backend, every property of that sentence is a problem.
Ten launches each pay the full bootstrap. Ten hosts are provisioned to run ten
containers. Sizing is picked from three shapes for a workload the owner knows the
exact needs of. Teardown is ten stack deletions.

Read against Fargate, it is the operation Fargate exists for: run N tasks from one
task definition, then stop them.

**The unit here is a task, not a service.** A service is the right shape for
something that must stay reachable and absorb varying load. A fan-out worker is
the opposite: it is started for a known piece of work, it is addressed by whoever
started it, and when the work ends it should not exist. No load balancer, no
desired-count reconciliation, no scaling policy. `RunTask`, then `StopTask`.

Other work that becomes possible for the same reason, once starting a remote crew
is cheap and disposable:

| Use | Why it needs cheap and disposable |
| --- | --- |
| Run a test suite across N remote crews | The point is finishing sooner, so launch cost is the whole game |
| One remote crew per candidate fix | Each exists for one comparison and then never again |
| A crew on a different base image | The image is the parameter, so it costs nothing extra |
| A single tool or agent loop run remotely | Too small to justify provisioning a host |

## 5. Architecture

### What exists

**One image, in ECR.** The crew runtime, its Python environment, Node, and the
tools a crew needs are baked at build time. The image is versioned and referenced
by digest, so what a launch runs is exactly what was published.

**A task definition per crew shape.** It names the image digest, the CPU and
memory the owner asked for, the task role, the log configuration, and the
container's secret-valued environment. Registering one is an API call, not a
deployment.

The secret-valued half is load-bearing, and the two secrets are load-bearing
differently. `KIRO_IDENTITY` carries the model identity and the container refuses to
boot without it: the supervisor writes the delivered document into the crew's vault
and `require_model_identity` in
`src/kiro_crew/crew_image/runtime/container/supervisor/backend.py`
then reads that vault at startup. `SMC_CONTROL_SECRET` separates the owner's
control surface from a customer turn and is NOT a boot requirement -- a task
started without it boots and then refuses every control route, because the check
fails closed on an unset secret. Neither is baked into the image. Both arrive as
container secrets whose `valueFrom` names a Secrets Manager secret or a Parameter
Store parameter, which is also what the execution role needs read permission on.
Presence is all the startup check proves: an invalid `KIRO_IDENTITY` produces a
task that answers its port and fails every turn, so only a real turn establishes
that the credential works.

**A task per remote crew.** `RunTask` starts it, `StopTask` ends it, and nothing
persists between the two except what the crew was told to write elsewhere.

**No service, no load balancer.** Nothing needs to be reconciled to a desired
count, and no traffic is distributed across tasks. The task is addressed
directly.

**The channel into the task is a front process in the task.** Decided, not open.
The image runs a small HTTP front on port 8080 that receives a turn and forwards
it to the crew's own gateway over loopback; reaching that port is an authorised
call in the owner's own account, and the task is not published to the internet and
has no external DNS name. Two routes answer without the control secret, a turn
endpoint and a liveness check; every other path requires `SMC_CONTROL_SECRET`. The
front layer's contract is
[cloud, "The front layer"](../system-specs/modules/cloud.md#the-front-layer).

The option not taken was a port-forward into the task with no listener at all,
which is what EC2 remote instances use. It was rejected for this phase because the
product this backend exists to deliver is "deploy a crew and chat with it": an
endpoint delivers that now, and the front process is where further endpoints are
added, while the port-forward path needs a Fargate target format and task-role
messaging permissions established first. It stays available as a second phase; the
cost of the choice is stated in section 6 under "the registry, the tunnel, and the
relay", and in section 7.

### What it plugs into

Provisioning a remote instance already goes through one seam,
the `LaunchEngine` protocol in `src/kiro_crew/cloud/launch_job.py`:

```python
class LaunchEngine(Protocol):
    """The AWS-touching operations a launch needs, injected for testability."""
    def preflight(self, profile, region) -> None: ...
    def provision(self, *, tag, size_key, profile, region) -> str: ...
    def begin_signin(self, *, instance_id, profile, region, login_target=None) -> SigninHandle: ...
    def register(self, *, instance_id, tag, profile, region) -> None: ...
    def teardown(self, *, tag, profile, region) -> bool: ...
```

The snippet is abridged; `launch_job.py` owns the protocol. The EC2 implementation
is `RealLaunchEngine` in `src/kiro_crew/cloud/launch_engine.py`, and the engine is already an injectable
field named `cloud_launch_engine` in `src/kiro_crew/dashboard/state.py`, today set
only by tests. A Fargate backend is a second
implementation of these five methods. Everything above the seam, which is the
launch job machinery, the tunnel manager and the relay surfaces, does not learn
that a second backend exists.

The registry was the exception, and the reason was a hard one rather than a
preference. `src/kiro_crew/instances/registry.py` closed its transport set:
`CONNECTION_METHODS` was `("ssh", "ssm")` and a record naming anything else was
refused with `InvalidInstanceError`. The identity fields were equally closed --
`ssm_target` was validated against `^(i|mi)-[a-f0-9]{8,17}$`, an EC2 instance id or
an SSM managed-instance id -- and a task identity is neither. So a Fargate-backed
crew could not be registered without changing registry code, which is why section 6
defers registry visibility with the tunnel and the relay rather than only those
two. That third transport is now spent: `CONNECTION_METHODS` carries `"fargate"`,
`SSM_TRANSPORT_METHODS` groups it with `"ssm"` as the pair sharing the
`ssm_target` / `aws_profile` / `aws_region` coordinates, and `ssm_target` for it is
validated as `ecs:<cluster>_<task-id>_<runtime-id>`, so section 6's deferral is
closed rather than open.

Per method, what changes and what does not:

| Method | Fargate | Versus EC2 |
| --- | --- | --- |
| `preflight` | Credentials, region, image availability | Same shape |
| `provision` | Register a task definition, `RunTask`, return the task identity | Minutes of bootstrap become an image pull |
| `begin_signin` | Nothing to drive: the task is handed a model credential and refuses to boot without one | The device-code scrape has no counterpart |
| `register` | `DescribeTasks` until the crew container reports a `runtimeId`, then register `ecs:<cluster>_<task-id>_<runtime-id>` under the `fargate` transport | The instance id is known at provision; a task's target is not, so this method reads before it writes |
| `teardown` | `StopTask` | Stack deletion becomes an API call |

### Sizing

`size_key` maps to a Fargate CPU and memory pair rather than an instance type.
The existing three keys keep working so nothing above the seam changes, and
because Fargate takes the values directly, adding a key is a table entry rather
than a new instance shape to validate.

## 6. What stays the same

Naming these explicitly, because a new compute backend is a good opportunity to
change things that should not change.

**Authorisation is IAM.** Reaching a remote crew is an authorised call in the
owner's own account. There is no second principal. There is one new
authentication path, and it is small and inward-facing: the task's front process
requires `SMC_CONTROL_SECRET` on every route except the two customer ones, so the
owner's control plane can be told apart from a turn. It authorises nothing about
who the caller is; IAM still decides that, before the call reaches the task.

**Credentials live in the CLI's own store on the remote compute.** This is the
property EC2 remote instances already have, and a session that expires is what
makes it acceptable. Fargate does not change the trust level, and nothing here
introduces a long-lived credential.

**One owner.** A remote crew belongs to whoever launched it. Nothing in this RFC
makes a remote crew reachable by anyone else, and no design here should assume a
second caller might appear later.

**The registry, the tunnel, and the relay.** These are unchanged in themselves,
and a Fargate-backed crew does not appear in them in this phase. That is a change
of purpose from an earlier draft of this section, which said a Fargate-backed
crew appears wherever an EC2-backed one appears and called anything less a
failure of the RFC's main purpose. It is stated as a change rather than softened,
because it is one.

A Fargate-backed crew is reached through its own front process in the task (see
section 5), not through the relay surfaces an EC2-backed crew uses. The trade:
the product this backend exists to deliver is "deploy a crew and chat with it",
one endpoint satisfies that, and the front process is where further endpoints are
added. Reusing the relay surfaces instead would mean making them work against a
target format they do not have today, on a task whose role does not carry
messaging permissions, before anything is chattable at all. Parity with those
surfaces stays a goal and becomes later work; it is no longer this phase's
success criterion. What would make this the parallel feature the earlier wording
feared is a SECOND way to reach a crew that never converges -- so the front
process is the one channel for a Fargate-backed crew, and the relay work, when it
happens, reaches it rather than going around it.

## 7. Security considerations

### What changes

**Blast radius moves from an instance role to a task role.** Each task carries
its own role, which is finer-grained than a shared instance profile. This is an
improvement, and it is only an improvement if the role is written per crew rather
than as one role every task assumes.

**A disposable crew is unattended by construction.** It is started to do work and
nobody is watching it, so whatever it is permitted to do it will do without
asking. The permitted set therefore has to be decided when the task is defined,
not during a turn.

**The image becomes a supply-chain surface.** Where EC2 installed packages at
boot from public sources, Fargate bakes them at build time. That is better for
reproducibility and it concentrates trust in the image build. What the image is
built from, and how a launch verifies it is running the digest it asked for, both
need to be answered.

### The internal-only boundary, and what accepting it accepts

Decided 2026-09-27. **The Fargate lane is internal-only: it runs the operator's
own crews, and the operator bears the whole risk of what those crews read.** That
sentence is the security property this section now rests on, and everything below is
what follows from it.

It had to be decided because the lane could not otherwise run at all. The crew
container is sandboxed-only: kiro-cli sandboxes the model subprocess in an
unprivileged user namespace, and Fargate's default seccomp profile denies one.
Measured on a real task, which pulled its image, fetched both secrets, started
the supervisor and then exited 1 at the sandbox check. No task-definition field
changes that — Fargate accepts no `privileged`, offers no `dockerSecurityOptions`,
and `linuxParameters` admits only `CAP_SYS_PTRACE`.

Taking the model credential out of the worker's environment does not earn the
other posture, and that was tried first. Reachability is the operative property,
not residency: the backend answers the engine's token request from the crew's
vault, so the backend's uid must be able to decrypt it, and the worker runs as a
child of the backend under that same uid. Measured — a uid-1000 process reads and
decrypts that vault directly. So an unsandboxed auto-approving worker can reach
the credential wherever the credential is stored.

**What the boundary accepts, stated plainly and without narrowing it.** On a Fargate
host the model subprocess runs unsandboxed, that subprocess auto-approves every tool
it calls, and it can reach the model credential in the crew's vault.

The exposure is NOT limited to a prompt an outsider types. An internal crew consumes
untrusted CONTENT as a matter of course: tool output, fetched web pages, connector and
API payloads, repository and ticket text, a file someone else wrote. Any of that can
carry an injection, and it reaches the unsandboxed worker regardless of who sent the
prompt. With the flag on, a worker injected through any of those routes can read the
vault. Saying "no external party sends prompts here" would describe a smaller exposure
than the one being accepted, so it is not the claim this boundary makes.

What the operator accepts is the whole of that, for their own crews: a prompt-injected
worker on this task can read the crew's model credential, and the blast radius is the
operator's own account and their own crew. That is a judgement about whose credential
is at risk and who bears it, not a claim that injection cannot happen. It is a
judgement only the operator can make, which is why the switch lives in their file.

**The claim is explicit, and the switch names the boundary rather than the
consequence.** `cloud.json`'s `fargate` block carries `internal_only`; the
launcher derives `SMC_INTERNAL_ONLY` from it and a caller cannot supply that
variable; the container's supervisor reads it and takes one branch. An operator
therefore cannot ask for "allow unsandboxed" — they can only state whose crews these
are, and the loosening follows. Absent means not claimed, so a lane that
says nothing keeps refusing, and every other lane and every local host is
unchanged.

**What this is not.** It is not the multi-tenant answer and must not be read as
one. A user namespace is the real containment; where callers are external or a
task is shared, the answer is a Firecracker-based runtime, which is a different
design and not this one. `#9355`'s credential broker is not started, and this
decision does not close it: a brokered short-lived credential is still what makes
a stolen token bounded rather than long-lived. Section 12 below already says
remote instances on Fargate remain single-owner; this boundary is that sentence
made operational.

### What does not change

Still one principal, still IAM, still the owner's own account, still credentials
in the CLI's store on remote compute with the same lifetime rules. One inbound
path is added, and its shape is the point: a listener in the task on port 8080
serving exactly two routes without the control secret, a turn endpoint and a
liveness check, with everything else refused unless the caller holds
`SMC_CONTROL_SECRET`. No data is shared between two parties, because there is
still only one party.

## 8. Migration plan

Each phase is independently shippable and independently abandonable. Exit criteria
are written as assertions someone else can check.

### Phase 0: establish the channel into a task -- answered

**Not a gate on phase 1.** Section 5 records the verdict: the channel is a front
process in the task, listening on port 8080 and forwarding a turn to the crew's
own gateway over loopback. That decision is made, so this phase no longer holds
anything back and carries no exit criteria.

What was originally asked here was whether a task in a private subnet can be
reached by port-forward with no listener at all, the way an EC2 remote instance
is. That question is still open and is no longer on this path: it needs a Fargate
target format and task-role messaging permissions established first, and section
5 keeps it available as a second channel rather than a prerequisite. Phase 1
commits to the front process.

### Phase 1: the backend

A Fargate implementation of the five `LaunchEngine` methods, a task definition, and
image publication to ECR.

Exit criteria:

- `provision` returns a task identity, and `teardown` stops that task from the
  launch tag alone -- the protocol's `teardown(tag, profile, region)` never sees
  what `provision` returned, and `run_launch` passes `job.tag`. Registration is
  NOT part of this phase: the registry refuses a transport outside
  `CONNECTION_METHODS`, so there is no record to assert (section 5). Which means
  the Fargate engine has to be able to find its own task from the tag.
- One remote crew launches on Fargate and serves a turn, reached through the
  task's own front process. Not through the tunnel or the relay: section 6 defers
  those, so a criterion demanding parity of reach would contradict it.
- `teardown` leaves no task, no task definition revision in use, and no ECR
  reference held by a stopped task.
- Nothing above `LaunchEngine` branches on backend. Asserted by a test that runs
  the launch job against both engines and compares what each one returns from
  `provision` and `teardown`, since only the EC2 engine produces a registry record.
- A crew with no Fargate configuration still launches on EC2 with byte-identical
  behaviour.

### Phase 2: fan-out

Launch N from one action, address them as a group, tear the group down together.

Exit criteria:

- Launching ten and deleting them is one action each, and a failure to start one
  does not leave the other nine unreachable or unlabelled.
- A partial teardown is recoverable: a second teardown of the same group removes
  what the first one missed, and reports what it removed.
- No orphan survives the owner's process exiting mid-launch. This is the property
  that decides whether fan-out is usable, because ten orphans cost money silently.

### Phase 3: measurement

Exit criteria:

- Published numbers for time to a usable remote crew, Fargate against EC2, on the
  same workload and region.
- Published cost per unit of work for the ten-worker shape, against ten EC2
  instances doing the same work.
- If Fargate is not faster to a usable crew, that number is published too and this
  RFC's central claim is withdrawn rather than restated.

## 9. Backward compatibility

Nothing about EC2-backed remote instances changes. The `LaunchEngine` protocol is
already the seam and already injectable, so adding an implementation does not touch
`RealLaunchEngine`, the launch job machinery, the registry, or the relay.

Existing size keys keep working. `size_key` is the protocol's parameter and the
Fargate backend maps the same three keys to CPU and memory pairs, so a launch that
does not name a backend behaves as it does today.

No stored state changes shape. A Fargate-backed crew is registered under the
`fargate` transport, so a launch adds a registry record and no existing record is
reinterpreted: a registry written before this work is readable after it, and a
reader that does not know the transport refuses that one record rather than
misreading any other. Registry parity needed a third transport, and that is where
this compatibility question was decided.

## 10. Alternatives considered

**Make the EC2 bootstrap faster.** Bake a custom AMI so packages, Node and the
repository are already present. This removes most of the launch cost without a new
backend. It does not address sizing granularity, it does not make a host the right
unit for a container, and it adds an AMI build and its per-region distribution to
the release process. It is the cheapest way to improve the current backend in
place, and it stays worth revisiting on that basis rather than as a fallback: the
channel into a task is settled, so nothing about this backend now depends on the
port-forward question.

**A warm pool of EC2 instances.** Keep N started and hand them out. This makes
acquisition fast at the cost of paying for idle capacity and of a pool to operate.
It also does not help the case where each unit of work wants a different image.

**Fargate as a service rather than tasks.** A long-running service per crew,
scaled by policy. This is the right shape when something must stay reachable and
absorb varying load, and it is the wrong shape for a worker that exists for one
known piece of work. It also introduces a load balancer and desired-count
reconciliation for a workload that needs neither.

**Lambda per turn.** Cold start on a turn that loads a crew's skills and tools is
the problem, and a turn is not reliably short enough to fit the execution limit.

**EKS or ECS on EC2.** Both reintroduce capacity the owner has to manage, which is
the thing this RFC is trying to remove.

## 11. Open questions

**Whether phase 1 buys registry parity.** Answered yes. It cost a third transport
in `src/kiro_crew/instances/registry.py` and a tunnel manager that knows what to do
with a task, which was the largest single piece of work this RFC could add and was
not needed for "deploy a crew and chat with it" -- and the deferral section 6
recorded did not hold, because ten unregistered fan-out workers are ten things the
owner cannot see in the one place they look. `CONNECTION_METHODS` now carries
`fargate`, `ssm_target` accepts an ECS task target for it, and `register` composes
that target from the task's own coordinates.

**Session lifetime against task lifetime.** A disposable task that lives minutes
is a good fit for a short session. A fan-out worker that runs for hours is less
obviously one, and the boundary needs a number rather than a judgement.

**What a task definition is keyed on.** One per crew, one per size, or one per
image digest, and whether definitions are registered on demand or maintained.
This decides whether launching is one API call or two.

**Cold start floor.** An image pull plus crew startup has a floor, and phase 3
should establish it. If the floor is high enough, some fan-out shapes want a warm
pool, which is a different design and not this one.

## 12. Crew as a service, later

The eventual goal of deploying a crew as a service that other people can use
benefits from this work, and this RFC is deliberately not that proposal.

What carries over: the image as the unit of deployment, CPU and memory as
parameters, the task role as the blast radius, and a crew that starts without a
host to bootstrap. A service mode is a long-running Fargate service instead of a
disposable task, which is a change of lifecycle on infrastructure that already
exists rather than new infrastructure.

What does not carry over is the part that matters most. Everything in this RFC
holds because there is exactly one principal, and a crew serving other people
introduces a second one. Caller identity, per-caller data scoping, and audit of
external callers are all out of scope here and none of them should be inferred
from anything above. They are the subject of a separate RFC, and until that
exists, remote instances on Fargate remain single-owner.
