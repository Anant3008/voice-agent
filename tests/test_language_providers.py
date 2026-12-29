import json
from unittest.mock import patch

import httpx
import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ValidationError

from app import language

CUSTOMER_REPLY = "AC se paani leak ho raha hai, mandir ke paas, 2 pm."
DETAILS = language.Extraction(problem="AC leaking water", landmark="mandir", hour=14)


@pytest.fixture(autouse=True)
def provider_cache():
    language.extraction_chain.cache_clear()
    yield
    language.extraction_chain.cache_clear()


@pytest.mark.parametrize(
    ("provider", "adapter"),
    [
        ("gemini", language.ChatGoogleGenerativeAI),
        ("groq", language.ChatGroq),
    ],
)
def test_selected_adapter_parses_repair_details(monkeypatch, provider, adapter):
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-token")
    monkeypatch.setenv("GROQ_API_KEY", "fixture-token")
    output = DETAILS.model_dump()
    message = AIMessage(content=json.dumps(output))
    if provider == "groq":
        message = AIMessage(
            content="", tool_calls=[{"name": "Extraction", "args": output, "id": "test-call"}]
        )
    result = ChatResult(generations=[ChatGeneration(message=message)])
    # Exercise the actual adapter's schema binding and parser without network credentials.
    with patch.object(adapter, "_generate", return_value=result) as generate:
        assert language.extract(CUSTOMER_REPLY, "problem", []) == DETAILS
        assert generate.call_count == 1
        assert CUSTOMER_REPLY in generate.call_args.args[0][-1].content


@pytest.mark.parametrize("provider", ["gemini", "groq", "ollama"])
def test_cloud_provider_requires_its_own_key(monkeypatch, provider):
    monkeypatch.setenv("LLM_PROVIDER", provider)
    key_name = f"{provider.upper()}_API_KEY"
    monkeypatch.delenv(key_name, raising=False)
    with pytest.raises(ValueError, match=key_name):
        language.extraction_chain()


def test_unknown_provider_fails_configuration(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "unknown")
    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        language.extraction_chain()


def test_offline_is_explicit_even_when_cloud_key_exists(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-token")
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    assert language.extract("AC leaks", "problem", []) == language.Extraction(problem="AC leaks")


def test_opt_out_bypasses_the_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    with patch.object(language, "extraction_chain") as chain:
        assert language.extract("Do not call me again", "", []).intent == "stop"
    chain.assert_not_called()


@pytest.mark.parametrize("valid_json", [True, False])
def test_ollama_cloud_sends_authenticated_chat_and_validates_response(monkeypatch, valid_json):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_API_KEY", "fixture-token")
    monkeypatch.setenv("OLLAMA_MODEL", "gemma4:31b")

    def send(client, request, **kwargs):
        assert str(request.url) == "https://ollama.com/api/chat"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        body = json.loads(request.content)
        assert body["model"] == "gemma4:31b"
        assert body.get("format") is None
        assert "Return only JSON" in body["messages"][0]["content"]
        assert CUSTOMER_REPLY in body["messages"][-1]["content"]
        response = {
            "message": {
                "role": "assistant",
                "content": DETAILS.model_dump_json() if valid_json else '{"hour": 99}',
            },
            "done": True,
        }
        return httpx.Response(200, content=json.dumps(response) + "\n", request=request)

    assert "fixture-token" not in repr(language.extraction_chain())
    with patch.object(httpx.Client, "send", autospec=True, side_effect=send):
        if valid_json:
            assert language.extract(CUSTOMER_REPLY, "problem", []) == DETAILS
        else:
            with pytest.raises(OutputParserException):
                language.extract(CUSTOMER_REPLY, "problem", [])


def test_cloud_understands_negated_cancellation(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-token")
    message = AIMessage(content=json.dumps({"intent": "reschedule", "hour": 14}))
    result = ChatResult(generations=[ChatGeneration(message=message)])
    with patch.object(language.ChatGoogleGenerativeAI, "_generate", return_value=result):
        extracted = language.extract("रद्द नहीं करना, बस दो बजे कर दीजिए", "hour", [])
    assert extracted.intent == "reschedule" and extracted.hour == 14


@pytest.mark.parametrize(
    "preference",
    [
        {"start_hour": 25},
        {"start_hour": 17, "end_hour": 12},
        {"excluded_hours": [99]},
        {"earliest": "yes"},
    ],
)
def test_invalid_model_time_constraints_are_rejected(preference):
    with pytest.raises(ValidationError):
        language.Extraction.model_validate({"time_preference": preference})
