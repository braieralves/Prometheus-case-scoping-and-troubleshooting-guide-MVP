"""Turns the support engineer's free text into entities, flags and a scenario classification."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from . import i18n

_ID_TAIL = r"[^/\s'\"`,;)\]]+"
AKS_ID = re.compile(rf"/subscriptions/[^/\s]+/resourcegroups/[^/\s]+/providers/microsoft\.containerservice/managedclusters/{_ID_TAIL}", re.I)
ARC_ID = re.compile(rf"/subscriptions/[^/\s]+/resourcegroups/[^/\s]+/providers/microsoft\.kubernetes/connectedclusters/{_ID_TAIL}", re.I)
AMW_ID = re.compile(rf"/subscriptions/[^/\s]+/resourcegroups/[^/\s]+/providers/microsoft\.monitor/accounts/{_ID_TAIL}", re.I)
DCR_ID = re.compile(rf"/subscriptions/[^/\s]+/resourcegroups/[^/\s]+/providers/microsoft\.insights/datacollectionrules/{_ID_TAIL}", re.I)
_RESOURCE_SEGMENT = r"[^/\s'\"`,;()\[\]{}<>\\|?#:]+"
_PROVIDER_PATH = rf"/providers/{_RESOURCE_SEGMENT}(?:/{_RESOURCE_SEGMENT}/{_RESOURCE_SEGMENT})+"
RESOURCE_ID = re.compile(rf"/subscriptions/{_RESOURCE_SEGMENT}(?:/resourcegroups/{_RESOURCE_SEGMENT})?(?:{_PROVIDER_PATH})?|{_PROVIDER_PATH}", re.I)
GUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
METRIC_NAME = re.compile(r"(?<![\w/.-])([a-z][a-z0-9]*(?:_[a-z0-9]+){1,}|[a-z][a-z0-9]*:[a-z0-9_:]+)(?![\w/.-])")
BACKTICKED = re.compile(r"`([A-Za-z_:][\w:]{3,})`")
JOB_EQ = re.compile(r"\bjob\s*[=:]\s*[\"'`]?([\w\-/]+)", re.I)
JOB_NAMED = re.compile(r"\bjobs?\s+(?:named|called)\s+[\"'`]?([\w\-/]+)", re.I)
DEFAULT_JOBS = ["kubelet", "cadvisor", "kube-state-metrics", "kubestate", "ksm", "coredns", "kube-proxy", "kubeproxy", "apiserver",
                "nodeexporter", "node-exporter", "windows-exporter", "node"]
NOT_METRICS = {"ama_metrics", "kube_system", "node_pool", "private_link", "in_cluster", "data_collection", "scrape_config", "scrape_interval",
               "up_query", "case_number", "support_topic", "azure_monitor", "node_pools", "managed_prometheus"}

FLAGS: dict[str, str] = {
    "oomkill": r"oom ?kill|exit code 137|out of memory",
    "crashloop": r"crash ?loop|crashing|keeps crashing",
    "restarts": r"restart",
    "after_scale": r"scale[ds]? (up|out)|autoscal|scaled",
    "intermittent": r"intermittent|come and go|appear and disappear|appears and disappears|gaps?\b|sometimes|flapping|on and off",
    "throttle": r"throttl|quota|over 100|100 ?%|limit (reached|exceeded)|utili[sz]ation",
    "more_series": r"cardinality|more series|increase in (ingestion|metrics)|ingestion increase",
    "quota_alert": r"limit alert|ingestion (limit )?alert|approaching (the )?(ingestion )?limit|\b429\b|too many requests|events dropped|samples dropped",
    "limit_increase": r"(increase|raise|higher|bigger|more)( the| our| its)?( ingestion| managed prometheus| workspace| amw)?( limits?| quota)|limit (increase|request)|quota increase",
    "high_cardinality": r"high[- ]cardinality|cardinality (explosion|spike|issue|problem)|too many (time ?series|series|labels)|(millions?|thousands?) of (time ?series|series)|unbounded label|label (explosion|churn)|series churn|active time ?series",
    "shared_workspace": r"(multiple|several|many|other|all) clusters?\b.{0,40}(same|one|single|shared) (azure monitor )?workspace|(same|one|single|shared) (azure monitor )?workspace.{0,40}(multiple|several|many) clusters?|shared workspace",
    "volume_growth": r"(ingestion|volume|metrics|series|cost|bill\w*)\b.{0,25}(grew|growth|increas\w+|spik\w+|doubled|jumped|exploded|went up)|too many metrics|reduce (the )?(ingestion|volume|metrics|cost)|cost (increase|went up)|more expensive",
    "scrape_interval": r"scrape[_ ]interval|scrape (every|frequency)|scraping every",
    "private_network": r"private (aks|cluster)|private link|private endpoint|\budr\b|egress|locked[- ]down|vnet",
    "ampls": r"ampls|private link scope|privatelink",
    "firewall_proxy": r"firewall|\bnsg\b|proxy|blocked|allow ?list|whitelist",
    "https_proxy": r"https? proxy",
    "conn_refused": r"connection (refused|error)|unavailable|timed? ?out|dial tcp",
    "error_403": r"\b403\b|invalidaccess|forbidden",
    "error_404": r"\b404\b|not found",
    "auth": r"unauthori[sz]ed|\b401\b|\btoken\b|\bmsi\b|managed identity|addon-token",
    "no_config_present": r"no configuration present",
    "after_change": r"after (an? )?(update|upgrade|change|migration|deploy|config|enabl)|since (the )?(update|upgrade|change)|started after|recently (changed|updated|upgraded)",
    "enable": r"just enabled|newly enabled|onboard|first time|never worked|new cluster|enabled managed prometheus",
    "workspace_switch": r"(switch|changed?|new|different) (azure monitor )?workspace",
    "config_change": r"settings[- ]configmap|ama-metrics-settings|keep ?list|nodeexporter|default[- ]targets?|disabled (the )?(default|node)",
    "minimal": r"minimal ingestion|keep ?list",
    "node_job": r"node job|node metrics|node[- ]exporter|nodeexporter|node_(cpu|memory)\w*[^.\n]{0,50}\b(missing|gone|no data|empty|not (showing|available|collected))",
    "labels_missing": r"labels? (are |is )?missing|missing labels?|kube_\w*labels|annotations|labelsallowlist|label allow ?list",
    "metric_specific": r"a specific metric|one metric|only one metric|this metric|that metric",
    "custom_cfg": r"\bcustom(?!er)|prometheus-config|configmap (scrape|job|config)|scrape (config|job)|own metrics|application metrics|app metrics|exporter|redis|apache|nginx",
    "podmonitor": r"pod ?monitor",
    "servicemonitor": r"service ?monitor",
    "config_error": r"invalid|parse error|unmarshal|config-reader|yaml error",
    "basic_auth": r"basic auth|bearer token|authorization header",
    "scrape_failed": r"target (is )?down|up ?(==|=) ?0|scrape (fail|error)|failed to scrape",
    "arc": r"\barc\b|arc-enabled|aks edge",
    "windows": r"windows",
    "grafana_only": r"data (is|are) (in|present|visible)|can (see|query) .{0,40} (in|from) (the )?(portal|workspace|asc)|only (in )?grafana|(works|visible) in (the )?(portal|workspace|asc)",
    "ad_block": r"ad ?block|browser extension",
    "case": r"case[- ]sensitiv|upper ?case|lower ?case",
}
class _Rules:
    """The text patterns for English plus one other language, so patterns of unrelated languages never mix."""

    def __init__(self, lang: str) -> None:
        self.flags = {name: re.compile(i18n.combine(pattern, "flags", name, lang), re.I) for name, pattern in FLAGS.items()}
        self.negation = re.compile(i18n.combine(r"\b(no|not|without|never|isn'?t|aren'?t|doesn'?t|don'?t|didn'?t|nor|none)\b|n't\b", "negation", None, lang), re.I)
        self.clause_split = re.compile(i18n.combine(r"[.;!?\n,]|\bbut\b|\band\b", "conjunction", None, lang), re.I)
        self.metric_split = re.compile(i18n.combine(r",|\bbut\b|\bwhile\b|\bhowever\b|\balthough\b", "conjunction", None, lang), re.I)
        self.healthy = re.compile(i18n.combine(r"\b(fine|working|works|ok|okay|healthy|available|visible|present|arriv\w+|flowing|normal)\b", "healthy", None, lang), re.I)
        self.broken = re.compile(i18n.combine(r"\b(missing|gone|absent|empty|not|no|n't|stopped|failing|failed)\b|n't", "broken", None, lang), re.I)
        self.default_ok = re.compile(i18n.combine(
            r"default (metrics|jobs|targets|collection)( \w+){0,3}? (are |look |looks |seem |seems )?(fine|ok|okay|working|healthy|available|flowing)|"
            r"other (metrics|jobs|targets) (are |look |looks )?(fine|ok|okay|working|healthy|available|flowing)", "default_ok", None, lang), re.I)
        self.hints = {scenario: hints + i18n.scenario_hints(scenario, lang) for scenario, hints in SCENARIO_HINTS.items()}


@lru_cache(maxsize=None)
def rules_for(lang: str) -> _Rules:
    return _Rules(lang if lang != "en" else "")


def _negated(text: str, start: int, rules: _Rules) -> bool:
    """True when a negation sits in the same clause just before the match ('no AMPLS', 'not using a proxy')."""
    clause = rules.clause_split.split(text[max(0, start - 40):start])[-1]
    return bool(rules.negation.search(clause))


def detect_flags(text: str, rules: _Rules | None = None) -> set[str]:
    rules = rules or rules_for(i18n.language_of(text))
    return {name for name, pattern in rules.flags.items() if any(not _negated(text, m.start(), rules) for m in pattern.finditer(text))}
SCENARIO_HINTS: dict[str, list[tuple[str, float]]] = {
    "all_default": [(r"no (prometheus )?(data|metrics)", 3), (r"nothing", 2), (r"\bempty\b", 2), (r"all (the )?(default )?(metrics|jobs|data)", 3),
                    (r"stopped (flowing|collecting|sending)", 3), (r"enabled .{0,40}(but|and) (no|nothing)", 3), (r"completely|entire|every", 1.5),
                    (r"workspace is empty", 3), (r"no (data|metrics) (in|from)", 2)],
    "partial_default": [(r"\bsome\b", 2), (r"\bonly\b", 1.5), (r"partial", 3), (r"one job|single job|some (scrape )?jobs", 3), (r"labels? (are |is )?missing|missing labels?", 3),
                        (r"intermittent|gaps?\b|appear and disappear", 3), (r"node (job|metrics)", 3), (r"kube-state|ksm|kubelet|cadvisor", 1.5),
                        (r"specific (default )?metric", 2), (r"windows", 1)],
    "custom": [(r"\bcustom(?!er)", 4), (r"pod ?monitor|service ?monitor", 4), (r"prometheus-config|configmap", 2), (r"scrape (job|config)", 2.5), (r"own (app|application|metrics)", 3),
               (r"application (metrics|exporter)|app metrics|exporter", 3), (r"redis|apache|nginx|kafka|mongo|postgres|mysql", 2), (r"target (is )?down|up ?== ?0", 1.5)],
    "quota": [(r"throttl", 4), (r"quota", 4), (r"ingestion limits?|limits? (reached|exceeded|hit)|over (the )?limit|hit (the|a) limit", 4), (r"(active time ?series|events per minute)[^.\n]{0,40}(100 ?%|limit|utili[sz]ation)", 4),
              (r"utili[sz]ation", 2.5), (r"100 ?%", 1.5), (r"\b429\b|too many requests", 3), (r"events dropped|samples dropped|dropped (events|samples|data)", 3),
              (r"(increase|raise|higher)( the| our)?( ingestion| managed prometheus| workspace)? (limits?|quota)|limit increase|quota increase", 4), (r"limit alert|approaching (the )?(ingestion )?limit", 3),
              (r"auto-?scale", 2)],
    "ingestion": [(r"cardinality", 4), (r"(ingestion|volume|series|metrics|cost)\b[^.\n]{0,25}(grew|growth|increas\w+|spik\w+|doubled|jumped|exploded|went up)", 4), (r"too many (time ?series|series|labels|metrics)", 3.5),
                  (r"(millions?|thousands?) of (time ?series|series)", 3.5), (r"reduce (the )?(ingestion|volume|metrics|cost)|drop (unused |unneeded )?metrics|optimi[sz]e (the )?(ingestion|metrics|cost)", 3.5),
                  (r"cost|billing|expensive", 2), (r"scrape interval|minimal ingestion|keep ?list", 1.5), (r"usage insights|active time ?series", 2), (r"unbounded|high[- ]cardinality|label explosion|series churn", 3)],
}


@dataclass
class Extracted:
    aks_id: str | None = None
    amw_id: str | None = None
    dcr_id: str | None = None
    subscription_ids: list[str] = field(default_factory=list)
    metrics: list[str] = field(default_factory=list)
    healthy_metrics: list[str] = field(default_factory=list)
    jobs: list[str] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)


_DEFAULT_METRIC = re.compile(r"^(node_|container_|kube_|kubelet_|apiserver_|coredns_|machine_|process_|go_)")


def _clause_of(text: str, position: int, rules: _Rules) -> str:
    start = max(text.rfind(c, 0, position) for c in ".;!?\n") + 1
    ends = [i for i in (text.find(c, position) for c in ".;!?\n") if i != -1]
    sentence_end = min(ends) if ends else len(text)
    # Split further at conjunctions so "X is missing but Y looks fine" is judged per part.
    lo, hi = start, sentence_end
    for split in rules.metric_split.finditer(text[start:sentence_end]):
        point = start + split.start()
        if point < position:
            lo = start + split.end()
        else:
            hi = point
            break
    return text[lo:hi]


def find_resource_ids(text: str) -> list[str]:
    found: dict[str, str] = {}
    for match in RESOURCE_ID.finditer(text.replace("\\/", "/")):
        resource_id = match.group(0).rstrip(".")
        found.setdefault(resource_id.casefold(), resource_id)
    return list(found.values())


def extract(text: str) -> Extracted:
    rules = rules_for(i18n.language_of(text))
    result = Extracted()
    aks = AKS_ID.search(text)
    amw = AMW_ID.search(text)
    dcr = DCR_ID.search(text)
    result.aks_id = aks.group(0).rstrip(".") if aks else None
    result.amw_id = amw.group(0).rstrip(".") if amw else None
    result.dcr_id = dcr.group(0).rstrip(".") if dcr else None
    result.subscription_ids = sorted({g.lower() for g in GUID.findall(text)})
    stripped = RESOURCE_ID.sub(" ", text.replace("\\/", "/"))
    metrics: list[str] = []
    healthy: list[str] = []
    for match in list(BACKTICKED.finditer(stripped)) + list(METRIC_NAME.finditer(stripped)):
        name = match.group(1).strip()
        if name.lower() in NOT_METRICS or name.lower() in DEFAULT_JOBS or len(name) < 5 or name in metrics or name in healthy:
            continue
        if "_" not in name and ":" not in name:
            continue
        clause = _clause_of(stripped, match.start(), rules)
        if rules.healthy.search(clause) and not rules.broken.search(clause):
            healthy.append(name)
        else:
            metrics.append(name)
    result.metrics = metrics[:8]
    result.healthy_metrics = healthy[:8]
    jobs: list[str] = []
    for found in JOB_EQ.findall(text) + JOB_NAMED.findall(text):
        if found.lower() not in ("is", "the", "are", "was") and found not in jobs:
            jobs.append(found)
    lowered = text.lower()
    for name in DEFAULT_JOBS:
        if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])\s*(job|metrics|target)", lowered) and name not in jobs:
            jobs.append(name)
    result.jobs = jobs[:8]
    result.flags = detect_flags(text, rules)
    if rules.default_ok.search(text) or any(_DEFAULT_METRIC.match(m) for m in result.healthy_metrics):
        result.flags.add("default_ok")
    return result


@dataclass
class Classification:
    scenario: str
    confidence: float
    scores: dict[str, float]
    reasons: list[str]
    ambiguous: bool


def classify(text: str) -> Classification:
    rules = rules_for(i18n.language_of(text))
    scores = {key: 0.0 for key in SCENARIO_HINTS}
    reasons: dict[str, list[str]] = {key: [] for key in SCENARIO_HINTS}
    for scenario, hints in rules.hints.items():
        for pattern, weight in hints:
            match = re.search(pattern, text, re.I)
            if match:
                scores[scenario] += weight
                reasons[scenario].append(match.group(0).strip())
    if not any(scores.values()):
        scores["all_default"] = 0.5
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    best, second = ranked[0], ranked[1]
    total = sum(scores.values()) or 1.0
    confidence = round(best[1] / total, 2)
    ambiguous = best[1] < 2.5 or (best[1] - second[1]) < 1.5
    return Classification(best[0], confidence, scores, reasons[best[0]], ambiguous)
