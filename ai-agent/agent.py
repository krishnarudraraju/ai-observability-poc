"""
AI Observability Agent
======================
Receives Alertmanager webhooks, enriches alerts with:
  - Prometheus metric context (recent values)
  - AI-generated root cause analysis and recommended actions
  - Grafana annotation (writes findings back to dashboards)

Supports any OpenAI-compatible API (OpenAI, Ollama, Azure OpenAI, OCI GenAI etc.)
"""

import json
import logging
import os
import time
from datetime import datetime

import requests
from flask import Flask, Response, jsonify, request
from openai import OpenAI
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST

# ── Config ────────────────────────────────────────────────────────────────────
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ai-agent")

OPENAI_API_KEY   = os.getenv("OPENAI_API_KEY", "")
OPENAI_BASE_URL  = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
LLM_MODEL        = os.getenv("LLM_MODEL", "gpt-4o-mini")
PROMETHEUS_URL    = os.getenv("PROMETHEUS_URL", "http://prometheus:9090")
GRAFANA_URL       = os.getenv("GRAFANA_URL", "http://grafana:3000")
GRAFANA_USER      = os.getenv("GRAFANA_USER", "admin")
GRAFANA_PASSWORD  = os.getenv("GRAFANA_PASSWORD", "admin")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")

app = Flask(__name__)

# ── Agent self-metrics ────────────────────────────────────────────────────────
alerts_received = Counter(
    "ai_agent_alerts_received_total", "Total alerts received", ["severity"]
)
alerts_analyzed = Counter(
    "ai_agent_alerts_analyzed_total", "Alerts successfully analyzed by AI", ["severity"]
)
analysis_duration = Histogram(
    "ai_agent_analysis_duration_seconds",
    "Time spent on AI analysis",
    buckets=[0.5, 1, 2, 5, 10, 30],
)

# ── LLM client (singleton) ────────────────────────────────────────────────────
_llm_client: OpenAI | None = None

def get_llm_client() -> OpenAI | None:
    global _llm_client
    if _llm_client is not None:
        return _llm_client
    if not OPENAI_API_KEY:
        logger.warning("OPENAI_API_KEY not set — AI analysis disabled (mock mode)")
        return None
    import httpx
    _llm_client = OpenAI(
        api_key=OPENAI_API_KEY,
        base_url=OPENAI_BASE_URL,
        http_client=httpx.Client(),  # explicit client avoids proxies kwarg issue
    )
    return _llm_client


# ── Prometheus helpers ────────────────────────────────────────────────────────
def query_prometheus(query: str, lookback: str = "5m") -> dict:
    """Execute an instant PromQL query and return parsed result."""
    try:
        resp = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query",
            params={"query": query},
            timeout=5,
        )
        resp.raise_for_status()
        return resp.json().get("data", {}).get("result", [])
    except Exception as e:
        logger.warning(f"Prometheus query failed ({query}): {e}")
        return []


def query_range(query: str, minutes: int = 10) -> list:
    """Execute a range query returning the last N minutes of data."""
    end = time.time()
    start = end - (minutes * 60)
    try:
        resp = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query_range",
            params={"query": query, "start": start, "end": end, "step": "30"},
            timeout=5,
        )
        resp.raise_for_status()
        return resp.json().get("data", {}).get("result", [])
    except Exception as e:
        logger.warning(f"Prometheus range query failed: {e}")
        return []


def gather_metric_context(alert_name: str, labels: dict) -> dict:
    """
    Pull relevant metric snapshots from Prometheus to provide the LLM
    with real numbers rather than just the alert payload.
    """
    context = {}

    # Generic queries that work for our demo app
    metric_queries = {
        "error_rate":         "demo_error_rate",
        "memory_mb":          "demo_memory_usage_bytes / 1024 / 1024",
        "cpu_percent":        "demo_cpu_usage_percent",
        "active_connections": "demo_active_connections",
        "queue_depth":        "demo_queue_depth",
        "req_rate_5m":        "rate(demo_http_requests_total[5m])",
        "p95_latency":        "histogram_quantile(0.95, rate(demo_http_request_duration_seconds_bucket[5m]))",
    }

    for key, query in metric_queries.items():
        results = query_prometheus(query)
        if results:
            # Sum all series into a single value for simplicity
            try:
                total = sum(float(r["value"][1]) for r in results)
                context[key] = round(total, 4)
            except (KeyError, ValueError):
                pass

    # Trend: check if memory has been growing
    mem_range = query_range("demo_memory_usage_bytes / 1024 / 1024", minutes=10)
    if mem_range:
        values = [float(v[1]) for v in mem_range[0].get("values", [])]
        if len(values) >= 2:
            context["memory_trend_mb_per_min"] = round(
                (values[-1] - values[0]) / 10, 2
            )

    return context


