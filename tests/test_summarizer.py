from types import SimpleNamespace
from typing import Any

import anthropic
import pytest

from trailhead_docs import summarizer as summ_mod
from trailhead_docs.auth import ClaudeCredentials
from trailhead_docs.errors import SummarizerError
from trailhead_docs.models import Badge, Block, QuizItem, QuizQuestion, StudyGuide, Unit
from trailhead_docs.summarizer import (
    OFFLINE_NOTE,
    AnthropicSummarizer,
    Backend,
    OfflineSummarizer,
    build_summarizer,
    build_user_prompt,
)
from trailhead_docs.urls import BadgeKind

URL = "https://trailhead.salesforce.com/content/learn/modules/apex"


def badge(text_blocks: tuple[Block, ...], quiz: tuple[QuizItem, ...] = ()) -> Badge:
    return Badge(
        "Apex",
        URL,
        BadgeKind.MODULE,
        [Unit("Unit 1", URL + "/u1", text_blocks, quiz), Unit("Empty", URL + "/u2")],
    )


GOOD = {
    "overview": "o",
    "key_learnings": [{"heading": "h", "points": ["p"]}],
    "quiz": [{"question": "Why?", "options": ["a", "b"], "correct": [1], "explanation": "e"}],
}


class FakeClient:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self.create)

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def response(payload: dict[str, Any] | None, stop: str = "tool_use") -> Any:
    content = [SimpleNamespace(type="text", text="hi")]
    if payload is not None:
        content.append(SimpleNamespace(type="tool_use", input=payload))
    return SimpleNamespace(content=content, stop_reason=stop)


def test_quiz_question_validation() -> None:
    with pytest.raises(ValueError, match="out of range"):
        QuizQuestion(question="Why?", options=["a", "b"], correct=[2], explanation="e")
    with pytest.raises(ValueError, match="duplicate"):
        QuizQuestion(question="Why?", options=["a", "b"], correct=[0, 0], explanation="e")
    assert StudyGuide.model_validate(GOOD).quiz[0].correct == [1]


def test_build_user_prompt_truncates_and_includes_quiz(text_blocks: tuple[Block, ...]) -> None:
    prompt = build_user_prompt(
        badge(text_blocks, (QuizItem("Why?", ("a", "b")),)), max_chars=20000, quiz_size=6
    )
    assert "=== UNIT 1: Unit 1 ===" in prompt and "at least 6 questions" in prompt
    assert '"question": "Why?"' in prompt and "[... truncated ...]" not in prompt
    long = Badge("B", URL, BadgeKind.MODULE, [Unit("U", URL + "/u", (Block("p", "x" * 5000),))])
    assert "[... truncated ...]" in build_user_prompt(long, max_chars=600, quiz_size=1)
    plain = build_user_prompt(long, max_chars=100_000, quiz_size=1)
    assert "Knowledge-check" not in plain


async def test_anthropic_success(text_blocks: tuple[Block, ...]) -> None:
    client = FakeClient(response(GOOD))
    result = await AnthropicSummarizer(client=client, model="m").summarize(badge(text_blocks))
    assert result.generator == "Claude (`m`)" and result.guide.overview == "o"
    call = client.calls[0]
    assert call["tool_choice"] == {"type": "auto"}
    assert call["tools"][0]["input_schema"]["type"] == "object"


async def test_anthropic_retries_then_succeeds(text_blocks: tuple[Block, ...]) -> None:
    client = FakeClient(response(None, stop="max_tokens"), response(GOOD))
    summarizer = AnthropicSummarizer(client=client)
    assert (await summarizer.summarize(badge(text_blocks))).guide.overview == "o"
    assert "truncated" in client.calls[1]["messages"][0]["content"]


@pytest.mark.parametrize(
    "bad",
    [response(None), response({"overview": "x"})],
    ids=["no-tool-call", "invalid-schema"],
)
async def test_anthropic_gives_up(bad: Any, text_blocks: tuple[Block, ...]) -> None:
    client = FakeClient(bad, bad, bad)
    with pytest.raises(SummarizerError, match="no valid study guide"):
        await AnthropicSummarizer(client=client).summarize(badge(text_blocks))


async def test_anthropic_api_error(text_blocks: tuple[Block, ...]) -> None:
    err = anthropic.APIError("boom", request=None, body=None)  # type: ignore[arg-type]
    with pytest.raises(SummarizerError, match="Claude API error"):
        await AnthropicSummarizer(client=FakeClient(err)).summarize(badge(text_blocks))


def test_anthropic_builds_default_client() -> None:
    s = AnthropicSummarizer(api_key="sk-test")
    assert isinstance(s._client, anthropic.AsyncAnthropic)


