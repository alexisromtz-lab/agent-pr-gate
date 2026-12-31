"""Human, JSON and pull-request Markdown renderers."""

from __future__ import annotations

import json
import re

MARKER = "<!-- agent-pr-gate:comment -->"

STATUS_LABEL = {
    "blocked": "**blocked**",
    "clean": "passed",
    "not_applicable": "skipped",
    "partial": "**partial**",
    "error": "**error**",
}

KIND_MEANING = {
    "DEFAULT_SUCCESS": "a missing verdict key is read as success",
    "ERROR_NEGADO": "an absent error list is read as no errors",
    "COLLAPSE": "an unmeasured value becomes a plausible zero",
    "EXCEPT_TRUE": "an exception path returns success",
    "ALL_VACUO": "an empty collection is read as all-clear",
    "EXCEPT_PASS": "an exception is swallowed silently",
    "ASSERT_VALIDACION": "assert is removed under python -O",
}


def translate_shadow_reason(motivo: str) -> str:
    if not motivo:
        return "test method collision"
    if motivo.startswith("mismo nombre"):
        return "same method name in the same class: the second definition silently overwrites the first"
    match = re.match(r"ordinal (\d+) en la misma clase, ambos nuevos", motivo)
    if match:
        return f"same numbered slot ({match.group(1)}) in the same class on both sides"
    match = re.match(r"ordinal (\d+) en la misma clase, uno heredado", motivo)
    if match:
        return f"same numbered slot ({match.group(1)}) in the same class; one side inherited it"
    match = re.match(r"ordinal (\d+) repetido entre clases distintas", motivo)
    if match:
        return f"same numbered slot ({match.group(1)}) in two different classes"
    match = re.match(r"duplicado dentro de (.+)", motivo)
    if match:
        return f"duplicate test definition inside {match.group(1)}"
    if motivo.startswith("misma definición"):
        return "same definition on both sides: no test is lost"
    return motivo


def blocking_findings(result: dict) -> list[dict]:
    check = result["checks"]["fail_open"]
    report = check.get("report") or {}
    strict = bool(result.get("strict"))
    findings = report.get("findings") or []
    return [
        item
        for item in findings
        if item.get("level") == 1 or (strict and item.get("level") == 2)
    ]


def _sha(value: str) -> str:
    return value[:12]