# ── Grafana annotation ────────────────────────────────────────────────────────
def post_grafana_annotation(alert_name: str, analysis: str, severity: str) -> bool:
    """Write AI findings back to Grafana as a dashboard annotation."""
    tag_color = {"critical": "red", "warning": "orange"}.get(severity, "blue")

    payload = {
        "time": int(time.time() * 1000),
        "tags": ["ai-analysis", severity, alert_name],
        "text": (
            f"<b>🤖 AI Analysis — {alert_name}</b><br>"
            + analysis.replace("\n", "<br>")
        ),
    }

    try:
        resp = requests.post(
            f"{GRAFANA_URL}/api/annotations",
            json=payload,
            auth=(GRAFANA_USER, GRAFANA_PASSWORD),
            timeout=5,
        )
        resp.raise_for_status()
        logger.info(f"Grafana annotation created for {alert_name}")
        return True
    except Exception as e:
        logger.warning(f"Failed to create Grafana annotation: {e}")
        return False


# ── Slack notification ───────────────────────────────────────────────────────
def send_slack(alert_name: str, severity: str, analysis: str, metric_context: dict) -> bool:
    """Send AI analysis to Slack with a structured Block Kit message."""
    if not SLACK_WEBHOOK_URL:
        return False

    severity_emoji = {"critical": "🔴", "warning": "🟡"}.get(severity, "🔵")

    # Build a concise metric summary line
    metrics_summary = " | ".join([
        f"Error: {metric_context.get('error_rate', 'N/A')}",
        f"CPU: {metric_context.get('cpu_percent', 'N/A')}%",
        f"Mem: {metric_context.get('memory_mb', 'N/A')}MB",
        f"P95: {metric_context.get('p95_latency', 'N/A')}s",
    ])

    payload = {
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"{severity_emoji} Alert: {alert_name} [{severity.upper()}]"
                }
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Severity:*\n{severity_emoji} {severity.upper()}"},
                    {"type": "mrkdwn", "text": f"*Service:*\nDemo App"},
                ]
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*📊 Live Metrics:*\n`{metrics_summary}`"}
            },
            {"type": "divider"},
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*🤖 AI Analysis:*\n{analysis[:2900]}"}
            },
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": f"🔗 <http://localhost:3000/d/ai-obs-poc|Open Grafana Dashboard>  •  Powered by {LLM_MODEL}"}
                ]
            }
        ]
    }

    try:
        resp = requests.post(SLACK_WEBHOOK_URL, json=payload, timeout=5)
        resp.raise_for_status()
        logger.info(f"Slack notification sent for {alert_name}")
        return True
    except Exception as e:
        logger.warning(f"Failed to send Slack notification: {e}")
        return False


# ── AI analysis ───────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """You are an expert Site Reliability Engineer (SRE) and DevOps specialist.
You analyze Prometheus/Grafana alerts and provide clear, actionable root cause analysis.
Keep your responses structured and concise — operators need to act fast.
Always base your analysis on the actual metric values provided."""

def build_user_prompt(alert: dict, metric_context: dict) -> str:
    labels      = alert.get("labels", {})
    annotations = alert.get("annotations", {})
    status      = alert.get("status", "firing")
    starts_at   = alert.get("startsAt", "unknown")

    context_lines = "\n".join(
        f"  • {k}: {v}" for k, v in metric_context.items()
    ) or "  (no metric data available)"

    return f"""
## Alert Details
- **Name**: {labels.get('alertname', 'Unknown')}
- **Severity**: {labels.get('severity', 'unknown')}
- **Status**: {status}
- **Service**: {labels.get('service', 'unknown')}
- **Started**: {starts_at}
- **Summary**: {annotations.get('summary', 'N/A')}
- **Description**: {annotations.get('description', 'N/A')}

## Current Metric Snapshot (from Prometheus)
{context_lines}

## Your Task
Provide a structured analysis with these sections:

### 🔍 Root Cause Assessment
2-3 sentences identifying the most likely cause based on the metrics above.

### 📋 Recommended Actions
Bullet list of immediate actions the on-call engineer should take, in priority order.

### 📊 What to Watch
Key metrics or dashboards to monitor to confirm resolution.

### ⚡ Quick Commands
Relevant commands to investigate further (adapt to context — kubectl, curl, etc.)
"""


def analyze_with_ai(alert: dict, metric_context: dict) -> str:
    """Call LLM to generate root cause analysis. Falls back to a mock if no API key."""
    client = get_llm_client()

    if client is None:
        # Mock response for demo without API key
        alert_name = alert.get("labels", {}).get("alertname", "Unknown")
        ctx = metric_context
        return f"""
### 🔍 Root Cause Assessment
Alert `{alert_name}` is firing. Based on the metric snapshot:
- Error rate: {ctx.get('error_rate', 'N/A')}
- Memory: {ctx.get('memory_mb', 'N/A')} MB
- CPU: {ctx.get('cpu_percent', 'N/A')}%
This appears to be a simulated anomaly from the demo application (AI analysis in mock mode — set OPENAI_API_KEY to enable real LLM analysis).

