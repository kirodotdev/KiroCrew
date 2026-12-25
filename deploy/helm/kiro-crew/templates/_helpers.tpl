{{- define "kiro-crew.name" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "kiro-crew.selectorLabels" -}}
app.kubernetes.io/name: kiro-crew
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: crew-hub
{{- end -}}

{{/* Labels for the chart's objects other than the Crew's own; the caller adds app.kubernetes.io/component. */}}
{{- define "kiro-crew.baseLabels" -}}
app.kubernetes.io/name: kiro-crew
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "kiro-crew.labels" -}}
{{ include "kiro-crew.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "kiro-crew.image" -}}
{{- if .Values.image.digest -}}
{{ printf "%s@%s" .Values.image.repository .Values.image.digest }}
{{- else -}}
{{ printf "%s:%s" .Values.image.repository (.Values.image.tag | default .Chart.AppVersion) }}
{{- end -}}
{{- end -}}

{{- define "kiro-crew.home" -}}/home/kirocrew{{- end -}}

{{/*
Where the crew-hub container sees the Crew's credentials: inside the data
home's kas folder, the Crew's own Kiro sign-in store. Kiro Crew's inner sandbox
masks that folder from every agent command in every sandbox mode
(sandbox_leaves._CREW_HIDDEN_LEAVES) and its file tools refuse it; the gateway,
which runs outside the sandbox, reads the credentials there. A path such as
/var/run is not masked. The seed container creates the directories as the
Crew's user before the volumes are mounted on them.
*/}}
{{- define "kiro-crew.credentialDir" -}}{{ include "kiro-crew.home" . }}/.kiro/crew/kas{{- end -}}
{{- define "kiro-crew.svidDir" -}}{{ include "kiro-crew.credentialDir" . }}/workload-identity{{- end -}}
{{- define "kiro-crew.svidFile" -}}{{ include "kiro-crew.svidDir" . }}/jwt_svid.token{{- end -}}
{{- define "kiro-crew.leaseDir" -}}{{ include "kiro-crew.credentialDir" . }}/relay-lease{{- end -}}

{{/* The same memory-backed svid volume as the svid-fetcher and seed containers mount it. */}}
{{- define "kiro-crew.sidecarSvidDir" -}}/var/run/kiro-crew/svid{{- end -}}
{{- define "kiro-crew.sidecarSvidFile" -}}{{ include "kiro-crew.sidecarSvidDir" . }}/jwt_svid.token{{- end -}}

{{/*
The pod annotation that keeps the EKS Pod Identity webhook from adding the
Workload API socket, the Pod Identity token and the AWS container-credential
variables to seed and crew-hub; only the svid-fetcher sidecar gets them. An
agent command in crew-hub could otherwise ask the socket for the Crew's
JWT-SVID itself. networkPolicy.podIdentityAgentCredentials=true leaves
crew-hub mutated, because agent tools then need those credentials.
*/}}
{{- define "kiro-crew.skipContainersAnnotation" -}}eks.amazonaws.com/skip-containers{{- end -}}

{{- define "kiro-crew.leaseCredentialRef" -}}
{{- if eq .Values.relay.credential.source "workloadIdentity" -}}
{{ include "kiro-crew.svidFile" . }}
{{- else if eq .Values.relay.credential.source "secret" -}}
{{ include "kiro-crew.leaseDir" . }}/{{ .Values.relay.credential.secretKey }}
{{- else -}}
{{- fail "relay.credential.source must be workloadIdentity or secret" -}}
{{- end -}}
{{- end -}}

{{/* The seed config.json: written only when the data home has none. */}}
{{- define "kiro-crew.configJson" -}}
{{- $agent := dict "sandbox" "auto" -}}
{{- if .Values.logLevel -}}
{{- $_ := set $agent "log_level" .Values.logLevel -}}
{{- end -}}
{{- if .Values.agentModel -}}
{{- $_ := set $agent "model" .Values.agentModel -}}
{{- end -}}
{{- if .Values.allowUnsandboxedAgentExec -}}
{{- $_ := set $agent "sandbox_allow_unsandboxed_exec" true -}}
{{- end -}}
{{- $cfg := dict "agent" $agent -}}
{{- if .Values.relay.enabled -}}
{{- $kiro := include "kiro-crew.kiro" . | fromJson -}}
{{- $tunnel := dict "relay_enabled" true "relay_lease_url" $kiro.leaseUrl "relay_lease_credential" (include "kiro-crew.leaseCredentialRef" .) "relay_lease_token_type" .Values.relay.credential.tokenType -}}
{{- if $kiro.leaseRegion -}}{{- $_ := set $tunnel "relay_lease_region" $kiro.leaseRegion -}}{{- end -}}
{{- if .Values.relay.hostUrl -}}{{- $_ := set $tunnel "relay_host_url" .Values.relay.hostUrl -}}{{- end -}}
{{- if .Values.relay.crewDomain -}}{{- $_ := set $tunnel "relay_crew_domain" .Values.relay.crewDomain -}}{{- end -}}
{{- $_ := set $cfg "tunnel" $tunnel -}}
{{- else -}}
{{- /* An absent relay_enabled hosts a Crew that has a team key or a workload identity, so store false. */ -}}
{{- $_ := set $cfg "tunnel" (dict "relay_enabled" false) -}}
{{- end -}}
{{- toPrettyJson $cfg -}}
{{- end -}}

{{/* The seed settings/cli.json: the stage's runtime and control plane endpoints (kiroEndpoints wins). */}}
{{- define "kiro-crew.cliSettingsJson" -}}
{{- $s := dict -}}
{{- with include "kiro-crew.kiro" . | fromJson -}}
{{- if .runtime -}}{{- $_ := set $s "api.krs.service" (dict "endpoint" .runtime "region" .endpointRegion) -}}{{- end -}}
{{- if .controlPlane -}}{{- $_ := set $s "api.cps.service" (dict "endpoint" .controlPlane "region" .endpointRegion) -}}{{- end -}}
{{- end -}}
{{- toPrettyJson $s -}}
{{- end -}}

{{- define "kiro-crew.containerSecurityBase" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
runAsNonRoot: true
runAsUser: 1000
runAsGroup: 1000
capabilities:
  drop: ["ALL"]
{{- end -}}

{{- define "kiro-crew.containerSecurity" -}}
{{ include "kiro-crew.containerSecurityBase" . }}
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* The crew-hub container: the restricted profile with the sandbox seccomp profile. */}}
{{- define "kiro-crew.crewHubSecurity" -}}
{{ include "kiro-crew.containerSecurityBase" . }}
seccompProfile:
  {{- include "kiro-crew.crewHubSeccomp" . | nindent 2 }}
{{- end -}}

{{/*
The node file the kubelet loads for the Localhost profile. The kubelet resolves
localhostProfile relative to its seccomp root, /var/lib/kubelet/seccomp, so
the installer and node bootstrap write
/var/lib/kubelet/seccomp/profiles/kiro-crew/sandbox.json and the Security
Profiles Operator writes /var/lib/kubelet/seccomp/operator/<name>.json.
*/}}
{{- define "kiro-crew.seccompNodeDir" -}}/var/lib/kubelet/seccomp/profiles/kiro-crew{{- end -}}
{{- define "kiro-crew.seccompFileName" -}}sandbox.json{{- end -}}

{{/* Cluster/node identities include the unambiguous namespace/release pair even after shortening. */}}
{{- define "kiro-crew.sharedResourceName" -}}
{{- printf "kiro-crew-%s-%s" .suffix ((printf "%s/%s" .root.Release.Namespace .root.Release.Name) | sha256sum | trunc 10) -}}
{{- end -}}

{{- define "kiro-crew.operatorProfileName" -}}
{{- .Values.seccompProfile.operatorProfileName | default (include "kiro-crew.sharedResourceName" (dict "root" . "suffix" "profile")) -}}
{{- end -}}

{{- define "kiro-crew.localhostProfile" -}}
{{- if .Values.seccompProfile.operator -}}
operator/{{ include "kiro-crew.operatorProfileName" . }}.json
{{- else -}}
profiles/kiro-crew/{{ include "kiro-crew.seccompFileName" . }}
{{- end -}}
{{- end -}}

{{- define "kiro-crew.crewHubSeccomp" -}}
{{- if eq .Values.seccompProfile.type "Localhost" -}}
type: Localhost
localhostProfile: {{ include "kiro-crew.localhostProfile" . }}
{{- else if eq .Values.seccompProfile.type "RuntimeDefault" -}}
type: RuntimeDefault
{{- else -}}
{{- fail "seccompProfile.type must be Localhost or RuntimeDefault" -}}
{{- end -}}
{{- end -}}

{{- define "kiro-crew.installerNamespace" -}}
{{- .Values.seccompProfile.installer.namespace | default (include "kiro-crew.sharedResourceName" (dict "root" . "suffix" "installer")) -}}
{{- end -}}

{{- define "kiro-crew.installerImage" -}}
{{ printf "%s@%s" .Values.seccompProfile.installer.image.repository .Values.seccompProfile.installer.image.digest }}
{{- end -}}

{{/* Fails the render on value combinations the chart refuses. */}}
{{- define "kiro-crew.validate" -}}
{{- if and .Values.seccompProfile.install .Values.seccompProfile.operator -}}
{{- fail "set at most one of seccompProfile.install and seccompProfile.operator" -}}
{{- end -}}
{{- if and (or .Values.seccompProfile.install .Values.seccompProfile.operator) (ne .Values.seccompProfile.type "Localhost") -}}
{{- fail "seccompProfile.install and seccompProfile.operator deliver the Localhost profile; they need seccompProfile.type=Localhost" -}}
{{- end -}}
{{- if dig "service" "enabled" false .Values.AsMap -}}
{{- fail "the chart renders no Service: the dashboard listens on the pod's loopback only; reach it with kubectl port-forward" -}}
{{- end -}}
{{- if and (hasKey .Values "bind") (ne (toString .Values.bind) "127.0.0.1") -}}
{{- fail "bind is fixed at 127.0.0.1: the dashboard listens on the pod's loopback only" -}}
{{- end -}}
{{- end -}}

{{/*
The Kiro stage, Region and the values derived from them, as JSON (read it with
include "kiro-crew.kiro" . | fromJson):
  stage, region       kiro.stage ("" is prod) and kiro.region, else the Region
                      of workloadIdentity.profileArn (arn:aws:codewhisperer:<region>:...)
  audience            the JWT-SVID audience Kiro checks:
                      https://runtime.<host>.kiroservice.kiro.aws.dev
  leaseUrl            tunnel.relay_lease_url: alpha and gamma lease from
                      https://management.<host>.kiroservice.kiro.aws.dev
  leaseRegion         tunnel.relay_lease_region: prod leases from Kiro Crew's
                      built-in URL for the Region, which covers only
                      kiroLeaseRegions
  runtime, controlPlane, endpointRegion
                      the seed settings/cli.json endpoints: set in alpha
                      and gamma, empty (the client defaults) in prod
<host> is <stage>-<region> in alpha and gamma and <region> in prod.
workloadIdentity.audience, relay.leaseUrl and kiroEndpoints win when set. A
value that needs the Region fails the render when there is none.
*/}}
{{- define "kiro-crew.kiroStages" -}}{{ list "alpha" "gamma" | toJson }}{{- end -}}
{{- define "kiro-crew.kiroLeaseRegions" -}}{{ list "eu-central-1" "eu-west-1" "us-east-1" | toJson }}{{- end -}}

{{- define "kiro-crew.kiro" -}}
{{- $kiro := .Values.kiro | default dict -}}
{{- $stage := $kiro.stage | default "" | toString -}}
{{- $stages := include "kiro-crew.kiroStages" . | fromJsonArray -}}
{{- if and $stage (not (and (regexMatch "^[a-z]+$" $stage) (has $stage $stages))) -}}
{{- fail (printf "kiro.stage must be empty (prod) or one of %s" (join ", " $stages)) -}}
{{- end -}}
{{- $region := $kiro.region | default "" | toString -}}
{{- $arn := .Values.workloadIdentity.profileArn | default "" | toString -}}
{{- $arnPattern := "^arn:aws:codewhisperer:([a-z0-9-]+):[0-9]{12}:profile/[A-Za-z0-9]+$" -}}
{{- if and (not $region) (regexMatch $arnPattern $arn) -}}
{{- $region = regexReplaceAll $arnPattern $arn "${1}" -}}
{{- end -}}
{{- if and $region (or (not (regexMatch "^[a-z]{2}(-[a-z]+)+-[0-9]+$" $region)) (regexMatch "^(cn|us-gov|us-iso|us-isob|eusc)-" $region)) -}}
{{- fail "kiro.region must be a Region of the aws partition, such as us-east-1" -}}
{{- end -}}
{{- $missing := "kiro.region is empty and workloadIdentity.profileArn names no Region (arn:aws:codewhisperer:<region>:<account>:profile/<id>): set kiro.region" -}}
{{- $host := ternary (printf "%s-%s" $stage $region) $region (ne $stage "") -}}
{{- $out := dict "stage" $stage "region" $region "audience" "" "leaseUrl" "" "leaseRegion" "" "runtime" "" "controlPlane" "" "endpointRegion" "" -}}
{{- if .Values.workloadIdentity.enabled -}}
{{- if .Values.workloadIdentity.audience -}}
{{- $_ := set $out "audience" .Values.workloadIdentity.audience -}}
{{- else if $region -}}
{{- $_ := set $out "audience" (printf "https://runtime.%s.kiroservice.kiro.aws.dev" $host) -}}
{{- else -}}
{{- fail $missing -}}
{{- end -}}
{{- end -}}
{{- if .Values.relay.enabled -}}
{{- if .Values.relay.leaseUrl -}}
{{- /* Kiro Crew sends the lease credential to a host name only on the default
https port, so another port would render cleanly and be refused at start.
The check covers host names other than localhost: an IP literal is either
loopback, which the client takes on any port, or refused on every port. */ -}}
{{- $leaseHost := (urlParse .Values.relay.leaseUrl).host -}}
{{- $leasePort := regexFind ":[0-9]+$" $leaseHost -}}
{{- $leaseName := regexReplaceAll ":[0-9]*$" $leaseHost "" | lower -}}
{{- if and $leasePort (ne $leasePort ":443") (not (regexMatch "^(localhost|[0-9.]+|\\[.*\\])$" $leaseName)) -}}
{{- fail (printf "relay.leaseUrl names port %s: Kiro Crew sends the lease credential only on the default https port (443)" (trimPrefix ":" $leasePort)) -}}
{{- end -}}
{{- $_ := set $out "leaseUrl" .Values.relay.leaseUrl -}}
{{- else if and (not $region) (or $stage (eq .Values.relay.credential.source "workloadIdentity")) -}}
{{- fail $missing -}}
{{- else if $stage -}}
{{- $_ := set $out "leaseUrl" (printf "https://management.%s.kiroservice.kiro.aws.dev" $host) -}}
{{- else if $region -}}
{{- $leaseRegions := include "kiro-crew.kiroLeaseRegions" . | fromJsonArray -}}
{{- if not (has $region $leaseRegions) -}}
{{- fail (printf "kiro.region %s has no built-in Kiro Crew lease service (it covers %s): set relay.leaseUrl" $region (join ", " $leaseRegions)) -}}
{{- end -}}
{{- $_ := set $out "leaseRegion" $region -}}
{{- end -}}
{{- end -}}
{{- $endpoints := .Values.kiroEndpoints | default dict -}}
{{- if $stage -}}
{{- if not $region -}}{{- fail $missing -}}{{- end -}}
{{- $_ := set $out "runtime" (printf "https://runtime.%s.kiroservice.kiro.aws.dev" $host) -}}
{{- $_ := set $out "controlPlane" (printf "https://management.%s.kiroservice.kiro.aws.dev" $host) -}}
{{- $_ := set $out "endpointRegion" $region -}}
{{- end -}}
{{- if $endpoints.runtime -}}{{- $_ := set $out "runtime" $endpoints.runtime -}}{{- end -}}
{{- if $endpoints.controlPlane -}}{{- $_ := set $out "controlPlane" $endpoints.controlPlane -}}{{- end -}}
{{- if $endpoints.region -}}
{{- $_ := set $out "endpointRegion" $endpoints.region -}}
{{- else if and (not $out.endpointRegion) (or $out.runtime $out.controlPlane) -}}
{{- $_ := set $out "endpointRegion" $region -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/* The sidecar's FetchJWTSVID request body: the audience only. */}}
{{- define "kiro-crew.svidRequest" -}}
{{- dict "audience" (list (include "kiro-crew.kiro" . | fromJson).audience) | toJson -}}
{{- end -}}

{{- define "kiro-crew.sidecarImage" -}}
{{ printf "%s@%s" .Values.workloadIdentity.sidecar.image.repository .Values.workloadIdentity.sidecar.image.digest }}
{{- end -}}

{{- define "kiro-crew.sidecarSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
runAsNonRoot: true
runAsUser: {{ .Values.workloadIdentity.sidecar.runAsUser }}
runAsGroup: 1000
capabilities:
  drop: ["ALL"]
seccompProfile:
  type: RuntimeDefault
{{- end -}}