async def test_offline_with_scraped_quiz(text_blocks: tuple[Block, ...]) -> None:
    quiz = (
        QuizItem(
            "How do you represent a record in Apex?",
            ("Every record is natively represented as an sObject", "Using only JSON", "Never"),
        ),
        QuizItem("Unrelated?", ("zzz", "yyy")),
    )
    result = await OfflineSummarizer(quiz_size=3).summarize(badge(text_blocks, quiz))
    guide = result.guide
    assert result.notes == (OFFLINE_NOTE,)
    assert guide.quiz[0].correct == [0] and "Supporting passage" in guide.quiz[0].explanation
    assert guide.quiz[1].correct == [0] and "Supporting passage" not in guide.quiz[1].explanation
    assert len(guide.quiz) == 3  # 2 scraped + 1 cloze
    assert guide.key_learnings[0].heading == "Unit 1"
    assert all("Instead" not in p for p in guide.key_learnings[0].points)
    assert [t.term for t in guide.glossary] == ["Governor Limits"]  # junk terms rejected
    assert guide.code_examples[0].title == "Unit 1 - example 1"
    assert guide.revision_checklist[1] == "I can explain the key ideas of Empty."
    assert "2 unit(s)" in guide.overview


async def test_offline_cloze_is_deterministic_and_valid(text_blocks: tuple[Block, ...]) -> None:
    extra = (
        *text_blocks,
        Block("p", "Salesforce triggers execute before or after records are saved to databases."),
        Block("p", "Developers often debug transactions using debug logs inside Salesforce orgs."),
    )
    first = await OfflineSummarizer(quiz_size=4).summarize(badge(extra))
    second = await OfflineSummarizer(quiz_size=4).summarize(badge(extra))
    assert first.guide == second.guide
    for q in first.guide.quiz:
        assert q.question.startswith("Fill in the blank:") and "_____" in q.question
        assert len(q.options) == 4 and len(q.correct) == 1


async def test_offline_empty_badge() -> None:
    empty = Badge("E", URL, BadgeKind.PROJECT, [Unit("U", URL + "/u", (Block("code", "x"),))])
    result = await OfflineSummarizer().summarize(empty)
    assert result.guide.key_learnings[0].heading == "Content"
    assert result.guide.quiz == [] and result.guide.glossary == []
    assert "project" in result.guide.overview


async def test_offline_cloze_skips_sentences_without_distractors_or_long_words() -> None:
    blocks = (Block("p", "One two three four five six."), Block("p", "Tiny cat sat on mat now."))
    result = await OfflineSummarizer().summarize(badge(blocks))
    assert result.guide.quiz == []


def test_build_summarizer() -> None:
    creds = ClaudeCredentials("k", "t", model="gw-model")
    assert isinstance(build_summarizer(Backend.AUTO, credentials=None), OfflineSummarizer)
    assert isinstance(build_summarizer(Backend.OFFLINE, credentials=creds), OfflineSummarizer)
    auto = build_summarizer(Backend.AUTO, credentials=creds)
    assert isinstance(auto, AnthropicSummarizer) and auto._model == "gw-model"
    explicit = build_summarizer(Backend.CLAUDE, credentials=creds, model="m")
    assert isinstance(explicit, AnthropicSummarizer) and explicit._model == "m"
    plain = build_summarizer(Backend.CLAUDE, credentials=ClaudeCredentials("k", "t"))
    assert isinstance(plain, AnthropicSummarizer) and plain._model == summ_mod.DEFAULT_MODEL
    with pytest.raises(SummarizerError, match="apiKeyHelper"):
        build_summarizer(Backend.CLAUDE, credentials=None)


def test_client_uses_gateway_url_and_headers() -> None:
    creds = ClaudeCredentials(
        "tok", "apiKeyHelper", base_url="https://gw.example", headers={"x-h": "v"}
    )
    s = AnthropicSummarizer(credentials=creds)
    assert str(s._client.base_url).startswith("https://gw.example")
    assert s._client.default_headers["Authorization"] == "Bearer tok"
    assert s._client.default_headers["x-h"] == "v"


async def test_401_refreshes_key_via_helper_and_retries(
    text_blocks: tuple[Block, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    auth_err = anthropic.AuthenticationError.__new__(anthropic.AuthenticationError)
    first = FakeClient(auth_err)
    second = FakeClient(response(GOOD))
    monkeypatch.setattr(summ_mod, "run_key_helper", lambda cmd: "fresh")
    s = AnthropicSummarizer(client=first, credentials=ClaudeCredentials("old", "t", helper="h"))
    monkeypatch.setattr(AnthropicSummarizer, "_make_client", staticmethod(lambda c: second))
    result = await s.summarize(badge(text_blocks))
    assert result.guide.quiz and s._credentials.api_key == "fresh"


async def test_401_without_helper_is_reported(text_blocks: tuple[Block, ...]) -> None:
    auth_err = anthropic.AuthenticationError.__new__(anthropic.AuthenticationError)
    s = AnthropicSummarizer(client=FakeClient(auth_err), credentials=ClaudeCredentials("k", "t"))
    with pytest.raises(SummarizerError, match="Claude API error"):
        await s.summarize(badge(text_blocks))


async def test_offline_ignores_out_of_range_sentences_and_respects_quiz_size() -> None:
    blocks = (Block("p", "Too short."), Block("p", " ".join(["word"] * 70) + "."))
    guide = (await OfflineSummarizer().summarize(badge(blocks))).guide
    assert guide.key_learnings[0].heading == "Content"
    quiz = (QuizItem("First one?", ("aaa", "bbb")), QuizItem("Second one?", ("ccc", "ddd")))
    capped = await OfflineSummarizer(quiz_size=1).summarize(badge((), quiz))
    assert len(capped.guide.quiz) == 2
