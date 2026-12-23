{{- define "runnerPool.name" -}}
{{- .Release.Name | trunc 50 | trimSuffix "-" -}}
{{- end -}}

{{- define "runnerPool.secret" -}}
{{- default (printf "%s-tokens" (include "runnerPool.name" .)) .Values.existingSecret -}}
{{- end -}}

{{- define "runnerPool.labels" -}}
app.kubernetes.io/name: kirocrew-runner
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{- define "runnerPool.selector" -}}
app.kubernetes.io/name: kirocrew-runner
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "runnerPool.scaleUrl" -}}
{{- printf "%s/runner/v1/pools/%s/scale" (trimSuffix "/" .Values.server) .Values.poolId -}}
{{- end -}}

{{/* The runner pod; `deployment` adds --protect=kubernetes and its service account. */}}
{{- define "runnerPool.podSpec" -}}
{{- with .Values.nodeSelector }}
nodeSelector: {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations: {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.affinity }}
affinity: {{- toYaml . | nindent 2 }}
{{- end }}
securityContext:
  runAsNonRoot: true
  runAsUser: 1000
  fsGroup: 1000
  seccompProfile:
    type: RuntimeDefault
containers:
  - name: runner
    image: {{ .Values.image | quote }}
    imagePullPolicy: {{ .Values.imagePullPolicy }}
    command: ["tini", "--", "kirocrew", "server", "runner"]
    args:
      - --server={{ .Values.server }}
      - --engine=none
      - --ephemeral
      {{- if eq .Values.mode "deployment" }}
      - --protect=kubernetes
      {{- end }}
      - --name=$(POD_NAME)
      - --state-dir=/work/runner
    env:
      - name: POD_NAME
        valueFrom:
          fieldRef:
            fieldPath: metadata.name
      - name: KIROCREW_SERVER_ENROLLMENT_TOKEN
        valueFrom:
          secretKeyRef:
            name: {{ include "runnerPool.secret" . }}
            key: enrollment-token
    securityContext:
      allowPrivilegeEscalation: false
      capabilities:
        drop: ["ALL"]
    resources: {{- toYaml .Values.resources | nindent 6 }}
    volumeMounts:
      - name: work
        mountPath: /work
volumes:
  - name: work
    ephemeral:
      volumeClaimTemplate:
        spec:
          accessModes: ["ReadWriteOnce"]
          {{- with .Values.storage.storageClassName }}
          storageClassName: {{ . }}
          {{- end }}
          resources:
            requests:
              storage: {{ .Values.storage.size }}
{{- end -}}
