"""
Demo application that exposes realistic Prometheus metrics.
Set ANOMALY_MODE=true to simulate a traffic spike / memory leak for demo purposes.
"""

import os
import time
import math
import random
import threading
from flask import Flask, Response
from prometheus_client import (
    Counter, Histogram, Gauge, generate_latest,
    CONTENT_TYPE_LATEST, CollectorRegistry
)

app = Flask(__name__)
registry = CollectorRegistry()

ANOMALY_MODE = os.getenv("ANOMALY_MODE", "false").lower() == "true"

# ── Metrics ──────────────────────────────────────────────────────────────────
http_requests_total = Counter(
    "demo_http_requests_total",
    "Total HTTP requests",
    ["method", "endpoint", "status_code"],
    registry=registry,
)

http_request_duration_seconds = Histogram(
    "demo_http_request_duration_seconds",
    "HTTP request latency",
    ["endpoint"],
    buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0],
    registry=registry,
)

memory_usage_bytes = Gauge(
    "demo_memory_usage_bytes",
    "Simulated memory usage",
    registry=registry,
)

active_connections = Gauge(
    "demo_active_connections",
    "Simulated active connections",
    registry=registry,
)

error_rate = Gauge(
    "demo_error_rate",
    "Current error rate (0-1)",
    registry=registry,
)

cpu_usage_percent = Gauge(
    "demo_cpu_usage_percent",
    "Simulated CPU usage",
    registry=registry,
)

queue_depth = Gauge(
    "demo_queue_depth",
    "Background job queue depth",
    registry=registry,
)

# ── Background metric simulator ───────────────────────────────────────────────
def simulate_metrics():
    """
    Generates realistic time-series data with natural variation.
    When ANOMALY_MODE=true, injects a spike after 60 seconds.
    """
    start = time.time()
    anomaly_triggered = False

    while True:
        elapsed = time.time() - start
        hour_of_day = (elapsed / 3600) % 24  # simulated time-of-day pattern

        # Base traffic pattern — sine wave simulating business hours
        base_load = 0.3 + 0.4 * math.sin(math.pi * hour_of_day / 12)
        noise = random.gauss(0, 0.05)
        load = max(0.05, min(1.0, base_load + noise))

        # Inject anomaly after 60s for demo
        if ANOMALY_MODE and elapsed > 60 and not anomaly_triggered:
            anomaly_triggered = True

        anomaly_multiplier = 4.5 if (ANOMALY_MODE and anomaly_triggered) else 1.0

        # Update gauges
        memory_bytes = (200 * 1024 * 1024) + (load * 300 * 1024 * 1024 * anomaly_multiplier)
        memory_usage_bytes.set(memory_bytes + random.gauss(0, 1024 * 1024))

        connections = int(50 + load * 200 * anomaly_multiplier + random.gauss(0, 5))
        active_connections.set(max(0, connections))

        err_rate = 0.01 + (0.15 * anomaly_multiplier if anomaly_triggered and ANOMALY_MODE else 0)
        error_rate.set(min(1.0, err_rate + random.gauss(0, 0.005)))

        cpu = 20 + load * 40 * anomaly_multiplier + random.gauss(0, 3)
        cpu_usage_percent.set(max(0, min(100, cpu)))

        q_depth = int(load * 20 * anomaly_multiplier + random.gauss(0, 2))
        queue_depth.set(max(0, q_depth))

        # Simulate incoming requests
        req_count = int(load * 10 * anomaly_multiplier)
        for _ in range(req_count):
            endpoint = random.choice(["/api/users", "/api/orders", "/api/health"])
            latency = random.expovariate(1 / (0.05 + load * 0.2 * anomaly_multiplier))
            http_requests_total.labels("GET", endpoint, "200").inc()
            http_request_duration_seconds.labels(endpoint).observe(latency)

        if anomaly_triggered and ANOMALY_MODE:
            for _ in range(int(req_count * 0.15)):
                endpoint = random.choice(["/api/users", "/api/orders"])
                http_requests_total.labels("GET", endpoint, "500").inc()

        time.sleep(5)


@app.route("/metrics")
def metrics():
    return Response(generate_latest(registry), mimetype=CONTENT_TYPE_LATEST)


@app.route("/health")
def health():
    return {"status": "ok", "anomaly_mode": ANOMALY_MODE}


@app.route("/toggle-anomaly", methods=["POST"])
def toggle_anomaly():
    """Runtime toggle — useful for live demo without restart."""
    global ANOMALY_MODE
    ANOMALY_MODE = not ANOMALY_MODE
    return {"anomaly_mode": ANOMALY_MODE}


if __name__ == "__main__":
    t = threading.Thread(target=simulate_metrics, daemon=True)
    t.start()
    app.run(host="0.0.0.0", port=8000)
