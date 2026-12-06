"""Figures (SVG) that show the engineer what is needed to scope a case.

They are drawn from the case state, so the scope map marks what is already known and what is still to confirm with the customer, and the data
path marks where the likely causes live. Text goes through ``_()`` like the rest of the guide (English when a language has no translation).
No data of the customer is drawn except what the engineer already gave; the quota figure uses example values and says so.
"""
from __future__ import annotations

import html

from . import customer_requests
from . import scope as case_scope
from .i18n import N_, _
from .knowledge import playbook

FONT = "Segoe UI, Arial, sans-serif"
INK, MUTED, LINE, PAPER = "#1b1b1b", "#5f6b7a", "#d7dee8", "#ffffff"
BLUE, BLUE_BG = "#0078d4", "#e9f3fb"
GREEN, GREEN_BG = "#107c10", "#dff3e4"
AMBER, AMBER_BG = "#8a5a00", "#fff4ce"
ORANGE, ORANGE_BG = "#c43e00", "#fde7d9"
RED, RED_BG = "#c50f1f", "#fde7e9"

# name -> (alt text, when it is shown)
FIGURES = {
    "scope_map": N_("What you need to build the case scope (DAS scoping template)"),
    "data_path": N_("Where the data can be lost: from the customer's targets to the dashboard"),
    "quota_gauge": N_("How to read the ingestion limits of the Azure Monitor workspace"),
    "scenario_tree": N_("Which scenario is it: a decision tree from the first two checks in ASC"),
}
QUOTA_SCENARIOS = ("quota", "ingestion")


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


def _wrap(text: str, width: float, size: float) -> list[str]:
    """Greedy word wrap with an average character width (the figures use one font, so this is accurate enough)."""
    limit = max(8, int(width / (size * 0.53)))
    lines: list[str] = []
    line = ""
    for word in str(text).split():
        while len(word) > limit:
            if line:
                lines.append(line)
                line = ""
            lines.append(word[:limit])
            word = word[limit:]
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= limit:
            line += " " + word
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines or [""]


def _height(text: str, width: float, size: float, leading: float | None = None) -> float:
    return len(_wrap(text, width, size)) * (leading or round(size * 1.35))


class _Svg:
    def __init__(self, width: int, title: str, description: str = "") -> None:
        self.width, self.title, self.description = width, title, description
        self.parts: list[str] = []

    def rect(self, x, y, w, h, fill=PAPER, stroke=LINE, sw=1, r=8, dash="") -> None:
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{r}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{extra}/>')

    def text(self, x, y, text, size=13, fill=INK, weight="normal", anchor="start", width=None, leading=None) -> float:
        """Draws the text (wrapped to the width when one is given) with its first baseline at y and returns the y below the last line."""
        lines = _wrap(text, width, size) if width else [str(text)]
        lead = leading or round(size * 1.35)
        for index, line in enumerate(lines):
            self.parts.append(f'<text x="{x:.1f}" y="{y + index * lead:.1f}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}">{_esc(line)}</text>')
        return y + len(lines) * lead

    def line(self, x1, y1, x2, y2, stroke=MUTED, sw=1.5, arrow=False, dash="") -> None:
        extra = (' marker-end="url(#arrow)"' if arrow else "") + (f' stroke-dasharray="{dash}"' if dash else "")
        self.parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" stroke-width="{sw}"{extra}/>')

    def circle(self, cx, cy, r, fill, stroke="none") -> None:
        self.parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="{fill}" stroke="{stroke}"/>')

    def polygon(self, points, fill, stroke="none") -> None:
        self.parts.append(f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in points)}" fill="{fill}" stroke="{stroke}"/>')

    def badge(self, cx, cy, symbol, known: bool) -> None:
        self.circle(cx, cy, 9, GREEN if known else AMBER_BG, "none" if known else AMBER)
        self.text(cx, cy + 4.5, symbol, size=12, fill="#fff" if known else AMBER, weight="bold", anchor="middle")

    def render(self, height: float) -> str:
        defs = ('<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
                f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{MUTED}"/></marker></defs>')
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.width} {height:.0f}" width="{self.width}" height="{height:.0f}" role="img" '
                f'font-family="{FONT}"><title>{_esc(self.title)}</title><desc>{_esc(self.description or self.title)}</desc>{defs}'
                f'<rect width="{self.width}" height="{height:.0f}" fill="{PAPER}"/>' + "".join(self.parts) + "</svg>")


