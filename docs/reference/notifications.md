# Notifications

When something the contract cares about happens — rows quarantined, an SLO breached, a schema change — OLC can emit a notification. Notifications (`Notification`) are declared inline wherever an event originates: on `quarantine`, and alongside SLOs.

!!! abstract "Powered by"
    `Notification` is a **Pydantic** model. The reference framework delivers to each channel with the appropriate transport — SMTP for email, an incoming-webhook `POST` (via **requests**) for Slack/Teams/webhooks. Message bodies are rendered from templates (Jinja-style) with a per-event context.

## Shape

```yaml
quarantine:
  enabled: true
  notifications_enabled: true
  notifications:
    - type: slack
      target: "#data-alerts"
      on_events: [quarantine, failure]
      subject_template: "⚠️ {{ contract.title }}: {{ event }}"
      message_template: "{{ message }} (table {{ contract.dataset }}, run {{ run_id }})"
    - type: email
      targets: ["data-oncall@example.com", "owner@example.com"]
      on_events: [slo_breach]
      body_template_file: "templates/slo_breach.html"
```

## Fields

| `Notification` field | Purpose |
|---|---|
| `type` | Channel: `slack`, `email`, `teams`, `webhook`, … |
| `target` | A single destination (channel, address, URL). |
| `targets` | Multiple destinations. |
| `on_events` | Which events trigger this notification (see below). |
| `subject_template` / `subject_template_file` | Subject line — inline or from a file. |
| `message_template` / `message_template_file` | Short message body — inline or file. |
| `body_template` / `body_template_file` | Rich/HTML body — inline or file. |
| `template_context` | Extra key/values merged into the render context. |

## Events

`on_events` scopes a notification to the things worth paging about. Use these names exactly. In a `_domain.yaml` or `_system.yaml` a name OLC does not know is refused; in a contract it is accepted but never fires:

| Event | Fires when |
|---|---|
| `quarantine` | Rows were quarantined this run. |
| `failure` | A dataset-level rule failed. |
| `slo_breach` | A freshness / availability / row-count SLO was missed. |
| `schema_drift` | Incoming schema diverged from the contract. |
| `success` | The run completed (for heartbeats). LakeLogic Core accepts this name but does not send it. |

## Templating

Subject/message/body are templates rendered with an event context — `event`, `message` (what happened, with the counts and rules), `subject`, `run_id`, `engine`, `environment`, `contract.title`, `contract.version`, `contract.owner`, `contract.dataset`, `contract.domain`, `contract.system`, `contract.layer`, and anything in `template_context`. Inline templates are convenient; `*_template_file` variants keep long/HTML bodies out of the YAML. This one is in a `_domain.yaml`, where it covers every contract of the domain:

```yaml
notifications:
  - type: email
    targets: ["governance@example.com"]
    on_events: [schema_drift]
    subject_template: "Schema change in {{ contract.domain }}/{{ contract.system }}: {{ contract.title }}"
    body_template_file: "templates/schema_change.html"
    template_context: { runbook: "https://wiki/runbooks/schema-change" }
```

## Where notifications attach

- **Quarantine** — `quarantine.notifications[]`, gated by `notifications_enabled` and `strict_notifications`. See [Validation & Quality](quality.md#quarantine).
- **SLOs** — a breach of any [service level](slo.md) can raise a notification.
- **Control plane** — in the [LakeLogic](https://www.lakelogic.io) framework, these same events also drive incidents, dashboards, and Zeus (agentic diagnosis) — the contract declares *what* to alert on; the platform decides *how far* to escalate.

!!! tip "Keep secrets out of the contract"
    Webhook URLs and SMTP credentials are environment configuration, not contract content. Reference them via env/secret settings on the framework; the contract only names the *channel* and *event*, so it stays safe to commit and share.
