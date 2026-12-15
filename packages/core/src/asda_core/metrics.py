"""轻量 Prometheus 指标注册表（无外部依赖，线程安全）。"""

from __future__ import annotations

import threading
from collections import defaultdict


def _escape_label(val: str) -> str:
    return val.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    pairs = ",".join(f'{k}="{_escape_label(v)}"' for k, v in sorted(labels.items()))
    return f"{{{pairs}}}"


class MetricsRegistry:
    """进程内指标计数器，输出 Prometheus text exposition format (0.0.4)。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_requests: dict[tuple[str, str, str], int] = defaultdict(int)
        self._http_duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self._http_duration_count: dict[tuple[str, str], int] = defaultdict(int)
        self._pipeline_cases: dict[tuple[str, str, str], int] = defaultdict(int)
        self._risk_gates: dict[str, int] = defaultdict(int)
        self._actions: dict[tuple[str, str], int] = defaultdict(int)
        self._security_events: dict[str, int] = defaultdict(int)

    def reset(self) -> None:
        with self._lock:
            self._http_requests.clear()
            self._http_duration_sum.clear()
            self._http_duration_count.clear()
            self._pipeline_cases.clear()
            self._risk_gates.clear()
            self._actions.clear()
            self._security_events.clear()

    def inc_http(self, method: str, path: str, status: int, duration_s: float) -> None:
        with self._lock:
            self._http_requests[(method, path, str(status))] += 1
            self._http_duration_sum[(method, path)] += max(0.0, duration_s)
            self._http_duration_count[(method, path)] += 1

    def inc_case(self, band: str, mode: str, status: str) -> None:
        with self._lock:
            self._pipeline_cases[(band, mode, status)] += 1

    def inc_gate(self, gate: str) -> None:
        with self._lock:
            self._risk_gates[gate] += 1

    def inc_action(self, action: str, status: str) -> None:
        with self._lock:
            self._actions[(action, status)] += 1

    def inc_security_event(self, kind: str) -> None:
        with self._lock:
            self._security_events[kind] += 1

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            lines.append("# HELP asda_http_requests_total Total HTTP requests handled by ASDA API")
            lines.append("# TYPE asda_http_requests_total counter")
            for (method, path, status), count in sorted(self._http_requests.items()):
                lbl = _fmt_labels({"method": method, "path": path, "status": status})
                lines.append(f"asda_http_requests_total{lbl} {count}")

            lines.append("# HELP asda_http_request_duration_seconds_sum Total HTTP request duration in seconds")
            lines.append("# TYPE asda_http_request_duration_seconds_sum counter")
            for (method, path), total in sorted(self._http_duration_sum.items()):
                lbl = _fmt_labels({"method": method, "path": path})
                lines.append(f"asda_http_request_duration_seconds_sum{lbl} {total:.6f}")

            lines.append("# HELP asda_http_request_duration_seconds_count Total timed HTTP requests")
            lines.append("# TYPE asda_http_request_duration_seconds_count counter")
            for (method, path), cnt in sorted(self._http_duration_count.items()):
                lbl = _fmt_labels({"method": method, "path": path})
                lines.append(f"asda_http_request_duration_seconds_count{lbl} {cnt}")

            lines.append("# HELP asda_pipeline_cases_total Total cases processed by pipeline")
            lines.append("# TYPE asda_pipeline_cases_total counter")
            for (band, mode, status), count in sorted(self._pipeline_cases.items()):
                lbl = _fmt_labels({"band": band, "mode": mode, "status": status})
                lines.append(f"asda_pipeline_cases_total{lbl} {count}")

            lines.append("# HELP asda_risk_gate_hits_total Total risk hard-gate hits")
            lines.append("# TYPE asda_risk_gate_hits_total counter")
            for gate, count in sorted(self._risk_gates.items()):
                lbl = _fmt_labels({"gate": gate})
                lines.append(f"asda_risk_gate_hits_total{lbl} {count}")

            lines.append("# HELP asda_actions_executed_total Total downstream actions executed")
            lines.append("# TYPE asda_actions_executed_total counter")
            for (action, status), count in sorted(self._actions.items()):
                lbl = _fmt_labels({"action": action, "status": status})
                lines.append(f"asda_actions_executed_total{lbl} {count}")

            lines.append("# HELP asda_security_events_total Total security/guardrail/fallback events")
            lines.append("# TYPE asda_security_events_total counter")
            for kind, count in sorted(self._security_events.items()):
                lbl = _fmt_labels({"kind": kind})
                lines.append(f"asda_security_events_total{lbl} {count}")

        return "\n".join(lines) + "\n"


metrics = MetricsRegistry()