def _title(svg: _Svg, title: str, subtitle: str = "") -> float:
    y = svg.text(24, 34, title, size=20, weight="bold", width=svg.width - 48)
    if subtitle:
        y = svg.text(24, y - 4, subtitle, size=12.5, fill=MUTED, width=svg.width - 48)
    return y + 8


def _scenario_label(case) -> str:
    return playbook()["scenarios"].get(case.scenario or "", {}).get("label", "")


def _short_id(resource_id: str) -> str:
    """The last two segments of a resource ID (type and name), enough to recognise it in a figure."""
    parts = [part for part in str(resource_id).split("/") if part]
    return ".../" + "/".join(parts[-2:]) if len(parts) > 3 else str(resource_id)


# ------------------------------------------------------------------------------------------------ scope map
def _scope_cards(case) -> list[tuple[str, list[tuple[bool, str, str]]]]:
    """The four sections of the DAS scoping template as (heading, rows of (known, label, detail)); the detail is the value when known, else where to get it."""
    facts = case.facts
    cluster = facts.get("aks_id") or facts.get("arc_id")
    named = ", ".join(facts["metrics"] + facts["jobs"])
    stamps = [f["first_seen"] for f in case.findings if f.get("first_seen") and f["severity"] in ("CRITICAL", "WARNING")]
    platform = {"aks": "AKS", "arc": _("Azure Arc-enabled Kubernetes")}.get(facts.get("platform") or "", "AKS / Arc")
    issue = " ".join(part for part in (_scenario_label(case), named) if part)
    problem = [
        (bool(case.issue_texts), _("What is the issue"), issue if case.issue_texts else _("The scenario, the metrics or jobs affected and where the customer sees them (Grafana, PromQL, alert)")),
        (bool(cluster), _("Where: the cluster"), _short_id(cluster) if cluster else _("Portal: cluster > Properties > Resource ID")),
        (bool(facts.get("amw_id")), _("Where: the Azure Monitor workspace"), _short_id(facts["amw_id"]) if facts.get("amw_id") else _("Workspace > Properties > Resource ID, or the destination in the DCR JSON")),
        (bool(stamps), _("When it started"), min(stamps) if stamps else _("First missing time (UTC) and the last change: enable, upgrade, scale, ConfigMap, network")),
        (True, _("Who is requesting support"), _("Customer")),
    ]
    criteria = case_scope._boundaries(case)[-1].split(": ", 1)[-1].rstrip(".")
    boundaries = [
        (bool(case.scenario), _("In scope"), _("First analysis of \"{scenario}\" on {platform}: likely causes and the data to collect", scenario=_scenario_label(case), platform=platform)),
        (True, _("Out of scope"), _("Changes in the customer's environment: guide them with the documentation")),
        (bool(case.scenario), _("Success criteria"), criteria),
    ]
    impact = [
        (False, _("What depends on these metrics"), _("Dashboards, alerts or SLOs that use them")),
        (False, _("Which environments"), _("Production or not, how many clusters")),
        (False, _("Urgency"), _("Deadline or business event; it sets the priority and what \"fixed\" means")),
    ]
    data: list[tuple[bool, str, str]] = []
    if case.findings:
        data.append((True, _("Received"), _("{count} finding(s) from the customer's files", count=len(case.findings))))
    else:
        data.append((False, _("Nothing received yet"), _("Send the customer the draft message, then attach what they reply")))
    asks = [ask for _heading, group in customer_requests.request_plan(case) for ask in group]
    data += [(False, case_scope._short_request(ask), _("Ask the customer")) for ask in asks[:4]]
    if len(asks) > 4:
        data.append((False, _("{count} more request(s)", count=len(asks) - 4), _("They are in the full evidence checklist")))
    return [("1. Problem Statement", problem), ("2. Support Boundaries & Success Criteria", boundaries), ("3. Business Impact", impact), ("4. Troubleshooting Data", data)]


