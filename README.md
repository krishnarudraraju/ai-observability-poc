# AI Observability POC

> **Prometheus + Grafana + AI** — a self-contained demo that shows how AI enriches observability alerts with root cause analysis, written back as Grafana annotations.

## Architecture

```
┌─────────────┐   metrics    ┌──────────────┐   evaluate   ┌──────────────┐
│  Demo App   │ ───────────► │  Prometheus  │ ───────────► │ Alertmanager │
│ (Flask +    │              │              │              │              │
│  metrics)   │              └──────────────┘              └──────┬───────┘
└─────────────┘                     │                             │ webhook
                                    │ annotations                 ▼
                              ┌─────▼────────┐           ┌──────────────┐
                              │   Grafana    │◄──────────│   AI Agent   │
                              │  Dashboards  │           │  (LLM RCA)   │
                              └─────────────┘           └──────────────┘
```

**What each component does:**

| Component | Role |
|-----------|------|
| **Demo App** | Generates realistic metrics with a toggle to inject anomalies |
| **Prometheus** | Scrapes metrics, evaluates alert rules |
| **Alertmanager** | Groups and routes alerts to the AI Agent via webhook |
| **AI Agent** | Pulls live metric context → calls LLM → writes Grafana annotation |
| **Grafana** | Dashboards with AI findings shown as annotations on charts |

## Quick Start

### 1. Prerequisites

```bash
docker --version    # Docker 24+
docker compose version  # Compose v2
```

### 2. Configure (optional — works without API key in mock mode)

```bash
cp .env.example .env
# Edit .env and set OPENAI_API_KEY=sk-...
```

Works with any OpenAI-compatible provider:
- **OpenAI** — set key, use `gpt-4o-mini` (cheapest) or `gpt-4o`
- **Ollama (local)** — see `.env.example` for config, no API key needed
- **No key** — mock mode, shows analysis structure without real LLM

### 3. Start

```bash
./demo.sh start
```

Services:
| URL | Service |
|-----|---------|
| http://localhost:3000 | Grafana (admin/admin) |
| http://localhost:9090 | Prometheus |
| http://localhost:9093 | Alertmanager |
| http://localhost:5000 | AI Agent |
| http://localhost:8000 | Demo App |

### 4. Trigger the demo

```bash
# Inject anomaly — metrics spike, alerts fire in ~1 minute
./demo.sh anomaly on

# Watch AI agent process alerts in real time
./demo.sh logs ai-agent

# Check what alerts are firing
./demo.sh status

# Open Grafana → AI Observability POC dashboard
# Look for red vertical annotation lines = AI findings
open http://localhost:3000/d/ai-obs-poc

# Test the AI agent directly (no need to wait for alert)
./demo.sh test-ai

# Return metrics to normal
./demo.sh anomaly off
```

### 5. Stop

```bash
./demo.sh stop       # keep volumes
./demo.sh clean      # remove volumes too
```

---

## Key Demo Moments

### Anomaly Detection via Alert Rules

`prometheus/rules.yml` shows several alert patterns:

```yaml
# Classic threshold
- alert: HighErrorRate
  expr: demo_error_rate > 0.05

# Memory growth rate (memory leak detection)
- alert: MemoryLeakSuspected
  expr: |
    (demo_memory_usage_bytes - demo_memory_usage_bytes offset 10m)
    / demo_memory_usage_bytes offset 10m > 0.30

# Traffic spike vs. baseline (primitive anomaly detection)
- alert: TrafficSpike
  expr: |
    rate(demo_http_requests_total[2m])
      > 3 * avg_over_time(rate(demo_http_requests_total[2m])[10m:1m])

# Predictive — predict_linear example
# predict_linear(node_filesystem_avail_bytes[1h], 6 * 3600) < 0
```

### AI Root Cause Analysis

The AI Agent (`ai-agent/agent.py`):
1. Receives the Alertmanager webhook payload
2. Queries Prometheus for current metric values (error rate, memory, CPU, latency, queue depth)
3. Builds a structured prompt with real numbers
4. Calls LLM with `temperature=0.3` for consistent, factual output
5. Logs full analysis to stdout
6. Posts a Grafana annotation so findings appear on the dashboard

### Grafana Annotations

On the dashboard, vertical lines mark when AI analysis ran. Click them to read the RCA inline.

---

## Extending the POC

### Use Ollama (free, local)

```bash
# Install ollama and pull a model
brew install ollama
ollama pull llama3

# Update .env
OPENAI_API_KEY=ollama
OPENAI_BASE_URL=http://host.docker.internal:11434/v1
LLM_MODEL=llama3
```

### Add Kubernetes context

Extend `ai-agent/agent.py` to add a `gather_k8s_context()` function using the `kubernetes` Python client — same pattern as the existing `alert-agent` in this repo.

### Add Slack notifications

```python
import requests

def send_slack(webhook_url, alert_name, analysis):
    requests.post(webhook_url, json={
        "blocks": [
            {"type": "header", "text": {"type": "plain_text", "text": f"🚨 {alert_name}"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": analysis}}
        ]
    })
```

---

## Article Alignment

This POC demonstrates every concept from the DevOps article:

| Article Section | POC Implementation |
|---|---|
| Static threshold alerts | `prometheus/rules.yml` — HighErrorRate, HighCPUUsage |
| Predictive alerting | `predict_linear()` example in rules (commented, ready to enable) |
| Memory leak detection | MemoryLeakSuspected alert using offset operator |
| Traffic spike detection | TrafficSpike alert using avg_over_time baseline |
| LLM alert enrichment | `ai-agent/agent.py` — full webhook → LLM → annotation flow |
| Grafana annotations | AI findings written back via Grafana REST API |
| Alert inhibition | Alertmanager config — critical suppresses warning for same service |
| Agent self-metrics | AI agent exposes its own Prometheus metrics |