### 📋 Recommended Actions
- Check application logs for error patterns
- Verify recent deployments with `git log --oneline -5`
- Check memory usage trend over the last 30 minutes

### 📊 What to Watch
- `demo_error_rate` — should drop below 0.05
- `demo_memory_usage_bytes` — watch for continued growth

### ⚡ Quick Commands
```bash
# Check demo-app logs
docker compose logs demo-app --tail=50

# Toggle anomaly mode off
curl -X POST http://localhost:8000/toggle-anomaly
```
"""

    start = time.time()
    try:
        response = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user",   "content": build_user_prompt(alert, metric_context)},
            ],
            max_tokens=800,
            temperature=0.3,  # lower temp = more consistent, factual output
        )
        duration = time.time() - start
        analysis_duration.observe(duration)
        logger.info(f"LLM analysis completed in {duration:.1f}s using {LLM_MODEL}")
        return response.choices[0].message.content
    except Exception as e:
        logger.error(f"LLM call failed: {e}")
        return f"AI analysis failed: {e}\n\nMetric snapshot: {json.dumps(metric_context, indent=2)}"


# ── Webhook endpoint ──────────────────────────────────────────────────────────
@app.route("/webhook", methods=["POST"])
def webhook():
    """Receive Alertmanager webhook payload and process each alert."""
    payload = request.get_json(force=True, silent=True) or {}
    incoming_alerts = payload.get("alerts", [])

    if not incoming_alerts:
        return jsonify({"status": "ok", "processed": 0}), 200

    logger.info(f"Received {len(incoming_alerts)} alert(s)")
    processed = []

    for alert in incoming_alerts:
        labels   = alert.get("labels", {})
        severity = labels.get("severity", "unknown")
        name     = labels.get("alertname", "Unknown")
        status   = alert.get("status", "firing")

        alerts_received.labels(severity=severity).inc()

        logger.info(f"Processing alert: {name} [{severity}] status={status}")

        # Skip LLM analysis for resolved alerts — just log and annotate
        if status == "resolved":
            post_grafana_annotation(name, f"✅ Alert resolved: {name}", severity)
            processed.append({"alert": name, "severity": severity, "status": status})
            continue

        # Gather live metric context from Prometheus
        metric_context = gather_metric_context(name, labels)
        logger.debug(f"Metric context for {name}: {metric_context}")

        # AI analysis (only for firing alerts)
        analysis = analyze_with_ai(alert, metric_context)
        alerts_analyzed.labels(severity=severity).inc()

        # Write annotation to Grafana
        post_grafana_annotation(name, analysis, severity)

        # Send to Slack
        send_slack(name, severity, analysis, metric_context)

        # Log summary to stdout (visible in docker compose logs)
        separator = "─" * 60
        logger.info(f"\n{separator}\n🚨 ALERT: {name} | {severity} | {status}\n{separator}\n{analysis}\n{separator}")

        processed.append({
            "alert": name,
            "severity": severity,
            "status": status,
            "metric_context": metric_context,
            "analysis_preview": analysis[:200] + "..." if len(analysis) > 200 else analysis,
        })

    return jsonify({"status": "ok", "processed": len(processed), "alerts": processed}), 200


# ── Status / debug endpoints ───────────────────────────────────────────────────
@app.route("/health", methods=["GET"])
def health():
    return jsonify({
        "status": "healthy",
        "llm_enabled": bool(OPENAI_API_KEY),
        "llm_model":   LLM_MODEL,
        "prometheus":  PROMETHEUS_URL,
        "grafana":     GRAFANA_URL,
    })


@app.route("/test-analysis", methods=["POST"])
def test_analysis():
    """
    Manual test endpoint — fire a fake alert to see AI response.
    Usage: curl -X POST http://localhost:5000/test-analysis
    """
    fake_alert = {
        "status": "firing",
        "labels": {
            "alertname": "HighErrorRate",
            "severity": "warning",
            "service": "demo-app",
        },
        "annotations": {
            "summary": "High error rate detected",
            "description": "Error rate is 12% (threshold: 5%)",
        },
        "startsAt": datetime.utcnow().isoformat() + "Z",
    }

    metric_context = gather_metric_context("HighErrorRate", fake_alert["labels"])
    analysis = analyze_with_ai(fake_alert, metric_context)

    return jsonify({
        "alert": fake_alert,
        "metric_context": metric_context,
        "analysis": analysis,
    })


@app.route("/metrics", methods=["GET"])
def metrics():
    """Expose agent's own Prometheus metrics."""
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


if __name__ == "__main__":
    logger.info(f"AI Agent starting — model={LLM_MODEL}, llm_enabled={bool(OPENAI_API_KEY)}")
    app.run(host="0.0.0.0", port=5000, debug=False)
