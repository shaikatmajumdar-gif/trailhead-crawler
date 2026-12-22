"""Render study guides as GitHub-Flavored Markdown with e-book style navigation.

Every page has the same frame: title, source note, top navigation, a
``## 📋 Table of Contents``, sections that each end with a back-to-top link, and
bottom navigation. Only GFM constructs are used (ATX headings, lists, task
lists, pipe tables, fenced code, block quotes incl. GitHub alerts, links); no
raw HTML.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from trailhead_docs.models import (
    Badge,
    GuideResult,
    Node,
    NodeKind,
    QuizQuestion,
    Unit,
)
from trailhead_docs.urls import github_anchor, md_url

_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_LINE_START = re.compile(r"^(\s*)([#>+\-*=]|\d+[.)])")
_WS = re.compile(r"\s+")
LETTERS = "ABCDEF"


def inline(text: str) -> str:
    """Single-line inline Markdown: balanced code spans kept, HTML neutralised."""
    flat = _WS.sub(" ", _CONTROL.sub("", text)).strip()
    out: list[str] = []
    pos = 0
    for match in _CODE_SPAN.finditer(flat):
        out.append(_plain(flat[pos : match.start()]))
        out.append(match.group(0))
        pos = match.end()
    out.append(_plain(flat[pos:]))
    return "".join(out)


def _plain(text: str) -> str:
    return text.replace("`", "").replace("<", "&lt;")


def paragraph(text: str) -> str:
    """Like :func:`inline` but safe at the start of a line."""
    return _LINE_START.sub(r"\1\\\2", inline(text))


def cell(text: str) -> str:
    """Table-cell text: inline + escaped pipes."""
    return inline(text).replace("|", "\\|")


def fence(code: str, language: str = "") -> list[str]:
    runs = [len(m) for m in re.findall(r"`+", code)]
    ticks = "`" * max(3, max(runs, default=0) + 1)
    lang = re.sub(r"[^\w+#.-]", "", language)
    return [f"{ticks}{lang}", code.strip("\n"), ticks]


def link(label: str, url: str) -> str:
    safe = inline(label).replace("[", "\\[").replace("]", "\\]")
    return f"[{safe}]({md_url(url)})"


TOC_HEADING = "\U0001f4cb Table of Contents"
BACK_TO_TOP = f"[\U0001f51d Back to **Top**](#{github_anchor(TOC_HEADING)})"
RULE = ["---", "---", ""]


def keycap(number: int) -> str:
    """``12`` -> ``1️⃣2️⃣``."""
    return "".join(f"{digit}\ufe0f\u20e3" for digit in str(number))


@dataclass(frozen=True, slots=True)
class NavLink:
    """A navigation target: label shown in bold, relative href."""

    label: str
    href: str


@dataclass(frozen=True, slots=True)
class Nav:
    up: NavLink | None = None
    prev: NavLink | None = None
    next: NavLink | None = None

    def line(self) -> str:
        parts = []
        if self.up:
            parts.append(
                f"[\u21a9\ufe0f Back to **{inline(self.up.label)}**]({md_url(self.up.href)})"
            )
        if self.prev:
            parts.append(
                f"[\u2b05\ufe0f Previous **{inline(self.prev.label)}**]({md_url(self.prev.href)})"
            )
        if self.next:
            parts.append(
                f"[\u21aa\ufe0f Next **{inline(self.next.label)}**]({md_url(self.next.href)})"
            )
        return " \u00b7 ".join(parts)


type Section = tuple[str, list[str]]  # (H2 heading, body lines)


def alert(kind: str, title: str, body: str) -> list[str]:
    """A GitHub alert block (``> [!NOTE]`` etc.)."""
    return [f"> [!{kind}]", ">", f"> **{inline(title)}**", ">", f"> {body}", ""]


def _page(title: str, intro: list[str], nav: Nav, sections: Sequence[Section]) -> str:
    nav_line = nav.line()
    lines = [f"# {inline(title)}", "", *intro]
    if nav_line:
        lines += [*RULE, nav_line, ""]
    lines += [*RULE, f"## {TOC_HEADING}", ""]
    lines += [f"- [{h}](#{github_anchor(h)})" for h, _ in sections]
    lines += ["", BACK_TO_TOP, "", "---", ""]
    for heading, body in sections:
        lines += [f"## {heading}", "", *body, "", BACK_TO_TOP, "", "---", ""]
    lines[-1:] = ["---", ""]
    if nav_line:
        lines += [nav_line, ""]
    lines += [BACK_TO_TOP, "", *RULE]
    return "\n".join(lines).rstrip("\n") + "\n"


def _answer_letters(question: QuizQuestion) -> str:
    return ", ".join(LETTERS[i] for i in sorted(question.correct))


def _quiz(questions: Sequence[QuizQuestion]) -> list[str]:
    lines: list[str] = []
    for number, q in enumerate(questions, start=1):
        lines += [f"### Question {number}", "", paragraph(q.question), ""]
        for index, option in enumerate(q.options):
            text = f"{LETTERS[index]}. {inline(option)}"
            if index in q.correct:
                lines.append(f"- [x] **{text}** \u2705")
            else:
                lines.append(f"- [ ] {text}")
        lines += [
            "",
            f"**Answer:** {_answer_letters(q)}",
            "",
            "> [!TIP]",
            ">",
            f"> **Why:** {inline(q.explanation)}",
            "",
        ]
    return lines


def _answer_key(questions: Sequence[QuizQuestion]) -> list[str]:
    return [
        "| Question | Answer |",
        "| --- | --- |",
        *[f"| {n} | {_answer_letters(q)} |" for n, q in enumerate(questions, 1)],
    ]


def render_unit(
    badge: Badge,
    unit: Unit,
    result: GuideResult,
    nav: Nav,
    number: int,
    *,
    context: str | None = None,
) -> str:
    """Return the README.md for one section (unit) of a badge.

    ``context`` replaces the default "Section n of m" note (used for link pages).
    """
    guide = result.guide
    intro = [
        "> [!NOTE]",
        ">",
        context
        or (
            f"> Section {number} of {len(badge.units)} \u00b7 {badge.kind.label} "
            f"{link(badge.title, badge.url)} \u00b7 original page: {link(unit.title, unit.url)}"
        ),
        "",
        *alert("IMPORTANT", "BY THE END OF THIS SECTION", paragraph(guide.overview)),
    ]
    learnings: list[str] = []
    for n, section in enumerate(guide.key_learnings, start=1):
        learnings += [f"### {n}. {inline(section.heading)}", ""]
        learnings += [f"- {inline(point)}" for point in section.points]
        learnings.append("")
    sections: list[Section] = [("\U0001f9e0 Key Learnings", learnings)]
    if guide.glossary:
        table = ["| Term | Definition |", "| --- | --- |"]
        table += [f"| {cell(t.term)} | {cell(t.definition)} |" for t in guide.glossary]
        sections.append(("\U0001f4d6 Glossary", table))
    if guide.code_examples:
        code: list[str] = []
        for example in guide.code_examples:
            code += [f"### {inline(example.title)}", "", *fence(example.code, example.language), ""]
        sections.append(("\U0001f4bb Code Examples", code))
    if guide.revision_checklist:
        sections.append(
            (
                "\u2705 Quick Revision Checklist",
                [f"- [ ] {inline(item)}" for item in guide.revision_checklist],
            )
        )
    if guide.quiz:
        sections.append(("\U0001f4dd Quiz", _quiz(guide.quiz)))
        sections.append(("\U0001f511 Answer Key", _answer_key(guide.quiz)))
    else:
        sections.append(("\U0001f4dd Quiz", ["No quiz could be produced for this section."]))
    source = [
        f"- Page: {link(unit.title, unit.url)}",
        f"- Generated by: {inline(result.generator)}",
    ]
    for note in result.notes:
        source += ["", "> [!NOTE]", ">", f"> {inline(note)}"]
    sections.append(("\U0001f517 Source", source))
    return _page(unit.title, intro, nav, sections)


def render_badge(
    badge: Badge,
    entries: Sequence[tuple[str, Unit, GuideResult]],
    nav: Nav,
    *,
    detail: str = "",
) -> str:
    """Return the landing README.md of a badge: one link per section folder."""
    questions = sum(len(r.guide.quiz) for _, _, r in entries)
    intro = [
        "> [!NOTE]",
        ">",
        f"> Study guide for the Trailhead {badge.kind.label.lower()} "
        f"{link(badge.title, badge.url)} \u00b7 {len(entries)} sections \u00b7 "
        f"{questions} quiz questions" + (f" \u00b7 {inline(detail)}" if detail else "") + ".",
        "",
        *alert(
            "IMPORTANT",
            "HOW TO USE THIS GUIDE",
            "Work through the sections in order. Each one summarises the unit and ends "
            "with a fully answered quiz that explains why each answer is correct.",
        ),
    ]
    listing: list[str] = []
    for n, (dirname, unit, result) in enumerate(entries, start=1):
        listing += [
            f"{n}. [{keycap(n)} {inline(unit.title)}]({md_url(dirname)}/README.md) "
            f"\u00b7 {len(result.guide.quiz)} questions",
            f"   - {inline(result.guide.overview)}",
        ]
    sections: list[Section] = [("\U0001f5fa\ufe0f Sections", listing)]
    checklist: list[str] = []
    for _, unit, result in entries:
        if result.guide.revision_checklist:
            checklist += [f"### {inline(unit.title)}", ""]
            checklist += [f"- [ ] {inline(i)}" for i in result.guide.revision_checklist]
            checklist.append("")
    if checklist:
        sections.append(("\u2705 Quick Revision Checklist", checklist))
    sections.append(("\U0001f517 Source", [f"- {link(badge.title, badge.url)}"]))
    return _page(badge.title, intro, nav, sections)


def meta_detail(node: Node) -> str:
    """``~45 mins · +900 points`` (only the parts that are known)."""
    return " \u00b7 ".join(part for part in (node.duration, node.points) if part)


@dataclass(frozen=True, slots=True)
class Entry:
    """One line of a nested outline (a child, or a section of a module)."""

    kind: NodeKind
    title: str
    href: str
    detail: str = ""
    description: str = ""
    children: tuple[Entry, ...] = ()


def _outline(entries: Sequence[Entry], depth: int = 0) -> list[str]:
    lines: list[str] = []
    pad = "  " * depth
    for n, entry in enumerate(entries, start=1):
        head = (
            f"{pad}- {keycap(n)} {entry.kind.emoji} [{inline(entry.title)}]({md_url(entry.href)})"
            f" \u00b7 {entry.kind.label}"
        )
        if entry.detail:
            head += f" \u00b7 {inline(entry.detail)}"
        lines.append(head)
        if entry.description:
            lines.append(f"{pad}  - {inline(entry.description)}")
        lines += _outline(entry.children, depth + 1)
    return lines


def render_container(
    node: Node,
    entries: Sequence[Entry],
    nav: Nav,
    *,
    questions: int,
    source: str = "",
    generated_at: datetime | None = None,
    warnings: Sequence[str] = (),
) -> str:
    """Landing page of a root, trail, trailmix or task: the nested outline of its children.

    ``source`` / ``generated_at`` / ``warnings`` are only given for the output root.
    """
    what = node.kind.label.lower()
    facts = [f"{len(entries)} item(s)", f"{questions} quiz questions"]
    if detail := meta_detail(node):
        facts.append(detail)
    intro = ["> [!NOTE]", ">", f"> {node.kind.label} \u00b7 " + " \u00b7 ".join(facts)]
    if node.url:
        intro[-1] += f" \u00b7 original page: {link(node.title, node.url)}"
    if generated_at is not None:
        stamp = f"generated {generated_at:%Y-%m-%d %H:%M} UTC"
        if source.startswith("http"):
            stamp = f"Source: {link(source, source)} \u00b7 {stamp}"
        elif source:
            stamp = f"Source: `{source}` \u00b7 {stamp}"
        intro.append(f"> {stamp}")
    intro.append("")
    if node.description:
        intro += alert("IMPORTANT", "ABOUT THIS " + what.upper(), paragraph(node.description))
    else:
        intro += alert(
            "IMPORTANT",
            "HOW TO USE THIS GUIDE",
            "Work through the items in order. Tasks group related items; every module, "
            "project and link has its own study guide with a fully answered quiz.",
        )
    if entries:
        body = _outline(entries)
    else:
        body = [f"This {what} has nothing beneath it: it is a terminal item."]
    sections: list[Section] = [("\U0001f5fa\ufe0f Contents", body)]
    if warnings:
        sections.append(("\u26a0\ufe0f Warnings", [f"- {inline(w)}" for w in warnings]))
    return _page(node.title, intro, nav, sections)


def render_stub(node: Node, nav: Nav) -> str:
    """Terminal page for a link whose body could not (or need not) be read."""
    intro = [
        "> [!NOTE]",
        ">",
        f"> Link \u00b7 {meta_detail(node) or 'external page'}",
        "",
    ]
    about = [paragraph(node.description) if node.description else "No description was listed."]
    source = [f"- Page: {link(node.url, node.url)}" if node.url else "- No URL was listed."]
    source += ["", "> [!NOTE]", ">", f"> {inline(node.note or 'No readable content.')}"]
    sections: list[Section] = [("\U0001f4cc About this link", about), ("\U0001f517 Source", source)]
    return _page(node.title, intro, nav, sections)
