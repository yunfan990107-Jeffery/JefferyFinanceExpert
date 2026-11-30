from core import market_sync


def test_start_reserves_the_job_before_the_thread_runs(monkeypatch):
    jobs = []

    class Thread:
        def __init__(self, target, args, daemon):
            jobs.append((target, args, daemon))

        def start(self):
            pass

    monkeypatch.setattr(market_sync, "Thread", Thread)
    monkeypatch.setattr(market_sync, "_sync_status", {"running": False, "log": []})
    intelligence = object()

    assert market_sync.start(intelligence)["ok"]
    assert market_sync.status()["running"]
    assert not market_sync.start(intelligence)["ok"]
    assert jobs == [(market_sync._run_sync, (intelligence,), True)]