def scope_map(case) -> str:
    width, gap, margin = 1000, 18, 24
    card_w = (width - 2 * margin - gap) / 2
    svg = _Svg(width, _(FIGURES["scope_map"]))
    y = _title(svg, _(FIGURES["scope_map"]), _("Each box is a section of the template you paste in the case notes. A filled check means the guide already has it; a question mark means ask the customer."))
    legend_y = y + 6
    svg.badge(margin + 9, legend_y, "✓", True)
    svg.text(margin + 24, legend_y + 4.5, _("Known: from what you wrote or from the customer's files"), size=12, fill=MUTED)
    svg.badge(margin + 380, legend_y, "?", False)
    svg.text(margin + 395, legend_y + 4.5, _("To confirm with the customer (the line says where to get it)"), size=12, fill=MUTED)
    y = legend_y + 22
    cards = _scope_cards(case)
    inner = card_w - 56

    def card_height(rows) -> float:
        return 40 + sum(max(_height(label, inner, 13, 17), 0) + _height(detail, inner, 11.5, 15) + 10 for _known, label, detail in rows) + 6

    for pair in (cards[:2], cards[2:]):
        height = max(card_height(rows) for _title_, rows in pair)
        for column, (heading, rows) in enumerate(pair):
            x = margin + column * (card_w + gap)
            svg.rect(x, y, card_w, height, fill=PAPER, stroke=LINE)
            svg.rect(x, y, card_w, 30, fill=BLUE, stroke=BLUE)
            svg.text(x + 14, y + 20, heading, size=14, fill="#fff", weight="bold")
            row_y = y + 52
            for known, label, detail in rows:
                svg.badge(x + 22, row_y - 4, "✓" if known else "?", known)
                below = svg.text(x + 42, row_y, label, size=13, weight="bold", width=inner, leading=17)
                below = svg.text(x + 42, below - 1, detail, size=11.5, fill=MUTED if not known else INK, width=inner, leading=15)
                row_y = below + 8
        y += height + gap
    return svg.render(y)


# ------------------------------------------------------------------------------------------------ data path
STAGES = [
    ("targets", N_("1. Targets"), N_("kubelet, cAdvisor, node-exporter, kube-state-metrics and the customer's exporters"),
     N_("up = 1 for the job"), N_("scrape configuration, /metrics output"), ("custom_target", "custom_cfg", "settings", "node_tls", "ksm_labels", "label_limits")),
    ("pods", N_("2. ama-metrics pods"), N_("the replica and the node DaemonSet scrape and forward"),
     N_("pods 2/2 Running, no OOMKilled"), N_("kubectl get and describe pods, container logs"), ("pods", "windows")),
    ("path", N_("3. Authentication and network"), N_("addon-token-adapter, firewall or proxy, Private Link (AMPLS), the DCE endpoint"),
     N_("no 403 or connection errors in mdsd.err"), N_("mdsd.err, curl and nslookup of the endpoints"), ("auth", "network", "ampls")),
    ("dcr", N_("4. DCR and DCE"), N_("the Prometheus data collection rule, its association with the cluster and its endpoint"),
     N_("the DCR sends to the right workspace"), N_("DCR, DCE and association JSON"), ("dcr",)),
    ("workspace", N_("5. Azure Monitor workspace"), N_("limits per workspace: 1 million active time series and 1 million events per minute by default"),
     N_("utilization below 100%, nothing dropped"), N_("workspace Metrics screenshots, usage insights"), ("throttling", "limit_request", "cardinality", "volume_growth", "shared_quota")),
    ("query", N_("6. Query and dashboards"), N_("Grafana, workbooks, PromQL and ASC"),
     N_("the same query returns data in ASC"), N_("the panel query and a HAR file"), ("query_side",)),
]


