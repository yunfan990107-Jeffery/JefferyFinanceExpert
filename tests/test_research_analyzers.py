import asyncio
import json
import time

from research_snapshot_samples import make_snapshot


def test_analyzers_run_concurrently(monkeypatch):
    from core.research_analyzers import run_analyzers

    async def fake_chat(_system_prompt, user_prompt, max_tokens=800, **kwargs):
        await asyncio.sleep(0.05)
        dimension = json.loads(user_prompt)["dimension"]
        return json.dumps(
            {
                "dimension": dimension,
                "score": 70,
                "summary": "ok",
                "evidence": [],
                "risks": [],
                "details": "detail",
                "failed": False,
                "error": "",
            }
        )

    monkeypatch.setattr("core.research_analyzers.achat", fake_chat)
    started = time.perf_counter()
    results = asyncio.run(run_analyzers(make_snapshot(), []))

    assert len(results) == 4
    assert time.perf_counter() - started < 0.15
    assert all(not result.failed for result in results)


def test_invalid_analyzer_result_degrades_only_that_dimension(monkeypatch):
    from core.research_analyzers import run_analyzers

    async def fake_chat(_system_prompt, user_prompt, **_kwargs):
        dimension = json.loads(user_prompt)["dimension"]
        if dimension == "technical":
            return "not-json"
        return json.dumps(
            {
                "dimension": dimension,
                "score": 60,
                "summary": "ok",
                "evidence": [],
                "risks": [],
                "details": "detail",
            }
        )

    monkeypatch.setattr("core.research_analyzers.achat", fake_chat)
    results = asyncio.run(run_analyzers(make_snapshot(), []))

    failed = [result for result in results if result.failed]
    assert [result.dimension for result in failed] == ["technical"]
    assert failed[0].error == "ANALYZER_INVALID_OUTPUT"


def test_default_deepseek_model(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_THINKING", raising=False)
    from core.config import Config

    config = Config()
    assert config.llm_model == "deepseek-v4-flash"
    assert config.llm_base_url == "https://api.deepseek.com"
    assert config.llm_thinking == "enabled"


def test_chat_sends_json_and_thinking_options(monkeypatch):
    from core import llm_client

    captured = {}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(type(llm_client.config), "llm_ready", lambda self: True)

    def fake_post(_url, **kwargs):
        captured.update(kwargs["json"])
        return Response()

    monkeypatch.setattr(llm_client.requests, "post", fake_post)
    llm_client.chat("system", "user", json_mode=True, thinking="enabled")

    assert captured["response_format"] == {"type": "json_object"}
    assert captured["thinking"] == {"type": "enabled"}


def test_analyzer_prompt_contains_strict_output_schema(monkeypatch):
    from core.research_analyzers import run_analyzers

    prompts = []

    async def fake_chat(_system, user, **_kwargs):
        payload = json.loads(user)
        prompts.append(payload)
        return json.dumps(
            {
                "dimension": payload["dimension"],
                "score": 50,
                "summary": "ok",
                "evidence": [],
                "risks": [],
                "details": "detail",
            }
        )

    monkeypatch.setattr("core.research_analyzers.achat", fake_chat)
    asyncio.run(run_analyzers(make_snapshot(), []))

    assert all("properties" in prompt["output_schema"] for prompt in prompts)


def test_analyzer_prompts_only_include_dimension_relevant_snapshot_data(monkeypatch):
    from core.research_analyzers import run_analyzers

    prompts = {}

    async def fake_chat(_system, user, **_kwargs):
        payload = json.loads(user)
        prompts[payload["dimension"]] = payload["snapshot"]
        return json.dumps(
            {
                "dimension": payload["dimension"],
                "score": 50,
                "summary": "ok",
                "evidence": [],
                "risks": [],
                "details": "detail",
            }
        )

    snapshot = make_snapshot(
        news_events=[{"title": "示例新闻"}],
        industry_macro={"industry": "银行", "macro": "稳健"},
    )
    monkeypatch.setattr("core.research_analyzers.achat", fake_chat)
    asyncio.run(run_analyzers(snapshot, []))

    assert len(prompts["technical"]["kline"]) <= 120
    assert "fundamentals" not in prompts["technical"]
    assert "news_events" not in prompts["technical"]

    assert "fundamentals" in prompts["fundamental"]
    assert "valuation" in prompts["fundamental"]
    assert "kline" not in prompts["fundamental"]

    assert "industry_macro" in prompts["industry_macro"]
    assert "kline" not in prompts["industry_macro"]
    assert "fundamentals" not in prompts["industry_macro"]

    assert "news_events" in prompts["news_event"]
    assert "kline" not in prompts["news_event"]
    assert "fundamentals" not in prompts["news_event"]


def test_structured_analyzers_disable_thinking_to_preserve_json_budget(monkeypatch):
    from core.research_analyzers import run_analyzers

    options = []

    async def fake_chat(system_prompt, _user, **kwargs):
        options.append(kwargs)
        dimension = system_prompt.rsplit(":", 1)[-1].split("。", 1)[0]
        return json.dumps(
            {
                "dimension": dimension,
                "score": 50,
                "summary": "ok",
                "evidence": [],
                "risks": [],
                "details": "detail",
            }
        )

    monkeypatch.setattr("core.research_analyzers.achat", fake_chat)
    asyncio.run(run_analyzers(make_snapshot(), []))

    assert options
    assert all(option["thinking"] == "disabled" for option in options)
