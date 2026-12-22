# kiro-crew Helm chart

Crew Hub, the Kiro Crew gateway, as one Kubernetes Deployment. `values.yaml`
documents every value; this page covers the agent sandbox's seccomp profile,
which the cluster must provide, and what the defaults restrict.

## Install

The chart is published as an OCI artifact on GitHub Container Registry. Each
chart version runs one Kiro Crew image (its `appVersion`), pinned by digest in
`image.digest`. Each Kiro Crew release publishes the chart under the
release's own version: chart `X.Y.Z` runs Kiro Crew `X.Y.Z`, and an insider
release's chart is a pre-release version that `helm install` without
`--version` skips. Charts published before that:

| Chart | `appVersion` | Engine |
|---|---|---|
| `0.3.0` | `0.17.0-rc.6` | KAS, baked into the image |
| `0.1.0` | `0.14.0` | kiro-cli (`kiroCliBin`) |

Chart `0.2.0` was never published.

```bash
helm show chart oci://ghcr.io/kirodotdev/charts/kiro-crew --version 0.3.0
helm install <release> oci://ghcr.io/kirodotdev/charts/kiro-crew --version 0.3.0 \
  --namespace <namespace> --create-namespace -f <your-values.yaml>
```

To run another Kiro Crew image than the chart's, see
[Image, channels and upgrades](#image-channels-and-upgrades).

Label the namespace `pod-security.kubernetes.io/enforce=restricted` (see
`serviceAccount` in `values.yaml`); `--create-namespace` does not.

## Defaults

- The dashboard listens on `127.0.0.1` inside the pod. The chart renders no
  Service, Ingress, LoadBalancer or NodePort; reach the dashboard with
  `kubectl port-forward`.
- Restricted pod security: non-root uid 1000, all capabilities dropped, no
  privilege escalation, read-only root filesystem (the data home and `/tmp` are
  emptyDirs), no service account token.
- Every container has CPU, memory and ephemeral-storage requests and limits,
  and every image is pinned by digest.
- The JWT-SVID (with `workloadIdentity.enabled`) lives on a memory-backed
  emptyDir, mode 0440. crew-hub mounts it, and the relay lease Secret, inside
  the data home's `kas` folder, which the inner sandbox masks from agent
  commands, and the pod keeps the EKS Workload API socket out of crew-hub (see
  [Credentials and agent commands](#credentials-and-agent-commands)).
- A NetworkPolicy denies ingress and allows egress only to cluster DNS and TCP
  443, excluding the EC2 instance metadata service and any CIDRs you list
  (see [Network policy](#network-policy) for excluding the Kubernetes API).
- Agent commands run in Kiro Crew's inner sandbox under the chart's Localhost
  seccomp profile. `allowUnsandboxedAgentExec` is false.
- Chats run on Kiro Crew's own KAS engine; the chart names no kiro-cli binary.
  An image that carries the engine (the Kiro Crew image from `0.17.0` on, the
  chart's default) starts chats with no download. On an image without it, such as `0.15.0`,
  the gateway downloads the pinned engine (about 55 MB) into the data home
  over TCP 443 at its first start, and again after every pod restart, since
  the data home is an emptyDir.
- Remote Control is off: with `relay.enabled=false` the seed `config.json`
  stores `tunnel.relay_enabled: false`, so the Crew does not host through the
  Kiro relay even after someone signs in to Kiro inside the pod (Kiro Crew
  hosts a Crew that has a team key or a workload identity when the key is
  unset). The seed is written on the first start only; a persistent data home
  keeps its own value.

## Image, channels and upgrades

`image.digest` wins over `image.tag`, and an empty tag uses the chart's
`appVersion`. The Kiro Crew image `ghcr.io/kirodotdev/kirocrew` carries these
tags:

| Tag | Moves | Runs |
|---|---|---|
| `<version>`, such as `0.16.1` | never | that release |
| `stable`, `latest` | each stable release | the latest stable release |
| `insider` | each insider and stable release | the newer of the latest stable release and the latest candidate |

Prefer a digest: a moved tag never reaches a node that already has the
image, because `image.pullPolicy` is `IfNotPresent`. Resolve a channel tag to
its multi-arch index digest, then pin it in your values file:

```bash
docker buildx imagetools inspect ghcr.io/kirodotdev/kirocrew:stable \
  | awk '$1 == "Digest:" {print $2; exit}'
```

```yaml
image:
  digest: "<the digest above, sha256:…>"
```

To run one release candidate, pin its version tag's digest (such as
`0.17.0-rc.6`), not `insider`.

To follow a tag instead, clear the digest and set the tag and pull policy:

```yaml
image:
  digest: ""
  tag: insider
  pullPolicy: Always
```

The workload identity needs an image from `0.14.0` on, and
`tunnel.relay_lease_region` (prod with the relay) needs `0.14.0` on too. An
image before `0.17.0` downloads the KAS engine at every start (see
[Defaults](#defaults)).

### Upgrading

Start from every override the release has now, including any given with
`--set`, and run each step only after the one before it worked:

1. Export the release's overrides to a new file and note its path:

   ```bash
   values="$(mktemp)"
   helm get values <release> --namespace <namespace> -o yaml > "$values" && echo "$values"
   ```

   No path printed means the export failed: stop here.
2. Open that file in your editor. Keep your overrides; remove `image.digest`,
   `image.tag` and `kiroCliBin` unless you mean to keep them. When that
   leaves `image:` with nothing under it, remove the `image:` line too: an
   empty `image:` is null and the chart fails to render.
3. Check the file lists every override you expect, such as
   `persistence.existingClaim`:

   ```bash
   cat "$values"
   ```

4. Upgrade with that whole file:

   ```bash
   helm upgrade <release> oci://ghcr.io/kirodotdev/charts/kiro-crew --version 0.3.0 \
     --namespace <namespace> --reset-values -f "$values"
   ```

- An override missing from that file takes the new chart's default. A
  dropped `--set seccompProfile.operator=true`, for example, points crew-hub
  at a profile file the nodes may not have, and the new pod cannot start.
- `--reuse-values` also keeps the previous chart's defaults, so an upgrade
  from `0.1.0` would keep its `0.14.0` image digest and its `kiroCliBin`.
- An `image.digest` you keep pins that image on every chart version.
- `kiroCliBin` is gone in `0.3.0`; a values file that still sets it is
  ignored.
- The Deployment uses the `Recreate` strategy, so the Crew is down while the
  new pod starts. Without `persistence.existingClaim` the data home is an
  emptyDir, and the new pod starts with a fresh one from the seed. With a
  claim, the seed leaves the existing `config.json` and `settings/cli.json`
  alone; a saved `agent.acp_backend` of `kiro` reads as KAS.

## Kiro stage and Region

`kiro.region` defaults to the Region of `workloadIdentity.profileArn`
(`arn:aws:codewhisperer:<region>:…`), and `kiro.stage` is empty for prod or
`alpha` or `gamma`. The chart derives from them, with `<host>` being
`<stage>-<region>` in alpha and gamma and `<region>` in prod:

| Value | alpha, gamma | prod |
|---|---|---|
| Workload identity audience (sidecar and `KIROCREW_WORKLOAD_IDENTITY_AUDIENCE`) | `https://runtime.<host>.kiroservice.kiro.aws.dev` | `https://runtime.<host>.kiroservice.kiro.aws.dev` |
| Relay lease | `tunnel.relay_lease_url` `https://management.<host>.kiroservice.kiro.aws.dev` | `tunnel.relay_lease_region` `<region>` (Kiro Crew's built-in lease URL; us-east-1, eu-central-1 and eu-west-1) |
| Seed `settings/cli.json` runtime and control plane | `https://runtime.<host>…` and `https://management.<host>…` | the client defaults |

A prod Region outside Kiro Crew's lease table fails the render instead of
leasing from another Region's control plane; set `relay.leaseUrl` for it.
`tunnel.relay_lease_region` needs Kiro Crew 0.14.0 or later; with an older
image, set `relay.leaseUrl`. From 0.15.0, the chart's default image, Kiro Crew
sends the lease credential only to its built-in lease hosts and to the hosts
`KIROCREW_RELAY_LEASE_HOSTS` names, so whenever the chart sets
`tunnel.relay_lease_url` (alpha, gamma or `relay.leaseUrl`) it also sets
`KIROCREW_RELAY_LEASE_HOSTS` on crew-hub to that URL's host. Kiro Crew sends
the credential to such a host only on the default https port, so a
`relay.leaseUrl` that names another port fails the render.
`workloadIdentity.audience`, `relay.leaseUrl` and `kiroEndpoints` override the
derived values. An unknown stage, a malformed Region, or no Region where one
is needed fails the render.

## The sandbox seccomp profile

Kiro Crew runs each agent command in its own user and mount namespaces. The
container runtime's default seccomp filter (`RuntimeDefault`) denies
`unshare(CLONE_NEWUSER)`, so with it the sandbox cannot start and agent
commands are refused. The crew-hub container therefore runs under
`files/kiro-crew-sandbox.json` (sha256
`573ecede3f1bc4b1a4f294d234b14fd4553a631994ad812a727f14c3720b90a1`): containerd's
RuntimeDefault rules for a container with no capabilities, plus `unshare`
limited to `CLONE_NEWUSER|CLONE_NEWNS` and `mount`/`umount2`, which the kernel
allows only inside the new user namespace. The seed and svid-fetcher
containers stay on RuntimeDefault.

The kubelet loads a Localhost profile from a file on the node, relative to
`/var/lib/kubelet/seccomp`. The file must exist on every node that can run the
Crew pod before the crew-hub container is created:

| Route | Values | Node file | `localhostProfile` |
|---|---|---|---|
| Installer DaemonSet | `seccompProfile.install=true` | `/var/lib/kubelet/seccomp/profiles/kiro-crew/sandbox.json` | `profiles/kiro-crew/sandbox.json` |
| Security Profiles Operator | `seccompProfile.operator=true` | `/var/lib/kubelet/seccomp/operator/<name>.json` | `operator/<name>.json` |
| Node bootstrap (default) | neither | `/var/lib/kubelet/seccomp/profiles/kiro-crew/sandbox.json` | `profiles/kiro-crew/sandbox.json` |

`seccompProfile.operatorProfileName` defaults to `kiro-crew-profile-<first 10 SHA-256 hex chars of namespace/release>`; overrides are used verbatim.

The profile lists the amd64 and arm64 architectures (`SCMP_ARCH_X86_64`,
`SCMP_ARCH_X86`, `SCMP_ARCH_X32`, `SCMP_ARCH_AARCH64`, `SCMP_ARCH_ARM`) and
containerd's arm-only syscalls, as containerd's RuntimeDefault does on each,
so one file serves both node types. It was tested on amd64 EKS nodes and on
an arm64 containerd and runc host (the sandbox detector reports `namespace`);
it has not run on an arm64 EKS node.

### Installer DaemonSet (quick start, privileged)

`--set seccompProfile.install=true` creates a release-specific namespace,
labeled `pod-security.kubernetes.io/enforce=privileged`, and a DaemonSet there.
The default namespace is `kiro-crew-installer-<first 10 SHA-256 hex chars of namespace/release>`.
`seccompProfile.installer.namespace` overrides the namespace verbatim. Choose
a valid namespace unique to this release; sharing an override between releases
still conflicts with Helm ownership.

Each pod runs as root, because the kubelet creates the hostPath directory owned by
root, and mounts only `/var/lib/kubelet/seccomp/profiles/kiro-crew` from the
node. It writes `sandbox.json` by a release-specific temp file and rename,
checks its sha256, then sleeps. The final node file is shared because each
release of this chart writes the same bundled profile; separate temp files
prevent concurrent installers from racing on the staging file.
It has no capabilities, a read-only root filesystem, no service account
token, no host network and a deny-all NetworkPolicy. The image is busybox
1.37.0 pinned by digest.

The installer is privileged in the Pod Security sense: anyone who can change
its DaemonSet can write to that node directory. Prefer node bootstrap or the
operator for a lasting setup. Uninstalling the release, or setting
`install=false`, removes the DaemonSet and leaves the file on the nodes.

```bash
kubectl -n <installer-namespace> rollout status ds/<release>-seccomp-installer
kubectl -n <installer-namespace> logs ds/<release>-seccomp-installer
```

### Security Profiles Operator

For clusters that run the
[Security Profiles Operator](https://github.com/kubernetes-sigs/security-profiles-operator)
1.0 or later, `--set seccompProfile.operator=true` creates a cluster-scoped
`security-profiles-operator.x-k8s.io/v1` `SeccompProfile` whose spec is the
chart's profile, and points the crew-hub container at
`operator/<name>.json`. Operator releases before 1.0 serve only `v1beta1`
namespaced profiles at a different path and are not supported. Installing
needs permission to create cluster-scoped `SeccompProfile` objects.

```bash
kubectl get seccompprofile <name>     # STATUS Installed
```

### Node bootstrap

With neither value set, the cluster admin writes the file when each node
boots. The scripts below carry the profile gzip-compressed and base64-encoded,
check its sha256 and write it by rename. To rebuild the embedded block from the
chart:

```bash
gzip -9nc files/kiro-crew-sandbox.json | base64 | fold -w 76
```

#### EKS AL2023 (launch template user data)

AL2023 nodes run `text/x-shellscript` parts of a MIME multi-part user data with
cloud-init. With a managed node group and the EKS AMI, EKS adds its own
`NodeConfig` part; with a custom AMI or self-managed nodes, add your
`application/node.eks.aws` `NodeConfig` part next to this one. Karpenter's
`EC2NodeClass` `spec.userData` takes the same MIME document.

```
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="KIROCREW"

--KIROCREW
Content-Type: text/x-shellscript; charset="us-ascii"

#!/bin/bash
# Writes the Kiro Crew sandbox seccomp profile for the kubelet.
set -euo pipefail
dir=/var/lib/kubelet/seccomp/profiles/kiro-crew
tmp="$dir/.sandbox.json.tmp"
mkdir -p "$dir"
base64 -d <<'PROFILE' | gunzip > "$tmp"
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
/icmurr9ySP56y5bfkH91cc/ADveknTyLQAA
PROFILE
echo "573ecede3f1bc4b1a4f294d234b14fd4553a631994ad812a727f14c3720b90a1  $tmp" | sha256sum -c -
chmod 0644 "$tmp"
mv -f "$tmp" "$dir/sandbox.json"

--KIROCREW--
```

#### Bottlerocket (bootstrap container), unverified

**Unverified:** this has not been run on a Bottlerocket node. The settings
follow the Bottlerocket
[bootstrap-containers](https://bottlerocket.dev/en/os/1.68.x/api/settings/bootstrap-containers/)
reference and the
[bottlerocket-bootstrap](https://github.com/bottlerocket-os/bottlerocket-bootstrap-container)
image, which runs the decoded `user-data` as a script; bootstrap containers see
the host root filesystem at `/.bottlerocket/rootfs`. Not checked: that the
kubelet's `/var/lib/kubelet/seccomp` is writable there, and that Bottlerocket's
SELinux policy lets the container runtime read a file a bootstrap container
wrote. Check with the `helm test` below before relying on it.

Add to the node's user data (TOML). `user-data` is the base64 of the same
script with `dir=/.bottlerocket/rootfs/var/lib/kubelet/seccomp/profiles/kiro-crew`:

```toml
[settings.bootstrap-containers.kiro-crew-seccomp]
source = "public.ecr.aws/bottlerocket/bottlerocket-bootstrap:v0.3.8"
mode = "always"
essential = false
user-data = "IyEvdXNyL2Jpbi9lbnYgYmFzaAojIFdyaXRlcyB0aGUgS2lybyBDcmV3IHNhbmRib3ggc2VjY29tcCBwcm9maWxlIGZvciB0aGUga3ViZWxldC4Kc2V0IC1ldW8gcGlwZWZhaWwKZGlyPS8uYm90dGxlcm9ja2V0L3Jvb3Rmcy92YXIvbGliL2t1YmVsZXQvc2VjY29tcC9wcm9maWxlcy9raXJvLWNyZXcKdG1wPSIkZGlyLy5zYW5kYm94Lmpzb24udG1wIgpta2RpciAtcCAiJGRpciIKYmFzZTY0IC1kIDw8J1BST0ZJTEUnIHwgZ3VuemlwID4gIiR0bXAiCkg0c0lBQUFBQUFBQ0E5MmFUVzhjTncrQTcvMFZnYzg1Mk91dDQvUm1wQUVLTk9tSEc2QXY4S0lRNUJuTnJyb2phU0pLYXkrQy9QZFMKTTd0cmsrSTRMZG9FclE4eG9vY2NqU2lSRXFuWkQxODllM2JTbWs3blBsMDF5UVovOHMyemsxOWV2ZjFKWGIxNnAxNWZYLy93NDhuegpvcVJqczdiSk5DbEhBNmowZjRUUERxclhyNzVULzd1OFVCZkxVWmx6QVo0dmFuaFYva3BkWEYyL1BVSDIyemdRMkVHaisvNStEQi9HCnZ5angyajBZMm9oMDA1Z2g3WHQ4UUpZY0FSRFMvcDZzTTNlRTlUcTZoK0RHK3BhMDQrWmhzOUhOMmtEU2ljSmhaVGdCUnRhdGpSUzQKMEZJUWJuMEZqbE02b1Q0MEc3VTNaRlp3c2F4Rk9NQ3l4RE5jUGZLWS9LcTlRSHJHYXgrZ04yWjRSQ1MvRUV3RlZOUitSWEh3SGoyVwpvbUduT3R0TDJ0SFF4V3J6d0pvTDFqNS8yRFpENkhzMTltTG0rSmtnU0wwSVZlamJXakRjYXB0bThLTG1zbmFoVmZkYjQxTW5JZHJ0Cm5XbTJwaVowNXN5ZHJkcHFGUU9kMEc0S1BQcm9FUzRvYmJjV21Cc2NvZUs4UnhkaXE5Q2hQeVhiN1pUVE5FNjdLdDY2S3VBbXdnYTYKWndzR1dXaDJRbXhPakhmbnFTT01nQm1HcjlPdzh3MkJHRjkzT2lWcVFtOUJvaGhaQkFRMkY5RzRzRFgxZ3lDOWcyOXVJMkFqTGtpRQpIUWlJNjNGVFU4eStXdGdEWkEvblJQZnZFYWhvM21lVFRTMm9kNW1KOHdpNnAxc0piM2pYMkMzemNGeXZac2ljM0xhTXRCaDhJREU2ClNxUm1aVnNCVVo4ck1OZDZXZENydTVONkc4TVpSRmpwMmpJTmtjSEJtRmlPYkk3cjF3K3JPSEJVS3drbzJoQnQyakdNTzM4YkhJY0cKNmhkUHNESUhjWlowcGNtTXZYV1dyNytLNFNaRFVpVkt1WDRHdmVKekF0WGJBQ05abUx5Q3cxQzlMcTN4OUdtVnhyOU1sS3FleTFJRgozR240ck5VV1MrWld1OFNCMFJpdys4MVl0eTBHVFdyV2t0QjZtK2I0bVNTSVR1Z3NxRWI3eHZRVXNsTVh0VnBNMW1MWU1WcGlaTXNqCkVmbndhWUd3cGRoUVhGS3hGSEJQZ2ROQzZJbFpXTDVoL21RSHNrbHViRTlNNjlIYjl5bGZxMkx1alNpYzBwTlJ6c1p4VklsbGdteVQKY0ZoOVJ6U3FRNjhYRHIxZThvN2UrZzF2VTA4cElXSThKeTVrWDZrSnZZUGtmTDJvckxDbU1JYU9adVk0ckJXbDg3RUhWMVo2bkM0bApDY3N3Rk9ZUVpjNjVET1lmWktkdVg1KzZia3FNQ0RMdVJzZG82UzZNdEd1RmxIWGlZRkJDM3VXc2IwS2txaHVXUFkyQUR0RnRQTTJuClJzQjBlRzR5Z2tWRk5QVnVwd2NGYTkyR1c0WHp3SHBBSVcvVERvY1lFaXNRM1B1eWFEajlmT0pSTUcwekRJYUJ1aWVpRXZodE5JMngKTkZWbUltR0RPR2lBb2JYbFF5NC9sajJQSllmZXl5WUFqS2F6Qnl1MkVTSmh1eE9TMkd3WkFUWThucWs1SEE1Znp3bng5Y3VlRGJLYwphaW9GdFM3N2psSFVTOFNDMFp2YmZaNUo0aGt4UmhCYlhyNWFwYTFUVFlpZkREclRhTUpVQStPRDl6WFJjWW5Bcmp5ZDZzRU9ocmZwClN6WUd6OE5TdVZRVTAzSlRRY2w1UzNWSDJpSVFIR2lJekErR2tqQndIVVRibWxBcnBueUhQeGxLVGFmUUkzdWoyVlJPYTNRaE1XbWcKdDVqUWlXd3JJREswTWxqZTFtc0I4a0E2TU9vbjFXeGdWRmZ0THRKRXN6Q0g4U014d2RwUnhMWExsamZlWUF5WUtBS1RTY2ZWQTh4Tgo0Q25rUkNRdEZoSWxHZEFSejZqcE5vNklIRHNSSXBqM3BKMUtmT2pwdXJIaUdGU3Q5U3RCZ0Y3a05HeHF5VmpTV2QrRldvUUhXSTdDCld5RER3UGJZU1RCdXM3em9ZeUpwcFJDdTVvWUN6ZHEwNVZqUlhWZVMxNTBzWk10MkZBdzZhaWRLMUtIQ1VVN2ZmVXJEZWxGai9BK20KSU1LN1l4eTdzRDZadUtYYm1hZ2d6TXVrQjQrWkRuT213NnpwOE9pd2Q5YlF1eTFNWkpyZ0JvcjR5UURHc1QwUUNUc0xrUVRXalJ1OQpZbzVLTThMY3JyUkxPRXVzZnBKdkhpT3JVYUwrWjFMSHE5c0RvMG42U0xPZ21RWE51a2Vwdi9xZUFPUjdBcER1Q2FDK0VBQzVzSWRTCmd0ZXEwVWlEcXF0OWtLdDlrS3A5a0t2OUVVdXFvbVoxTHdEejl3SlFYUUdBV092RGZLMC9pbXhicXNESXZuWkFWZHlEVU54TEpRNkkKeFQyc1hRVjRhSzFkeTFWNHJLMXphbGxkV1k2TlBsV0ovcFJ0MGN2ckExc3lLSjBpNGpsUnB0Y2tmcmhOZE5EMGhJT2h0dzJOWUphTgoxa1ZhZlFrcTNZRVdWaFc3QmRMdGZ1ZDQwckpIYkJRc1RTL3RtYThoUmNTR3R3TitzQ1dhbDZZVnYzemdYNFRHK0JZS3pvbTN1Q2xMCkhEMERFNWdZc3hkbDhrdkV6MDZUQ09hZWdkbG54REw1SUprYnc3MUk3aEhtbjVzZENWbVNWTTIzY0VFdTM0OW44VzR5ODlESVBFT3MKNjh5SlVFZkxzV3pTNFlZK3lvMGRnV2ZYNDBjb25KMjVtb0V0LzRTQitYSVZqQ1ZuVzNKQWQ3eEMyQVh5V0VKVVlIdXlCNzhkSkNlNgovbkIrOWViTmo3OU9taCtmZi9JcjliU3AvSVdPN3pYaWl2YjE0ZmkvOFY2ME5YY29QbjMra0dLaWxnM1M4MHVDTVlVNXZLajhlL1B1CjVDajllQmpadjl5Z2w0OFo5UHJuLzV4Qnk3T25adERpcVJsMC90UU1XajQxZzc3K2JBWU5Ka0xBSkxNVUlsL1lxdE9uYU5UbFV6VHEKN1B6czlNWGlxVnAyK1NRZGNibDR1WHg1OFdMeDhqUHVIZnNyOGExVHdyWDZVU2JjYkdPMWpkbnRQNStFbGg5NHF1bzdnQXR0K2JMZQp0K216dk5LcHVSOXhGZGtqNWVrTnp0cG1DTmFuNmplWFhaOWhYVjE5OVBCSTRidjRETVkxZmZEbVMzdnU0dXhzZVhweHVyaDhkQzk5CmUvWEw5NisvL1hzT1BKcDMvcWZzdS84VjhmUmp3Qmg5dU1aTW9KUWdmL1oxMmNOYXh5OCtuOHZUeGNYeTlQVEZ4WXRhL080MmZPb2sKL2ljbXVycjl5U1A1Nnk1YmZrSDkxY2MvQUR2ZWtuVHlMUUFBClBST0ZJTEUKZWNobyAiNTczZWNlZGUzZjFiYzRiMWE0ZjI5NGQyMzRiMTRmZDQ1NTNhNjMxOTk0YWQ4MTJhNzI3ZjE0YzM3MjBiOTBhMSAgJHRtcCIgfCBzaGEyNTZzdW0gLWMgLQpjaG1vZCAwNjQ0ICIkdG1wIgptdiAtZiAiJHRtcCIgIiRkaXIvc2FuZGJveC5qc29uIgo="
```

`mode = "always"` rewrites the file on every boot. With `essential = false` a
failed write does not stop the node from joining; the Crew pod then shows the
error below on that node.

### When the profile is missing

The kubelet cannot create the crew-hub container, and the pod shows
`CreateContainerError` with a message naming the seccomp profile file:

```bash
kubectl -n <ns> get pods -l app.kubernetes.io/instance=<release>,app.kubernetes.io/component=crew-hub \
  -o jsonpath='{range .items[*].status.containerStatuses[*]}{.name}{": "}{.state.waiting.reason}{" "}{.state.waiting.message}{"\n"}{end}'
```

Deliver the file by one of the routes above; the kubelet retries, so the pod
starts once the file is on the node. `helm test <release>` runs a
`<release>-sandbox-test` pod under the same profile that asks Kiro Crew's own
detector whether the sandbox can start. On a node without the file it fails
after 240 seconds (`activeDeadlineSeconds`) instead of staying pending.

## Escape hatch: allowUnsandboxedAgentExec

`allowUnsandboxedAgentExec` decides what happens when the inner sandbox
cannot start, usually with `seccompProfile.type=RuntimeDefault` on a cluster
that cannot load a Localhost profile. While the sandbox starts, it changes
nothing: agent commands run sandboxed either way.

With `true` and no sandbox, agent commands run without the inner sandbox, as
the Crew's own user, with no masks. They can read everything the gateway
reads: the whole data home, the JWT-SVID and the relay lease Secret. The
container is then the only isolation boundary. Kiro Crew refuses it anyway
when an enterprise policy sets `crew_sandbox_min_level` above `standard` (Kiro
Crew LTS). The value is written to `config.json` on the first start only; a
persistent data home keeps its own setting.

With `seccompProfile.type=RuntimeDefault` the chart has no `helm test` pod:
the sandbox test runs only under the Localhost profile, so `helm test`
checks nothing there.

## Credentials and agent commands

Agent commands are the shell commands, scripts, MCP servers and other
processes an agent starts. With the inner sandbox running, Kiro Crew starts
each of them in its own user and mount namespace and masks the credential
folders of the home directory: an empty folder is mounted over each one, in
every sandbox mode, and the agent file tools refuse them too. Paths outside
the home directory, such as `/var/run`, are not masked. So the chart puts
crew-hub's credentials inside the data home's `kas` folder, Kiro Crew's own
Kiro sign-in store, which is masked:

| Credential | Path in crew-hub | Read by |
|---|---|---|
| JWT-SVID (`workloadIdentity.enabled`) | `/home/kirocrew/.kiro/crew/kas/workload-identity/jwt_svid.token` | the gateway: `KIROCREW_WORKLOAD_IDENTITY_SVID_FILE`, and `tunnel.relay_lease_credential` with `relay.credential.source=workloadIdentity` |
| Relay lease Secret (`relay.credential.source=secret`) | `/home/kirocrew/.kiro/crew/kas/relay-lease/<secretKey>` | the gateway: `tunnel.relay_lease_credential` |

The gateway runs outside the sandbox and reads both; nothing in the sandbox
needs them. The svid-fetcher sidecar and the seed init container mount the
JWT-SVID volume at `/var/run/kiro-crew/svid`; no agent command runs in either.
Seed creates the mount points inside `kas` as uid 1000 before crew-hub starts,
so the container runtime does not create them as root, and it refuses to
start the pod when a link or a file sits at `~/.kiro`, `~/.kiro/crew`, `kas`
or one of the mount points.

The EKS Pod Identity webhook adds the Workload API socket, the Pod Identity
token and `AWS_CONTAINER_*` to every container it is not told to skip, and an
agent command could ask that socket for a JWT-SVID itself. The pod's
`eks.amazonaws.com/skip-containers: "seed,crew-hub"` annotation leaves them
in svid-fetcher only. `podAnnotations` must not set that key: the render fails
if it does. On the first EKS install, check it on the running pod:

```bash
kubectl -n <ns> get pod -l app.kubernetes.io/instance=<release>,app.kubernetes.io/component=crew-hub \
  -o jsonpath='{range .items[*].spec.containers[*]}{.name}{": "}{.volumeMounts[*].mountPath}{"\n"}{end}'
```

crew-hub must list no `/var/run/secrets/pods.eks.amazonaws.com/` path.

With the sandbox running, agent commands:

- cannot read the JWT-SVID, the relay lease Secret, or Kiro Crew's own masked
  credential leaves (the secret vault, `.env`, `kas`, the dashboard's signing
  key and others);
- cannot reach the Workload API socket or the Pod Identity token, unless
  `networkPolicy.podIdentityAgentCredentials=true` (below);
- can read the rest of the data home, for example `config.json` (which names
  the credential paths, not their contents), memory and logs, and the
  `KIROCREW_WORKLOAD_IDENTITY_*` variables, which hold a path, the audience and
  the profile ARN;
- can reach the network the NetworkPolicy allows.

These settings change this:

- `networkPolicy.podIdentityAgentCredentials=true` drops the skip annotation,
  because agent tools then need the Pod Identity token in crew-hub. The webhook
  adds the Workload API socket with it, so an agent command can ask the socket
  for the Crew's JWT-SVID and get the pod role's AWS credentials.
- `allowUnsandboxedAgentExec=true` on a node where the sandbox cannot start,
  or `agent.sandbox` changed to `off` in the Crew's settings: agent commands
  run without masks and can read everything the gateway reads, the JWT-SVID
  and the lease Secret included.
- `seccompProfile.type=RuntimeDefault` with `allowUnsandboxedAgentExec=false`:
  the sandbox cannot start, so agent commands are refused.
- A platform that mounts other credentials into crew-hub, such as a projected
  service account token, outside the home directory: those paths are not
  masked. The command above lists every crew-hub mount.

## Network policy

Ingress is denied. Egress allows:

- DNS (UDP and TCP 53) to the pods labeled `k8s-app: kube-dns` in
  `kube-system` (`networkPolicy.dns`).
- TCP 443 to any address except `169.254.169.254/32` and `fd00:ec2::254/128`
  (EC2 instance metadata) and the CIDRs in `networkPolicy.extraDeniedCidrs`.

The chart does not read the cluster, so the Kubernetes API stays reachable on
443 unless you list it. The pod mounts no service account token, so an agent
that reaches it has no token to present. To exclude it, list its addresses in
`networkPolicy.extraDeniedCidrs` (`/32` or `/128` each): the `kubernetes`
Service's ClusterIPs and the API server endpoint addresses, public ones
included, and update the list when the control plane's addresses change:

```bash
kubectl get svc kubernetes -n default -o jsonpath='{.spec.clusterIPs}'
kubectl get endpointslice -n default -l kubernetes.io/service-name=kubernetes \
  -o jsonpath='{.items[*].endpoints[*].addresses}'
```

Crew needs DNS and HTTPS to the Kiro runtime and control plane and, with the
relay, to the relay host. If you replace the 443 rule with your own allowlist,
include the relay issuer's key set host too; see
[Behind a firewall or proxy](../../../src/kiro_crew/docs/remote-crew.md#behind-a-firewall-or-proxy).
The svid-fetcher reaches the EKS Pod Identity agent
over its Unix socket, which NetworkPolicy does not affect. Crew does not use
the agent's credentials endpoint (`169.254.170.23` and `fd00:ec2::23`, TCP 80);
set `networkPolicy.podIdentityAgentCredentials=true` only when agent tools need
the pod role's AWS credentials.

NetworkPolicy is enforced only when the cluster's network plugin enforces it.
On EKS that is the VPC CNI with network policy enabled
(`"enableNetworkPolicy": "true"` in the vpc-cni add-on configuration):

```bash
kubectl -n kube-system get ds aws-node \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="aws-eks-nodeagent")].args}'
```

`--enable-network-policy=true` means it is enforced.

## User namespaces (optional)

`userNamespace.enabled=true` sets `hostUsers: false`, so the pod's uids map to
unprivileged host uids. It needs Kubernetes 1.33 or later, a CRI and kernel
with user namespace and idmap mount support (containerd 2.x, Linux 6.3 or
later), and nodes that support it. It does not let the inner sandbox start on
its own; use it together with the Localhost profile.