def data_path(case) -> str:
    width, margin, gap = 1060, 24, 18
    box_w = (width - 2 * margin - 5 * gap) / 6
    svg = _Svg(width, _(FIGURES["data_path"]))
    y = _title(svg, _(FIGURES["data_path"]), _("Find the stage first, then ask only for the evidence of that stage. Orange marks where the likely causes of this case live."))
    ranking = customer_requests._ranked(case, 3)
    suspects: dict[str, int] = {}
    for number, item in enumerate(ranking, 1):
        for key, *_rest, hypotheses in STAGES:
            if item.id in hypotheses:
                suspects.setdefault(key, number)
    inner = box_w - 20
    heights = [max(_height(_(sub), inner, 11.5, 15) + _height(_(check), inner, 11.5, 15) + _height(_(ask), inner, 11.5, 15) + _height(_(title), inner, 13.5, 17), 0) + 74 for _key, title, sub, check, ask, _h in STAGES]
    box_h = max(heights)
    top = y + 30
    svg.rect(margin, y, 3 * box_w + 2 * gap, 22, fill=BLUE_BG, stroke=BLUE_BG, r=4)
    svg.text(margin + 8, y + 15, _("In the customer's cluster and network: you need the customer's output"), size=11.5, fill=BLUE, weight="bold")
    svg.rect(margin + 3 * (box_w + gap), y, 3 * box_w + 2 * gap, 22, fill=GREEN_BG, stroke=GREEN_BG, r=4)
    svg.text(margin + 3 * (box_w + gap) + 8, y + 15, _("In Azure: look in ASC first, then ask for portal screenshots"), size=11.5, fill=GREEN, weight="bold")
    for index, (key, title, sub, check, ask, _hyp) in enumerate(STAGES):
        x = margin + index * (box_w + gap)
        hot = key in suspects
        svg.rect(x, top, box_w, box_h, fill=ORANGE_BG if hot else PAPER, stroke=ORANGE if hot else LINE, sw=2.5 if hot else 1)
        if hot:
            svg.rect(x + box_w - 76, top - 10, 70, 18, fill=ORANGE, stroke=ORANGE, r=9)
            svg.text(x + box_w - 41, top + 3, _("Suspect #{n}", n=suspects[key]), size=10.5, fill="#fff", weight="bold", anchor="middle")
        cursor = svg.text(x + 10, top + 24, _(title), size=13.5, weight="bold", width=inner, leading=17)
        cursor = svg.text(x + 10, cursor + 2, _(sub), size=11.5, fill=MUTED, width=inner, leading=15)
        cursor = svg.text(x + 10, cursor + 8, _("Check: {text}", text=_(check)), size=11.5, fill=GREEN, weight="bold", width=inner, leading=15)
        svg.text(x + 10, cursor + 6, _("Ask for: {text}", text=_(ask)), size=11.5, fill=BLUE, width=inner, leading=15)
        if index < 5:
            svg.line(x + box_w + 1, top + 18, x + box_w + gap - 2, top + 18, arrow=True)
    y = top + box_h + 22
    half = (width - 2 * margin - gap) / 2
    notes = (
        (_("You can check this yourself in ASC"), _("Azure Monitor Workspace > Query Prometheus Endpoint: run sum(up) by (cluster, job). It shows which jobs reach the workspace.")),
        (_("You can also read the workspace limits in ASC"), _("Azure Monitor Workspace > Azure Monitor Metrics: Active Time Series and Events Per Minute utilization, Events Dropped and Time Series Samples Dropped.")),
    )
    note_h = max(_height(body, half - 28, 12, 16) for _t, body in notes) + 34
    for column, (heading, body) in enumerate(notes):
        x = margin + column * (half + gap)
        svg.rect(x, y, half, note_h, fill=BLUE_BG, stroke=BLUE, r=8)
        svg.text(x + 14, y + 22, heading, size=13, fill=BLUE, weight="bold")
        svg.text(x + 14, y + 40, body, size=12, width=half - 28, leading=16)
    return svg.render(y + note_h + 16)


# ------------------------------------------------------------------------------------------------ quota gauge
ZONES = [
    (0, 75, GREEN_BG, GREEN, N_("Below 75%: normal")),
    (75, 95, AMBER_BG, AMBER, N_("75% to 95%: approaching the limit; the recommended alert fires at 75%")),
    (95, 100, ORANGE_BG, ORANGE, N_("95% to 100%: high risk; the recommended alert fires at 95%. Request an increase or turn on Auto-scale")),
    (100, 120, RED_BG, RED, N_("Over 100%: throttled, data is dropped. Find what grew, or request an increase")),
]


