"""Summarisation backends: Claude (default) and a deterministic offline fallback."""

import json
import math
import random
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from enum import StrEnum
from typing import Any, Protocol

import anthropic
from pydantic import ValidationError

from trailhead_docs.auth import ClaudeCredentials, run_key_helper
from trailhead_docs.errors import SummarizerError
from trailhead_docs.extract import blocks_to_markdown
from trailhead_docs.models import (
    Badge,
    CodeExample,
    GuideResult,
    LearningSection,
    QuizItem,
    QuizQuestion,
    StudyGuide,
    Term,
)

DEFAULT_MODEL = "claude-sonnet-5-5"
TOOL_NAME = "emit_study_guide"


class Backend(StrEnum):
    AUTO = "auto"
    CLAUDE = "claude"
    OFFLINE = "offline"


class Summarizer(Protocol):
    async def summarize(self, badge: Badge) -> GuideResult: ...


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are an expert Salesforce instructor writing a revision guide from Trailhead \
content. The guide must let a learner revise the whole badge quickly and \
correctly: be accurate, concrete and complete, and never invent facts that \
contradict the source. Plain text only inside fields (no headings); use \
backticks for identifiers, API names and code. Every quiz question needs the \
correct option index(es) and an explanation of WHY the answer is right (and, \
where useful, why the distractors are wrong). Call the `emit_study_guide` tool \
exactly once. You are usually given ONE unit (a section) of a larger badge: write \
about that unit only, call it 'this unit' (never 'this module' or 'single-unit \
module'), and do not prefix headings with 'Unit N'."""


def build_user_prompt(badge: Badge, *, max_chars: int, quiz_size: int) -> str:
    """Assemble the badge content (budgeted per unit) into a single prompt."""
    budget = max(500, max_chars // max(1, len(badge.units)))
    parts = [
        f"Badge: {badge.title} ({badge.kind.label})",
        f"URL: {badge.url}",
        f"Units: {len(badge.units)}",
    ]
    scraped: list[dict[str, Any]] = []
    for number, unit in enumerate(badge.units, start=1):
        text = blocks_to_markdown(unit.blocks)
        if len(text) > budget:
            text = text[:budget].rstrip() + "\n\n[... truncated ...]"
        parts.append(f"\n=== UNIT {number}: {unit.title} ===\n{text}")
        scraped.extend(
            {"unit": unit.title, "question": q.question, "options": list(q.options)}
            for q in unit.quiz
        )
    if scraped:
        parts.append(
            "\nKnowledge-check questions scraped from the units (answers are not "
            "published). Include EVERY one verbatim - same wording and option "
            "order - fully answered:\n" + json.dumps(scraped, indent=2)
        )
    parts.append(
        f"\nProduce a study guide with a quiz of at least {quiz_size} questions "
        "(scraped questions first, then new ones drawn from the content)."
    )
    return "\n".join(parts)


class AnthropicSummarizer:
    def __init__(
        self,
        *,
        client: Any = None,
        credentials: ClaudeCredentials | None = None,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        max_chars: int = 120_000,
        quiz_size: int = 8,
        max_tokens: int = 16_000,
        attempts: int = 3,
    ) -> None:
        self._credentials = credentials or ClaudeCredentials(api_key or "", "explicit")
        self._client: Any = client or self._make_client(self._credentials)
        self._model = model
        self._max_chars = max_chars
        self._quiz_size = quiz_size
        self._max_tokens = max_tokens
        self._attempts = attempts

    @staticmethod
    def _make_client(creds: ClaudeCredentials) -> Any:
        headers = dict(creds.headers)
        if creds.base_url:  # gateways expect the token in both headers (like Claude Code)
            headers.setdefault("Authorization", f"Bearer {creds.api_key}")
        return anthropic.AsyncAnthropic(
            api_key=creds.api_key or None,
            base_url=creds.base_url,
            default_headers=headers or None,
            max_retries=5,
        )

    async def _create(self, **kwargs: Any) -> Any:
        """Call the API; on a 401 mint a fresh key via the helper and retry once."""
        try:
            return await self._client.messages.create(**kwargs)
        except anthropic.AuthenticationError:
            helper = self._credentials.helper
            if not helper:
                raise
            fresh = run_key_helper(helper)
            self._credentials = replace(self._credentials, api_key=fresh)
            self._client = self._make_client(self._credentials)
            return await self._client.messages.create(**kwargs)

    async def summarize(self, badge: Badge) -> GuideResult:
        prompt = build_user_prompt(badge, max_chars=self._max_chars, quiz_size=self._quiz_size)
        problem = ""
        for _ in range(self._attempts):
            content = (
                prompt
                if not problem
                else (f"{prompt}\n\nYour previous attempt was rejected: {problem} Fix it.")
            )
            try:
                response = await self._create(
                    model=self._model,
                    max_tokens=self._max_tokens,
                    system=SYSTEM_PROMPT,
                    messages=[{"role": "user", "content": content}],
                    tools=[
                        {
                            "name": TOOL_NAME,
                            "description": "Emit the finished study guide.",
                            "input_schema": StudyGuide.model_json_schema(),
                        }
                    ],
                    tool_choice={"type": "auto"},  # some gateways reject forced tool use
                )
            except anthropic.APIError as exc:
                raise SummarizerError(f"Claude API error: {exc}") from exc
            if response.stop_reason == "max_tokens":
                problem = "The output was truncated; be more concise."
                continue
            call = next((b for b in response.content if b.type == "tool_use"), None)
            if call is None:
                problem = f"You must call `{TOOL_NAME}`."
                continue
            try:
                guide = StudyGuide.model_validate(call.input)
            except ValidationError as exc:
                problem = "Schema validation failed: " + "; ".join(
                    f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:3]
                )
                continue
            return GuideResult(guide, f"Claude (`{self._model}`)")
        raise SummarizerError(f"Claude returned no valid study guide: {problem}")


# ---------------------------------------------------------------------------
# Offline (deterministic, extractive)
# ---------------------------------------------------------------------------

_STOP = frozenset(
    [
        "a",
        "about",
        "above",
        "after",
        "again",
        "all",
        "also",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "below",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "down",
        "during",
        "each",
        "few",
        "for",
        "from",
        "further",
        "had",
        "has",
        "have",
        "having",
        "he",
        "her",
        "here",
        "hers",
        "him",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "me",
        "more",
        "most",
        "my",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "out",
        "over",
        "own",
        "same",
        "she",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "very",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "yours",
        "use",
        "used",
        "using",
        "also",
        "click",
        "see",
        "learn",
        "like",
        "get",
        "make",
    ]
)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_'-]{2,}")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_TERM = re.compile(r"^([A-Z][\w /&()-]{1,40}?)\s*[:\u2013\u2014]\s+(\S.{14,})$")
_DANGLING = re.compile(r"^(?:instead|however|also|but|and|or|so|then|thus|therefore)\b", re.I)
_IMPERATIVES = frozenset(
    {"enter", "in", "use", "open", "click", "select", "type", "go", "run", "create", "see"}
)
_NOT_TERMS = frozenset(
    {"note", "tip", "important", "warning", "example", "step", "caution", "remember"}
)
OFFLINE_NOTE = (
    "Quiz answers were chosen offline by comparing each option with the badge "
    "text (Trailhead does not publish them); verify against the module or re-run "
    "with a Claude backend for authoritative explanations."
)


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text) if w.lower() not in _STOP]


def _sentences(blocks: Sequence[Any]) -> list[str]:
    out: list[str] = []
    for block in blocks:
        if block.kind not in {"p", "li"}:
            continue
        for sentence in _SENTENCE_SPLIT.split(block.text):
            if _DANGLING.match(sentence):
                continue
            if 5 <= len(sentence.split()) <= 60:
                out.append(sentence.strip())
    return out


def _top(sentences: Sequence[str], freq: Counter[str], n: int) -> list[str]:
    """Top-``n`` sentences by frequency score, returned in document order."""

    def score(sentence: str) -> float:
        words = _words(sentence)
        return sum(freq[w] for w in words) / math.sqrt(len(words) or 1)

    ranked = sorted(range(len(sentences)), key=lambda i: (-score(sentences[i]), i))
    return [sentences[i] for i in sorted(ranked[:n])]


class OfflineSummarizer:
    def __init__(self, *, quiz_size: int = 8, points_per_unit: int = 5) -> None:
        self._quiz_size = quiz_size
        self._points = points_per_unit

    async def summarize(self, badge: Badge) -> GuideResult:
        unit_sentences = [_sentences(u.blocks) for u in badge.units]
        everything = [s for group in unit_sentences for s in group]
        freq = Counter(w for s in everything for w in _words(s))

        sections = [
            LearningSection(heading=unit.title, points=points)
            for unit, sentences in zip(badge.units, unit_sentences, strict=True)
            if (points := _top(sentences, freq, self._points))
        ]
        if not sections:
            sections = [
                LearningSection(heading="Content", points=["No extractable text was found."])
            ]
        lead = _top(everything, freq, 1)
        names = ", ".join(u.title for u in badge.units)
        overview = (
            f"{badge.title} ({badge.kind.label.lower()}) has {len(badge.units)} "
            f"unit(s): {names}." + (f" {lead[0]}" if lead else "")
        )
        guide = StudyGuide(
            overview=overview,
            key_learnings=sections,
            glossary=self._glossary(badge),
            code_examples=self._code(badge),
            revision_checklist=[f"I can explain the key ideas of {u.title}." for u in badge.units],
            quiz=self._quiz(badge, everything, freq),
        )
        return GuideResult(guide, "Offline extractive summariser", (OFFLINE_NOTE,))

    @staticmethod
    def _glossary(badge: Badge) -> list[Term]:
        terms: dict[str, Term] = {}
        for unit in badge.units:
            for block in unit.blocks:
                match = _TERM.match(block.text) if block.kind in {"p", "li"} else None
                if not match:
                    continue
                term = match.group(1).strip()
                definition = _SENTENCE_SPLIT.split(match.group(2).strip())[0]
                if (
                    term.lower() not in _NOT_TERMS
                    and term.split()[0].lower() not in _IMPERATIVES
                    and len(term.split()) <= 4
                    and len(definition.split()) >= 5
                ):
                    terms.setdefault(term.lower(), Term(term=term, definition=definition))
        return list(terms.values())[:15]

    @staticmethod
    def _code(badge: Badge) -> list[CodeExample]:
        blocks = [(u.title, b) for u in badge.units for b in u.blocks if b.kind == "code"]
        return [
            CodeExample(title=f"{title} - example {i}", code=block.text)
            for i, (title, block) in enumerate(blocks[:5], start=1)
        ]

    def _quiz(self, badge: Badge, sentences: list[str], freq: Counter[str]) -> list[QuizQuestion]:
        questions: list[QuizQuestion] = []
        content = {w for s in sentences for w in _words(s)}
        for unit in badge.units:
            questions.extend(_answer_scraped(item, content, sentences) for item in unit.quiz)
        remaining = self._quiz_size - len(questions)
        if remaining > 0:
            questions.extend(_cloze(sentences, freq, remaining, seed=badge.url))
        return questions


def _answer_scraped(item: QuizItem, content: set[str], sentences: Sequence[str]) -> QuizQuestion:
    option_words = [set(_words(o)) for o in item.options]
    spread = Counter(w for words in option_words for w in words)

    def score(words: set[str]) -> float:
        hits = sum(1 / spread[w] for w in words if w in content)
        return hits / (len(words) or 1)

    scores = [score(w) for w in option_words]
    best = scores.index(max(scores))
    target = set(_words(item.question)) | option_words[best]
    support = max(sentences, key=lambda s: len(target & set(_words(s))), default="")
    overlap = bool(support) and bool(target & set(_words(support)))
    why = "Offline best-effort pick: this option's wording best matches the badge text."
    if overlap:
        why += f" Supporting passage: \u201c{support}\u201d"
    return QuizQuestion(
        question=item.question,
        options=list(item.options),
        correct=[best],
        explanation=why,
    )


def _cloze(
    sentences: Sequence[str], freq: Counter[str], count: int, *, seed: str
) -> list[QuizQuestion]:
    rng = random.Random(seed)
    vocab = [w for w, n in sorted(freq.items(), key=lambda kv: (-kv[1], kv[0])) if len(w) >= 5]
    out: list[QuizQuestion] = []
    for sentence in _top(sentences, freq, len(sentences)):
        if len(out) >= count:
            break
        words = [w for w in dict.fromkeys(_words(sentence)) if len(w) >= 5]
        if not words:
            continue
        target = max(words, key=lambda w: (freq[w], len(w), w))
        pool = [w for w in vocab[:30] if w != target and w not in sentence.lower()]
        if len(pool) < 3:
            continue
        options = [target, *rng.sample(pool, 3)]
        rng.shuffle(options)
        blanked = re.sub(re.escape(target), "_____", sentence, count=1, flags=re.I)
        out.append(
            QuizQuestion(
                question=f"Fill in the blank: {blanked}",
                options=options,
                correct=[options.index(target)],
                explanation=f"The badge text states: \u201c{sentence}\u201d",
            )
        )
    return out


def build_summarizer(
    backend: Backend,
    *,
    credentials: ClaudeCredentials | None,
    model: str | None = None,
    max_chars: int = 120_000,
    quiz_size: int = 8,
) -> Summarizer:
    """Resolve ``auto`` to Claude when credentials exist, else offline."""
    if backend is Backend.AUTO:
        backend = Backend.CLAUDE if credentials else Backend.OFFLINE
    if backend is Backend.OFFLINE:
        return OfflineSummarizer(quiz_size=quiz_size)
    if credentials is None:
        raise SummarizerError(
            "No Claude credentials found. Set ANTHROPIC_API_KEY, configure apiKeyHelper "
            "in ~/.claude/settings.json, or pass --api-key-helper CMD."
        )
    return AnthropicSummarizer(
        credentials=credentials,
        model=model or credentials.model or DEFAULT_MODEL,
        max_chars=max_chars,
        quiz_size=quiz_size,
    )
