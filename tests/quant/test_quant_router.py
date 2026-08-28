from __future__ import annotations


def test_quant_router_is_registered_on_main_app() -> None:
    """主应用必须挂载量化 Router（Q7 集成要求）。

    通过 OpenAPI schema 断言，不发起真实请求，不触碰 service 单例。
    """
    from api.main import app

    schema = app.openapi()
    paths = schema["paths"]

    assert "/api/quant/data/status" in paths
    assert "/api/quant/backtests" in paths
    assert "/api/quant/backtests/{run_id}" in paths
    assert "/api/quant/backtests/{run_id}/report" in paths
    assert "/api/quant/optimizations/stocks/{ts_code}" in paths
    assert "/api/quant/optimizations/{run_id}" in paths