def quota_gauge(case) -> str:
    width, margin = 1000, 24
    svg = _Svg(width, _(FIGURES["quota_gauge"]))
    y = _title(svg, _(FIGURES["quota_gauge"]), _("Illustration with example readings, not customer data. The two utilization metrics must stay below 100%."))
    axis_x, axis_w = margin + 6, 560
    scale = axis_w / 120
    readings = [(_("Active Time Series % Utilization"), 112), (_("Events Per Minute Received % Utilization"), 68)]
    for label, value in readings:
        svg.text(axis_x, y + 14, label, size=13, weight="bold")
        for start, end, fill, stroke, _text in ZONES:
            svg.rect(axis_x + start * scale, y + 22, (end - start) * scale, 26, fill=fill, stroke=stroke, sw=1, r=0)
        marker = axis_x + value * scale
        svg.polygon([(marker, y + 20), (marker - 8, y + 4), (marker + 8, y + 4)], INK)
        if value > 100:
            svg.text(marker - 12, y + 14, _("example: {value}%", value=value), size=11.5, fill=INK, weight="bold", anchor="end")
        else:
            svg.text(marker + 12, y + 14, _("example: {value}%", value=value), size=11.5, fill=INK, weight="bold")
        y += 66
    for tick in (0, 75, 100, 120):
        x = axis_x + tick * scale
        svg.line(x, y - 18, x, y - 12, stroke=MUTED, sw=1)
        svg.text(x, y, f"{tick}%", size=11, fill=MUTED, anchor="middle")
    y += 22
    for start, end, fill, stroke, text in ZONES:
        svg.rect(axis_x, y - 11, 14, 14, fill=fill, stroke=stroke, r=3)
        y = svg.text(axis_x + 24, y, _(text), size=12.5, width=axis_w - 24, leading=16) + 6
    right_x = axis_x + axis_w + 40
    right_w = width - margin - right_x
    top = 76 + 6
    svg.rect(right_x, top, right_w, 214, fill=BLUE_BG, stroke=BLUE)
    svg.text(right_x + 14, top + 24, _("Where to read it"), size=14, fill=BLUE, weight="bold")
    cursor = top + 46
    for line in (_("Portal: Azure Monitor workspace > Monitoring > Metrics"), _("ASC: workspace > Azure Monitor Metrics tab"),
                 _("Utilization: Active Time Series % Utilization and Events Per Minute Received % Utilization"),
                 _("Dropped data: Events Dropped and Time Series Samples Dropped (preview), split by Reason")):
        cursor = svg.text(right_x + 14, cursor, "• " + line, size=12, width=right_w - 28, leading=16) + 6
    y = max(y, top + 214) + 18
    svg.text(margin, y, _("How the limit goes up"), size=15, weight="bold")
    y += 12
    box_w = (width - 2 * margin - 2 * 14) / 3
    boxes = [
        (_("Default limits"), _("1,000,000 active time series and 1,000,000 events per minute for each Azure Monitor workspace. The limits of the data collection rule (15,000 requests and 50 GB per minute) cannot be increased.")),
        (_("Auto-scale (preview)"), _("Opt-in setting of the workspace: the limits follow the usage and come back down when it stays low. Changes are recorded in the workspace Activity Log. Billing does not change.")),
        (_("Support ticket (ICM)"), _("Increases up to 2 million are auto-approved. Above 2 million the current usage must reach 50% of the desired limit. The limits TSG gives the template; one ICM per type of limit.")),
    ]
    box_h = max(_height(body, box_w - 24, 12, 16) for _t, body in boxes) + 46
    for index, (heading, body) in enumerate(boxes):
        x = margin + index * (box_w + 14)
        svg.rect(x, y, box_w, box_h, fill=PAPER, stroke=LINE)
        svg.text(x + 12, y + 22, heading, size=13.5, weight="bold", fill=BLUE)
        svg.text(x + 12, y + 42, body, size=12, width=box_w - 24, leading=16)
    y += box_h + 22
    svg.text(margin, y, _("What to collect to scope a quota or ingestion case"), size=15, weight="bold")
    y += 14
    items = [_("Utilization graphs for 24 hours, 7 days and 30 days"), _("Events Dropped and Time Series Samples Dropped by Reason"), _("Current limits and whether Auto-scale is on"),
             _("Every cluster or source that sends to the workspace"), _("Metrics usage insights: top metrics and labels by series"), _("The date it grew and what changed that day")]
    item_w = (width - 2 * margin - 2 * 14) / 3
    row_h = max(_height(text, item_w - 50, 12, 16) for text in items) + 22
    for index, text in enumerate(items):
        x = margin + (index % 3) * (item_w + 14)
        row_y = y + (index // 3) * (row_h + 10)
        svg.rect(x, row_y, item_w, row_h, fill=PAPER, stroke=LINE, r=6)
        svg.circle(x + 20, row_y + row_h / 2, 11, BLUE)
        svg.text(x + 20, row_y + row_h / 2 + 4.5, str(index + 1), size=12, fill="#fff", weight="bold", anchor="middle")
        svg.text(x + 40, row_y + 21, text, size=12, width=item_w - 50, leading=16)
    return svg.render(y + 2 * (row_h + 10) + 6)


# ------------------------------------------------------------------------------------------------ scenario tree
TREE = [
    ("all_default", N_("No job reports in the result"), N_("Work the pipeline end to end: pods, DCR and DCE, authentication, network, quota.")),
    ("partial_default", N_("Some default jobs are missing, or the data has gaps"), N_("Find what is specific to the failing job: settings ConfigMap, keep list, TLS, labels.")),
    ("custom", N_("Only the customer's own jobs are missing"), N_("Check that the custom job is loaded, its target is up, and nothing filters the series.")),
    ("quota", N_("All jobs report, but utilization is at 100% or events are dropped"), N_("Read the workspace limits and the dropped data; request an increase or Auto-scale.")),
    ("ingestion", N_("All jobs report, but series or cost grow, or the limits are near"), N_("Find the metrics and labels that create the series; tie the growth to a change.")),
]


def scenario_tree(case) -> str:
    width, margin = 1000, 24
    svg = _Svg(width, _(FIGURES["scenario_tree"]))
    y = _title(svg, _(FIGURES["scenario_tree"]), _("Two checks you can run yourself, without the customer, tell the scenarios apart."))
    scenarios = playbook()["scenarios"]
    root_w, leaf_x = 250, 24 + 250 + 60
    leaf_w = width - margin - leaf_x
    row_h = 92
    height = len(TREE) * row_h
    root_y = y + height / 2 - 52
    svg.rect(margin, root_y, root_w, 104, fill=BLUE_BG, stroke=BLUE, sw=2)
    svg.text(margin + 12, root_y + 22, _("Your first checks"), size=13.5, fill=BLUE, weight="bold")
    svg.text(margin + 12, root_y + 42, _("1. ASC > Query Prometheus Endpoint: sum(up) by (cluster, job)"), size=11.5, width=root_w - 24, leading=15)
    svg.text(margin + 12, root_y + 82, _("2. ASC > Azure Monitor Metrics: utilization and dropped events"), size=11.5, width=root_w - 24, leading=15)
    for index, (key, condition, action) in enumerate(TREE):
        top = y + index * row_h
        current = key == case.scenario
        svg.line(margin + root_w, root_y + 52, leaf_x - 6, top + (row_h - 12) / 2, arrow=True)
        svg.rect(leaf_x, top, leaf_w, row_h - 12, fill=BLUE if current else PAPER, stroke=BLUE if current else LINE, sw=2 if current else 1)
        svg.text(leaf_x + 14, top + 22, scenarios[key]["label"], size=13.5, fill="#fff" if current else INK, weight="bold", width=leaf_w - 120)
        below = svg.text(leaf_x + 14, top + 42, _("If: {condition}", condition=_(condition)), size=12, fill="#fff" if current else BLUE, weight="bold", width=leaf_w - 28, leading=16)
        svg.text(leaf_x + 14, below + 2, _(action), size=11.5, fill="#fff" if current else MUTED, width=leaf_w - 28, leading=15)
        if current:
            svg.rect(leaf_x + leaf_w - 84, top + 8, 72, 18, fill=ORANGE, stroke=ORANGE, r=9)
            svg.text(leaf_x + leaf_w - 48, top + 21, _("This case"), size=10.5, fill="#fff", weight="bold", anchor="middle")
    return svg.render(y + height + 8)


BUILDERS = {"scope_map": scope_map, "data_path": data_path, "quota_gauge": quota_gauge, "scenario_tree": scenario_tree}


def render(name: str, case) -> str | None:
    builder = BUILDERS.get(name)
    return builder(case) if builder else None


def alt(name: str) -> str:
    return _(FIGURES[name])


def figure_names(case) -> list[str]:
    """The figures that explain this case: the scope map and the data path always, and the limits figure for quota and ingestion cases."""
    names = ["scope_map", "data_path"]
    if case.scenario in QUOTA_SCENARIOS:
        names.append("quota_gauge")
    return names


def markdown(case, names: list[str] | None = None) -> str:
    return "\n\n".join(f"![{alt(name)}](/api/diagram?case={case.id}&name={name})" for name in (names or figure_names(case)))
