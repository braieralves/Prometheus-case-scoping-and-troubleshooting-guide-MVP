"""Ranks probable causes from the scenario, the signals the engineer gave, and evidence from the diagnostic script."""
from __future__ import annotations

from dataclasses import dataclass, field

from .i18n import _
from .knowledge import playbook

FLAG_LABELS = {
    "oomkill": "OOMKilled pods", "crashloop": "CrashLoopBackOff pods", "restarts": "pod restarts", "after_scale": "a recent scale-up",
    "intermittent": "intermittent data", "throttle": "throttling or quota", "more_series": "an increase in series or ingestion",
    "private_network": "a private or locked-down network", "ampls": "Private Link / AMPLS", "firewall_proxy": "a firewall, NSG or proxy",
    "https_proxy": "an HTTP(S) proxy", "conn_refused": "connection errors", "error_403": "403 / InvalidAccess errors", "error_404": "404 errors",
    "auth": "authentication or token errors", "no_config_present": "'No configuration present for the AKS resource'", "after_change": "a change right before it started",
    "enable": "a fresh enablement", "workspace_switch": "a workspace change", "config_change": "settings ConfigMap or default-target changes",
    "minimal": "the minimal ingestion profile or keep lists", "node_job": "the node job", "labels_missing": "missing labels", "metric_specific": "a specific metric",
    "custom_cfg": "custom scrape configuration", "podmonitor": "PodMonitor", "servicemonitor": "ServiceMonitor", "config_error": "configuration errors",
    "basic_auth": "an endpoint with authentication", "scrape_failed": "a target that is down", "arc": "Arc-enabled Kubernetes", "windows": "Windows nodes",
    "grafana_only": "data that exists in the workspace but is not visible", "ad_block": "browser extensions", "case": "label case sensitivity",
    "default_ok": "default metrics that are flowing", "quota_alert": "an ingestion limit alert, 429 errors or dropped events", "limit_increase": "a request to raise the limits",
    "high_cardinality": "high cardinality (many time series)", "shared_workspace": "several clusters sending to one workspace", "volume_growth": "growth in ingestion volume or cost",
    "scrape_interval": "the scrape interval",
}


@dataclass
class Ranked:
    id: str
    title: str
    score: float
    signals: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)


def flag_label(flag: str) -> str:
    return _(FLAG_LABELS[flag]) if flag in FLAG_LABELS else flag


def rank(scenario: str, flags: set[str], evidence: dict[str, list[str]] | None = None, limit: int | None = None) -> list[Ranked]:
    evidence = evidence or {}
    results: list[Ranked] = []
    for hypothesis in playbook()["hypotheses"]:
        score = float(hypothesis["weights"].get(scenario, 0))
        signals: list[str] = []
        for flag, weight in hypothesis.get("boost", {}).items():
            if flag in flags:
                score += weight
                signals.append(flag_label(flag))
        notes = evidence.get(hypothesis["id"], [])
        score += 3.0 * len(notes)
        if score > 0:
            results.append(Ranked(hypothesis["id"], hypothesis["title"], score, signals, notes, hypothesis))
    results.sort(key=lambda item: item.score, reverse=True)
    return results[:limit] if limit else results
