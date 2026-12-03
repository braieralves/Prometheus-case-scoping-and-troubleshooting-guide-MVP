"""What the engineer asks the customer to send: identifiers, screenshots, cluster and Azure configuration, custom scrape evidence."""
from __future__ import annotations

import re

from .i18n import _
from .knowledge import playbook, public_doc

CUSTOM_FLAGS = {"custom_cfg", "podmonitor", "servicemonitor"}


def _wants_custom(case) -> bool:
    return case.scenario == "custom" or bool(CUSTOM_FLAGS & case.flags)


def groups_for(case) -> list[dict]:
    """The request groups that apply to this case. Items marked "extra" are left out to keep the list short."""
    platform = case.facts.get("platform")
    groups = []
    for group in playbook()["customer_requests"]:
        if group.get("scope") == "custom" and not _wants_custom(case):
            continue
        items = []
        for item in group["items"]:
            if item.get("extra") or (item.get("scope") == "custom" and not _wants_custom(case)):
                continue
            platforms = item.get("platforms")
            if platforms and platform and platform not in platforms:
                continue
            label = item["what"]
            if platforms and not platform and len(platforms) < 2:
                label = _("{item} ({platform} cluster)", item=label, platform="AKS" if platforms[0] == "aks" else "Arc-enabled Kubernetes")
            items.append({"what": label, "how": item["how"], "full": bool(item.get("full"))})
        if items:
            groups.append({**group, "items": items})
    return groups


def public_hint(data: dict, default_doc: str | None = None) -> str:
    """One line with the guidance taken from the public documentation, with a link to the page."""
    text = data.get("public")
    if not text:
        return ""
    docs = data.get("docs") or ([default_doc] if default_doc else [])
    link = f" ([↗]({public_doc(docs[0])['url']}))" if docs else ""
    return f"{_('Public docs:')} {text}{link}"


def first_sentence(text: str, limit: int = 220) -> str:
    """First sentence of the text, cut at a word boundary when longer than the limit."""
    sentence = re.split(r"(?<=[.!?。؟])\s", text.strip().replace("\n", " "), maxsplit=1)[0]
    if len(sentence) <= limit:
        return sentence
    return sentence[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "..."


def first_message(case) -> str:
    """The first message for the customer: a few essential questions and the evidence to send, taken from the playbook."""
    book = playbook()
    platform = case.facts.get("platform")
    questions = {q["id"]: q["q"] for q in book["customer_questions"]}
    lines = [questions["which_metrics"], questions["onset"]]
    if case.scenario != "custom" and not ({"private_network", "ampls", "firewall_proxy"} & case.flags):
        lines.append(questions["network"])
    for group in book["customer_requests"]:
        if group.get("scope") == "custom" and not _wants_custom(case):
            continue
        for item in group["items"]:
            text = item.get("msg")
            platforms = item.get("msg_platforms") or item.get("platforms")
            if not text or (item.get("scope") == "custom" and not _wants_custom(case)) or (platforms and platform and platform not in platforms):
                continue
            lines.append(text)
    numbered = "\n".join(f"{number}. {line}" for number, line in enumerate(lines, 1))
    return "\n\n".join([_("Hello, thank you for the details. To start investigating why the Prometheus metrics are missing, could you please answer and send us:"),
                        numbered, _("Please review the files for sensitive names or credentials before sending them. Thank you!")])


def render(case) -> str:
    """Short checklist of what to request from the customer: one line per item, grouped."""
    out: list[str] = []
    for group in groups_for(case):
        if group.get("fallback") and case.facts.get("platform") != "arc":
            out.append(_("If the customer cannot run the script, ask for these commands instead (most important first):"))
        out.append(f"**{group['title']}**")
        out.extend(f"- [ ] {item['what']}: {item['how'] if item['full'] else first_sentence(item['how'], 120)}" for item in group["items"])
        out.append("")
    return "\n".join(out).strip()
