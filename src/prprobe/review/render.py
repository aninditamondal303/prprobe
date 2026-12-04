"""Render verified findings as GitHub review comments (sanitised Markdown)."""

from __future__ import annotations

import re

from prprobe.models import Finding, FindingKind, ReviewResult, Severity

MARKER_PREFIX = "<!-- prprobe:fp="
_MARKER_RE = re.compile(r"<!-- prprobe:fp=([0-9a-f]{16}) -->")

_SEVERITY_LABEL = {
    Severity.CRITICAL: "🔴 Critical",
    Severity.HIGH: "🟠 High",
    Severity.MEDIUM: "🟡 Medium",
    Severity.LOW: "⚪ Low",
}
_KIND_LABEL = {
    FindingKind.VERIFIED_BUG: "verified bug (tool-confirmed)",
    FindingKind.LIKELY_BUG: "likely bug",
    FindingKind.POTENTIAL_RISK: "potential risk",
    FindingKind.STYLE: "style",
}


def sanitise(text: str, limit: int = 1200) -> str:
    """Neutralise model-written text before it is posted.

    - escape HTML so the model (or injected text) cannot forge hidden markers or markup
    - break @-mentions so a review can never ping users or teams
    - collapse long backtick runs so text cannot break out of code fences
    """
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"@(?=[A-Za-z0-9])", "@⁠", text)
    text = re.sub(r"`{3,}", "``", text)
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _fence(code: str) -> str:
    code = re.sub(r"`{3,}", "``", code).replace("<!--", "&lt;!--")
    return f"```\n{code.strip()[:1500]}\n```"


def render_comment(f: Finding) -> str:
    evidence = "\n".join(f"- {sanitise(e, 400)}" for e in f.evidence[:6])
    return (
        f"**{_SEVERITY_LABEL[f.severity]} · {_KIND_LABEL[f.kind]} · {f.category.value} · "
        f"confidence {f.confidence:.2f}**\n\n"
        f"**{sanitise(f.title, 140)}**\n\n"
        f"{sanitise(f.problem)}\n\n"
        f"**Failure scenario:** {sanitise(f.failure_scenario)}\n\n"
        f"**Why it's wrong:** {sanitise(f.why_incorrect)}\n\n"
        f"**Suggested fix:**\n{_fence(f.suggested_fix)}\n\n"
        f"<details><summary>Evidence</summary>\n\n{evidence}\n\n</details>\n\n"
        f"<sub>PRobe — automated review. Reply if this is wrong; findings are verified against the diff "
        f"but can still be mistaken.</sub>\n"
        f"{MARKER_PREFIX}{f.fingerprint} -->"
    )


def existing_fingerprints(bodies: list[str]) -> set[str]:
    out: set[str] = set()
    for b in bodies:
        out.update(_MARKER_RE.findall(b))
    return out


def render_summary(result: ReviewResult, posted: int, model: str) -> str:
    u = result.usage
    by_sev: dict[str, int] = {}
    for f in result.accepted:
        by_sev[f.severity.value] = by_sev.get(f.severity.value, 0) + 1
    sev = ", ".join(f"{k}: {v}" for k, v in sorted(by_sev.items())) or "none"
    cost = f"${u.cost_usd:.4f}" + (" (excl. unpriced calls)" if u.unpriced_calls else "")
    return (
        f"### PRobe review\n\n"
        f"Posted **{posted}** finding(s) ({sev}). "
        f"{len(result.rejected)} candidate finding(s) were rejected during verification.\n\n"
        f"<sub>{len(result.files_reviewed)} file(s) reviewed, {len(result.files_skipped)} skipped · "
        f"{len(result.tool_calls)} tool call(s) · {u.llm_calls} LLM call(s) · "
        f"{u.input_tokens:,} in / {u.output_tokens:,} out tokens · {cost} list price · "
        f"{result.latency_s:.1f}s · model `{sanitise(model, 60)}`</sub>"
    )
