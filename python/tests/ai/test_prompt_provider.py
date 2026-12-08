"""Prompt files and provider selection."""

from __future__ import annotations

import pytest

from tally.ai.claude import ClaudeProvider
from tally.ai.prompt import PromptError, load_prompt, parse_prompt
from tally.ai.provider import LLMRequest, OfflineProvider, ProviderError, make_provider
from tests.conftest import fake_secret

GOOD = "---\nid: demo\nversion: 3\n---\n# system\n\nBe brief.\n\n# user\n\nHi {name}.\n"


def test_parse_and_render() -> None:
    p = parse_prompt(GOOD)
    assert (p.id, p.version, p.ref) == ("demo", "3", "demo@3")
    assert p.system == "Be brief."
    assert p.render(name="Ada") == "Hi Ada."


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# system\nx\n# user\ny", "front-matter"),
        ("---\nid demo\n---\n# system\nx\n# user\ny", "bad front-matter"),
        ("---\nid: demo\n---\n# system\nx\n# user\ny", "id and version"),
        ("---\nid: d\nversion: 1\n---\n# system\nx\n", "exactly one"),
    ],
)
def test_bad_prompt_files(text: str, message: str) -> None:
    with pytest.raises(PromptError, match=message):
        parse_prompt(text)


def test_render_requires_exact_placeholders() -> None:
    p = parse_prompt(GOOD)
    with pytest.raises(PromptError, match="needs"):
        p.render()
    with pytest.raises(PromptError, match="needs"):
        p.render(name="x", extra="y")


@pytest.mark.parametrize("name", ["brief", "categorize", "qa"])
def test_bundled_prompts_load_with_versions(name: str) -> None:
    p = load_prompt(name)
    assert p.id == name
    assert p.version.isdigit()
    assert p.system
    assert p.user


def test_load_prompt_rejects_odd_names() -> None:
    with pytest.raises(PromptError, match="bad prompt name"):
        load_prompt("../secrets")


def test_make_provider_modes() -> None:
    key = fake_secret("sk-ant-", "test-0000000000")
    assert isinstance(make_provider(env={}), OfflineProvider)
    assert isinstance(make_provider("offline", env={"ANTHROPIC_API_KEY": key}), OfflineProvider)
    claude = make_provider(env={"ANTHROPIC_API_KEY": key, "TALLY_MODEL": "claude-sonnet-5-5"})
    assert isinstance(claude, ClaudeProvider)
    assert claude.model == "claude-sonnet-5-5"
    with pytest.raises(ValueError, match="TALLY_AI"):
        make_provider("gpt", env={})


def test_offline_provider_needs_a_template() -> None:
    with pytest.raises(ProviderError, match="no template"):
        OfflineProvider().complete(LLMRequest(task="unknown", system="", messages=[]))


def test_bad_effort_is_rejected() -> None:
    key = fake_secret("sk-ant-", "test-0000000000")
    with pytest.raises(ValueError, match="TALLY_EFFORT"):
        ClaudeProvider(env={"ANTHROPIC_API_KEY": key, "TALLY_EFFORT": "extreme"})


def test_claude_client_uses_the_key_from_the_mapping_it_was_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # make_provider(env=...) decides from this mapping; the client must send the same key.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    key = fake_secret("sk-ant-", "test-1111111111")
    provider = make_provider(env={"TALLY_AI": "auto", "ANTHROPIC_API_KEY": key})
    assert isinstance(provider, ClaudeProvider)
    assert provider._client.api_key == key
