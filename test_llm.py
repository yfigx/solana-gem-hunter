import asyncio
import pytest
import llm


def test_parse_reply_ok():
    assert llm.parse_reply({"choices": [{"message": {"content": " hi "}}]}) == "hi"


@pytest.mark.parametrize("bad", [{}, {"choices": []}, {"choices": [{"message": {"content": ""}}]}, None])
def test_parse_reply_bad(bad):
    with pytest.raises(llm.LLMError):
        llm.parse_reply(bad)


def test_prompt_limits_rows():
    rows = [{"word": f"w{i}", "count": i, "volume": 1.5} for i in range(30)]
    assert len(llm.build_prompt(rows)[1]["content"].split("\n")[1]) > 0
    assert "w14" in llm.build_prompt(rows)[1]["content"] and "w15" not in llm.build_prompt(rows)[1]["content"]


def test_no_key(monkeypatch):
    monkeypatch.delenv("CHEAPDEV_API_KEY", raising=False)
    assert not llm.enabled()
    with pytest.raises(llm.LLMError):
        asyncio.run(llm.chat(None, []))


def test_empty_rows():
    with pytest.raises(llm.LLMError):
        asyncio.run(llm.narratives_summary(None, []))
