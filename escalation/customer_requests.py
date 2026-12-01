"""What the engineer asks the customer to send: identifiers, screenshots, cluster and Azure configuration, custom scrape evidence."""
from __future__ import annotations

from .i18n import _
from .knowledge import playbook, public_doc, wiki_entry

CUSTOM_FLAGS = {"custom_cfg", "podmonitor", "servicemonitor"}


def _wants_custom(case) -> bool:
    return case.scenario == "custom" or bool(CUSTOM_FLAGS & case.flags)


def groups_for(case) -> list[dict]:
    """The request groups that apply to this case, with items filtered by platform and scenario."""
    platform = case.facts.get("platform")
    groups = []
    for group in playbook()["customer_requests"]:
        if group.get("scope") == "custom" and not _wants_custom(case):
            continue
        items = []
        for item in group["items"]:
            if item.get("scope") == "custom" and not _wants_custom(case):
                continue
            platforms = item.get("platforms")
            if platforms and platform and platform not in platforms:
                continue
            label = item["what"]
            if platforms and not platform and len(platforms) < 2:
                label = _("{item} ({platform} cluster)", item=label, platform="AKS" if platforms[0] == "aks" else "Arc-enabled Kubernetes")
            items.append({"what": label, "how": item["how"]})
        if items:
            groups.append({**group, "items": items})
    return groups


def references(group: dict) -> str:
    wiki = [f"[{wiki_entry(k)['title']}]({wiki_entry(k)['url']})" for k in group.get("wiki", [])]
    docs = [f"[{public_doc(k)['title']}]({public_doc(k)['url']})" for k in group.get("docs", [])]
    parts = []
    if wiki:
        parts.append(_("Internal wiki:") + " " + "; ".join(wiki))
    if docs:
        parts.append(_("Public docs:") + " " + "; ".join(docs))
    return "  \n".join(parts)


def render(case, heading_level: int = 0) -> str:
    """Markdown checklist of everything to request from the customer."""
    out: list[str] = []
    for group in groups_for(case):
        title = f"**{group['title']}**" if not heading_level else f"{'#' * heading_level} {group['title']}"
        out.append(title)
        out.append(group["intro"])
        for item in group["items"]:
            out.append(f"- [ ] {item['what']}\n  - {_('How:')} {item['how']}")
        refs = references(group)
        if refs:
            out.append(refs)
        out.append("")
    return "\n".join(out).strip()
