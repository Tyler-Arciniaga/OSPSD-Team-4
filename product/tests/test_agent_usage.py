from scripts.agent_usage import percentile, summarize


def test_summarize_counts_calls_tokens_and_429s() -> None:
    rows = [
        {
            "scenario": "focus",
            "success": True,
            "elapsed_s": 1.0,
            "turns": [
                {
                    "status": 200,
                    "latency_s": 0.5,
                    "usage": {"promptTokenCount": 100, "candidatesTokenCount": 10},
                },
                {"status": 429, "latency_s": 0.1, "usage": None},
            ],
            "product_requests": [{"path": "/v1/focus-day"}],
        }
    ]
    lines = summarize(rows)
    assert "model calls per task: mean 2.00, max 2" in lines
    assert "input tokens per task: mean 100, max 100" in lines
    assert "429 turns: 1" in lines
    assert "product requests by path: /v1/focus-day 1" in lines


def test_percentile_uses_nearest_rank() -> None:
    assert percentile([1, 2, 3, 4], 50) == 2
    assert percentile([1, 2, 3, 4], 95) == 4
