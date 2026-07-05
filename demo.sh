#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# AI Observability POC — Demo Helper Script
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

DEMO_APP="http://localhost:8000"
AI_AGENT="http://localhost:5000"
PROMETHEUS="http://localhost:9090"
GRAFANA="http://localhost:3000"

header() { echo -e "\n\033[1;36m══════════════════════════════════════════\033[0m"; echo -e "\033[1;36m  $1\033[0m"; echo -e "\033[1;36m══════════════════════════════════════════\033[0m\n"; }
ok()     { echo -e "  \033[1;32m✓\033[0m $1"; }
info()   { echo -e "  \033[1;33m→\033[0m $1"; }

case "${1:-help}" in

  start)
    header "Starting AI Observability POC"
    if [ ! -f .env ]; then
      info ".env not found — using mock mode (no real LLM). Copy .env.example to .env to enable."
      cp .env.example .env
    fi
    docker compose up -d --build
    echo ""
    info "Waiting for services to be ready..."
    sleep 10
    ok "Prometheus  → $PROMETHEUS"
    ok "Grafana     → $GRAFANA  (admin/admin)"
    ok "Alertmanager→ http://localhost:9093"
    ok "AI Agent    → $AI_AGENT"
    ok "Demo App    → $DEMO_APP"
    echo ""
    info "Run './demo.sh status' to check health"
    info "Run './demo.sh anomaly on' to trigger alerts"
    ;;

  stop)
    header "Stopping POC"
    docker compose down
    ok "All containers stopped"
    ;;

  status)
    header "Service Status"
    echo "Demo App health:"
    curl -s "$DEMO_APP/health" | python3 -m json.tool 2>/dev/null || echo "  Not reachable"
    echo ""
    echo "AI Agent health:"
    curl -s "$AI_AGENT/health" | python3 -m json.tool 2>/dev/null || echo "  Not reachable"
    echo ""
    echo "Active Prometheus alerts:"
    curl -s "$PROMETHEUS/api/v1/alerts" | python3 -c "
import sys, json
d = json.load(sys.stdin)
alerts = d.get('data',{}).get('alerts',[])
if not alerts:
    print('  No active alerts')
for a in alerts:
    l = a.get('labels',{})
    print(f\"  [{l.get('severity','?').upper()}] {l.get('alertname','?')} — {a.get('state','?')}\")
" 2>/dev/null || echo "  Prometheus not reachable"
    ;;

  anomaly)
    MODE="${2:-on}"
    header "Anomaly Mode: $MODE"
    if [ "$MODE" = "on" ]; then
      info "Turning ON anomaly mode — expect alerts in ~1-2 minutes"
      curl -s -X POST "$DEMO_APP/toggle-anomaly" | python3 -m json.tool
      info "Watch logs: docker compose logs -f ai-agent"
      info "Grafana:    $GRAFANA/d/ai-obs-poc"
    else
      info "Turning OFF anomaly mode — metrics should normalise"
      curl -s -X POST "$DEMO_APP/toggle-anomaly" | python3 -m json.tool
    fi
    ;;

  test-ai)
    header "Firing a test alert through the AI Agent"
    curl -s -X POST "$AI_AGENT/test-analysis" | python3 -m json.tool
    ;;

  logs)
    SERVICE="${2:-ai-agent}"
    docker compose logs -f "$SERVICE"
    ;;

  clean)
    header "Cleaning up (removes volumes)"
    docker compose down -v
    ok "Done"
    ;;

  help|*)
    header "AI Observability POC — Demo Commands"
    echo "  ./demo.sh start          Start all services"
    echo "  ./demo.sh stop           Stop all services"
    echo "  ./demo.sh status         Show service health + active alerts"
    echo "  ./demo.sh anomaly on     Inject anomaly (triggers alerts)"
    echo "  ./demo.sh anomaly off    Stop anomaly injection"
    echo "  ./demo.sh test-ai        Fire a test alert through AI agent"
    echo "  ./demo.sh logs [svc]     Tail logs (default: ai-agent)"
    echo "  ./demo.sh clean          Stop and remove volumes"
    echo ""
    echo "  URLs after start:"
    echo "    Grafana      → $GRAFANA  (admin/admin)"
    echo "    Prometheus   → $PROMETHEUS"
    echo "    Alertmanager → http://localhost:9093"
    echo "    AI Agent     → $AI_AGENT"
    ;;

esac
