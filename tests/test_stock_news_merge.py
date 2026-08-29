import pandas as pd


def test_search_news_merges_code_and_name_results(monkeypatch):
    from core import stock_news

    frames = {
        "600000": pd.DataFrame(
            [{"新闻标题": "代码命中的公告", "发布时间": "2026-08-15", "文章来源": "交易所"}]
        ),
        "浦发银行": pd.DataFrame(
            [{"新闻标题": "名称命中的报道", "发布时间": "2026-08-15", "文章来源": "财联社"}]
        ),
    }

    class FakeAk:
        @staticmethod
        def stock_news_em(stock):
            return frames[stock]

    monkeypatch.setitem(__import__("sys").modules, "akshare", FakeAk)

    result = stock_news.search_news("600000", "浦发银行", limit=20)

    assert {item["title"] for item in result} == {"代码命中的公告", "名称命中的报道"}
