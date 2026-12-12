"""
Concurrent HTTP Load Test for the AI Tutor Platform Backend.
Measures throughput (RPS), p50/p95/p99 latency, and error rate across core endpoints.
Usage:
    python mlops/load_test.py --url http://127.0.0.1:8000 --requests 120 --concurrency 12
"""

import argparse
import asyncio
import json
import os
import statistics
import time
from pathlib import Path

import httpx


ENDPOINTS = [
    ("GET", "/health", None),
    ("GET", "/api/documents/list", None),
    ("GET", "/api/analytics/mastery/default_student", None),
    ("GET", "/api/study-plan/default_student", None),
    ("GET", "/api/mlops/experiments", None),
    ("POST", "/api/quiz/generate", {"num_questions": 5, "difficulty": "medium", "include_handwritten": True}),
]


async def run_load_test(base_url: str, total_requests: int, concurrency: int) -> dict:
    semaphore = asyncio.Semaphore(concurrency)
    latencies_ms = []
    status_counts = {}
    errors = 0

    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        async def worker(idx: int):
            nonlocal errors
            method, path, payload = ENDPOINTS[idx % len(ENDPOINTS)]
            async with semaphore:
                t0 = time.perf_counter()
                try:
                    if method == "GET":
                        resp = await client.get(path)
                    else:
                        resp = await client.post(path, json=payload)
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(elapsed)
                    status_counts[resp.status_code] = status_counts.get(resp.status_code, 0) + 1
                    if resp.status_code >= 400:
                        errors += 1
                except Exception:
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(elapsed)
                    errors += 1

        wall_start = time.perf_counter()
        await asyncio.gather(*(worker(i) for i in range(total_requests)))
        wall_sec = time.perf_counter() - wall_start

    sorted_lat = sorted(latencies_ms)
    n = len(sorted_lat)
    p50 = sorted_lat[int(0.50 * (n - 1))] if n else 0.0
    p95 = sorted_lat[int(0.95 * (n - 1))] if n else 0.0
    p99 = sorted_lat[int(0.99 * (n - 1))] if n else 0.0

    results = {
        "target_url": base_url,
        "total_requests": total_requests,
        "concurrency": concurrency,
        "wall_time_sec": round(wall_sec, 3),
        "throughput_rps": round(total_requests / max(wall_sec, 0.001), 2),
        "error_count": errors,
        "error_rate_pct": round((errors / max(1, total_requests)) * 100.0, 2),
        "status_counts": status_counts,
        "latency_ms": {
            "min": round(min(sorted_lat), 2) if n else 0.0,
            "avg": round(statistics.mean(sorted_lat), 2) if n else 0.0,
            "p50": round(p50, 2),
            "p95": round(p95, 2),
            "p99": round(p99, 2),
            "max": round(max(sorted_lat), 2) if n else 0.0,
        },
    }
    return results


def main():
    parser = argparse.ArgumentParser(description="Load test AI Tutor Platform API")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Backend base URL")
    parser.add_argument("--requests", type=int, default=120, help="Total HTTP requests")
    parser.add_argument("--concurrency", type=int, default=12, help="Max concurrent workers")
    args = parser.parse_args()

    results = asyncio.run(run_load_test(args.url, args.requests, args.concurrency))
    out_path = Path(__file__).resolve().parent.parent / "data" / "models" / "load_test_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print(json.dumps(results, indent=2))
    print(f"\nSaved load test results to {out_path}")


if __name__ == "__main__":
    main()
