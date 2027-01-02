{{- define "bloodstream.name" -}}
{{- if contains "bloodstream" .Release.Name }}{{ .Release.Name | trunc 40 | trimSuffix "-" }}{{ else }}{{ printf "%s-bloodstream" (.Release.Name | trunc 28 | trimSuffix "-") }}{{ end }}
{{- end }}

{{- define "bloodstream.selector" -}}
app.kubernetes.io/name: bloodstream
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "bloodstream.labels" -}}
{{ include "bloodstream.selector" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "bloodstream.image" -}}
{{ .Values.image.repository }}{{ if .Values.image.digest }}@{{ .Values.image.digest }}{{ else }}:{{ .Values.image.tag | default .Chart.AppVersion }}{{ end }}
{{- end }}

{{- /* The address of member i. */ -}}
{{- define "bloodstream.host" -}}
{{- $name := include "bloodstream.name" .root -}}
{{ $name }}-{{ .i }}.{{ $name }}-peers.{{ .root.Release.Namespace }}.svc.{{ .root.Values.clusterDomain }}:7433
{{- end }}

{{- define "bloodstream.cluster" -}}
{{- $all := list }}
{{- range $i := until (int .Values.replicas) }}
{{- $all = append $all (printf "%s-%d=%s" (include "bloodstream.name" $) $i (include "bloodstream.host" (dict "root" $ "i" $i))) }}
{{- end }}
{{- join "," $all }}
{{- end }}

{{- /* What clients pass with -s. */ -}}
{{- define "bloodstream.servers" -}}
{{- $all := list }}
{{- range $i := until (int .Values.replicas) }}
{{- $all = append $all (include "bloodstream.host" (dict "root" $ "i" $i)) }}
{{- end }}
{{- join "," $all }}
{{- end }}

{{- define "bloodstream.maxBytes" -}}
{{- if ne (toString .Values.server.maxBytes) "" }}{{ int64 .Values.server.maxBytes }}
{{- else }}
{{- $size := .Values.persistence.size }}
{{- $n := int64 (regexFind "^[0-9]+" $size) }}
{{- $mi := dict "Mi" 1 "Gi" 1024 "Ti" 1048576 }}
{{- div (mul $n (get $mi (regexFind "[A-Z]i$" $size)) 1048576 8) 10 }}
{{- end }}
{{- end }}

{{- /* What the pods of the jobs have in common with the members. */ -}}
{{- define "bloodstream.jobPod" -}}
automountServiceAccountToken: false
enableServiceLinks: false
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{- toYaml . | nindent 2 }}
{{- end }}
securityContext:
  runAsNonRoot: true
  runAsUser: 65532
  runAsGroup: 65532
  fsGroup: 65532
  fsGroupChangePolicy: OnRootMismatch
  seccompProfile:
    type: RuntimeDefault
{{- with .Values.nodeSelector }}
nodeSelector: {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations: {{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}

{{- define "bloodstream.jobContainer" -}}
resources: {{- toYaml .Values.backup.resources | nindent 2 }}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: [ALL]
{{- end }}