def _code(text: str) -> str:
    text = " ".join(str(text).strip().split())
    if len(text) > 240:
        text = text[:237] + "..."
    if not text:
        return ""
    runs = re.findall(r"`+", text)
    fence = "`" * (max((len(run) for run in runs), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def _new_test_count(report: dict) -> int:
    nuevos = report.get("nuevos") or {}
    if isinstance(nuevos, dict):
        return sum(value for value in nuevos.values() if isinstance(value, int))
    return 0


def _fail_open_detail(check: dict, result: dict) -> str:
    status = check.get("status")
    report = check.get("report") or {}
    if status == "blocked":
        return f"{len(blocking_findings(result))} blocking default(s)"
    if status == "clean":
        sources = report.get("sources") or {}
        scanned = sources.get("scanned", 0)
        total = sources.get("total_py", scanned)
        skipped = sources.get("skipped_tests", 0)
        level2 = (report.get("strata") or {}).get("level_2", 0)
        detail = f"{scanned} of {total} .py source(s) scanned"
        if skipped:
            detail += f"; {skipped} test file(s) skipped"
        if level2 and not result.get("strict"):
            detail += f"; {level2} stratum-2 site(s) recorded, not blocking"
        return detail
    if status == "partial":
        unparsed = len(report.get("unparsed") or [])
        return check.get("message") or f"{unparsed} source(s) could not be parsed"
    if status == "not_applicable":
        return check.get("message") or "no changed production Python files"
    unparsed = len(report.get("unparsed") or [])
    if unparsed:
        return check.get("message") or f"{unparsed} source(s) could not be parsed"
    return check.get("message") or "fail-open audit failed"


def _shadow_detail(check: dict) -> str:
    status = check.get("status")
    report = check.get("report") or {}
    if status == "blocked":
        rojos = report.get("rojos") or []
        return f"{len(rojos)} collision(s) in new test methods"
    if status == "clean":
        count = _new_test_count(report)
        detail = f"{count} new test method(s) measured across compared refs; 0 collisions"
        avisos = len(report.get("avisos") or [])
        if avisos:
            detail += f"; {avisos} warning(s)"
        identicos = len(report.get("identicos") or [])
        if identicos:
            detail += f"; {identicos} identical duplicate(s), no test lost"
        return detail
    if status == "partial":
        no_medidos = len(report.get("no_medidos") or [])
        return check.get("message") or f"{no_medidos} test file(s) could not be parsed"
    if status == "not_applicable":
        return check.get("message") or "no test files changed"
    return check.get("message") or "test shadow guard failed"


def _append_fail_open_details(lines: list[str], result: dict) -> None:
    check = result["checks"]["fail_open"]
    report = check.get("report") or {}
    if check.get("status") == "blocked":
        findings = blocking_findings(result)
        lines.append("### Fail-open defaults")
        lines.append("")
        lines.append(
            "A missing measurement is being read as success. These are the defaults that "
            "turn an unmeasured check into a green one:"
        )
        lines.append("")
        for item in findings[:10]:
            kind = item.get("kind", "?")
            form = item.get("form", "")
            default = json.dumps(item.get("default"), ensure_ascii=False)
            meaning = KIND_MEANING.get(kind, "a startup-safe default hides a missing measurement")
            form_text = f" ({form})" if form and form != "-" else ""
            lines.append(
                f"- {_code(item.get('locus', '?'))} — **{kind}**{form_text}, "
                f"default `{default}`: {meaning}."
            )
            source = str(item.get("source") or "").strip()
            if source:
                lines.append(f"  > {_code(source)}")
        if len(findings) > 10:
            lines.append(f"- ... and {len(findings) - 10} more blocking finding(s)")
        lines.append("")
    if check.get("status") in ("partial", "error"):
        unparsed = report.get("unparsed") or []
        if unparsed:
            lines.append("### Sources that could not be parsed")
            lines.append("")
            for item in unparsed[:10]:
                lines.append(
                    f"- {_code(item.get('path', '?'))} — {_cell(item.get('error', 'parse error'))}"
                )
            if len(unparsed) > 10:
                lines.append(f"- ... and {len(unparsed) - 10} more")
            lines.append("")


def _append_shadow_details(lines: list[str], result: dict) -> None:
    check = result["checks"]["test_shadow"]
    report = check.get("report") or {}
    if check.get("status") == "blocked":
        rojos = report.get("rojos") or []
        lines.append("### Test shadow collisions")
        lines.append("")
        lines.append(
            "New test methods collide in the same class. When two definitions share a name, "
            "Python keeps the last one and the first disappears; generated suites can also "
            "collide on the same numbered test slot:"
        )
        lines.append("")
        for item in rojos[:10]:
            lines.append(f"- {_code(item.get('a', '?'))} vs {_code(item.get('b', '?'))}")
            lines.append(f"  - {translate_shadow_reason(str(item.get('motivo') or ''))}")
        if len(rojos) > 10:
            lines.append(f"- ... and {len(rojos) - 10} more collision(s)")
        lines.append("")
    no_medidos = report.get("no_medidos") or []
    if no_medidos:
        lines.append("### Test files that could not be measured")
        lines.append("")
        for item in no_medidos[:10]:
            lines.append(f"- {_code(item)}")
        if len(no_medidos) > 10:
            lines.append(f"- ... and {len(no_medidos) - 10} more")
        lines.append("")
    avisos = report.get("avisos") or []
    if avisos and check.get("status") != "blocked":
        lines.append("### Warnings (not blocking)")
        lines.append("")
        for item in avisos[:5]:
            lines.append(
                f"- {_code(item.get('a', '?'))} vs {_code(item.get('b', '?'))} — "
                f"{translate_shadow_reason(str(item.get('motivo') or ''))}"
            )
        if len(avisos) > 5:
            lines.append(f"- ... and {len(avisos) - 5} more warning(s)")
        lines.append("")


def render_markdown(result: dict) -> str:
    code = result["exit_code"]
    fo = result["checks"]["fail_open"]
    sh = result["checks"]["test_shadow"]
    title = {
        0: "passed",
        1: "blocked",
        2: "could not measure",
        3: "partial measurement",
    }.get(code, "error")
    lines = [MARKER, "", f"## Agent PR Gate — {title}", ""]
    if code == 0:
        lines.append(
            "No blocking fail-open defaults or test-shadow collisions were found in the code "
            "this PR changed."
        )
    elif code == 1:
        lines.append(
            "This PR was blocked because an agent-generated diff can look green while "
            "**tests collide** in the same class or a **missing measurement is treated as "
            "success**."
        )
    elif code == 2:
        lines.append("The gate could not measure this PR, so it fails closed instead of passing.")
    else:
        lines.append(
            "The gate could not read every changed source. The checks below are a lower bound, "
            "so the PR is not allowed to pass yet."
        )
    lines.append("")
    lines.append("| Check | Result | Detail |")
    lines.append("| --- | --- | --- |")
    lines.append(
        f"| Fail-open defaults | {STATUS_LABEL.get(fo.get('status'), fo.get('status'))} | "
        f"{_cell(_fail_open_detail(fo, result))} |"
    )
    lines.append(
        f"| Test shadow collisions | {STATUS_LABEL.get(sh.get('status'), sh.get('status'))} | "
        f"{_cell(_shadow_detail(sh))} |"
    )
    lines.append("")
    _append_fail_open_details(lines, result)
    _append_shadow_details(lines, result)
    if code not in (0, 1):
        messages = []
        for label, check in (("fail-open", fo), ("test-shadow", sh)):
            if check.get("status") in ("error", "partial") and check.get("message"):
                messages.append(f"- **{label}**: {check['message']}")
        if messages:
            lines.append("### Why the gate could not finish")
            lines.append("")
            lines.extend(messages)
            lines.append("")
    lines.append("---")
    lines.append(
        f"<sub>Static AST only · PR code was not executed · base `{_sha(result['base']['sha'])}` · "
        f"head `{_sha(result['head']['sha'])}` · merge-base `{_sha(result['merge_base'])}`</sub>"
    )
    lines.append("")
    return "\n".join(lines)


def _human_status(check: dict, detail: str) -> str:
    return f"{check.get('status', '?'):>14}  {detail}"


def render_human(result: dict) -> str:
    fo = result["checks"]["fail_open"]
    sh = result["checks"]["test_shadow"]
    lines = [
        f"agent-pr-gate {result['version']}",
        (
            f"base {_sha(result['base']['sha'])} -> head {_sha(result['head']['sha'])}"
            f" · merge-base {_sha(result['merge_base'])}"
            f" · scope {result['scope']}"
        ),
        f"fail-open    {_human_status(fo, _fail_open_detail(fo, result))}",
    ]
    if fo.get("status") == "blocked":
        for item in blocking_findings(result)[:10]:
            default = json.dumps(item.get("default"), ensure_ascii=False)
            lines.append(f"  {item.get('locus', '?')}  {item.get('kind', '?')}  default={default}")
            source = str(item.get("source") or "").strip()
            if source:
                lines.append(f"      {source}")
    lines.append(f"test-shadow  {_human_status(sh, _shadow_detail(sh))}")
    report = sh.get("report") or {}
    if sh.get("status") == "blocked":
        for item in (report.get("rojos") or [])[:10]:
            lines.append(f"  {item.get('a', '?')}  vs  {item.get('b', '?')}")
            lines.append(f"      {translate_shadow_reason(str(item.get('motivo') or ''))}")
    for item in (report.get("no_medidos") or [])[:10]:
        lines.append(f"  NO_MEDIDO  {item}")
    if fo.get("status") in ("partial", "error"):
        for item in (fo.get("report") or {}).get("unparsed", [])[:10]:
            lines.append(f"  UNPARSED  {item.get('path', '?')}: {item.get('error', '')}")
    verdict = {0: "PASSED", 1: "BLOCKED", 2: "ERROR", 3: "PARTIAL"}.get(
        result["exit_code"], "ERROR"
    )
    lines.append(f"RESULT: {verdict} (exit {result['exit_code']})")
    return "\n".join(lines)


def render_json(result: dict) -> str:
    return json.dumps(result, indent=2, ensure_ascii=False)
