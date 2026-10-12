import os
import sys

sys.path.insert(0, os.path.abspath("."))

from backend.tools.ticker_tool import ticker_tool
from backend.agents.research_agent import research_agent
from backend.database.save_metrics import parse_currency

from backend.tools.yahoo_finance_tool import yahoo_finance_tool

def test_ticker_tool():
    res = ticker_tool.resolve("Apple")
    assert res["success"] is True
    assert res["ticker"] == "AAPL"
    assert res["cik"] == "0000320193"
    print("[PASS] ticker_tool.resolve('Apple') passed:", res)

    res_tsla = ticker_tool.resolve("Tesla")
    assert res_tsla["success"] is True
    assert res_tsla["ticker"] == "TSLA"
    print("[PASS] ticker_tool.resolve('Tesla') passed:", res_tsla)

def test_yahoo_finance_tool():
    market_data = yahoo_finance_tool.fetch_live_market_data("AAPL")
    assert market_data["success"] is True
    assert market_data["ticker"] == "AAPL"
    assert "current_price" in market_data
    assert "market_cap" in market_data
    print("[PASS] yahoo_finance_tool.fetch_live_market_data('AAPL') passed:", market_data["current_price"])

def test_currency_parser():
    assert parse_currency("$391,035") == 391035.0
    assert parse_currency("(500)") == -500.0
    assert parse_currency("$0") == 0.0
    assert parse_currency(None) == 0.0
    print("[PASS] parse_currency passed including parenthesized negatives")

def test_research_agent():
    agent_output = research_agent.run("Give me a report on Apple")
    assert agent_output["success"] is True
    assert "Apple" in agent_output["answer"]
    assert len(agent_output["tools_used"]) > 0
    print("[PASS] research_agent.run('Give me a report on Apple') passed")

if __name__ == "__main__":
    test_ticker_tool()
    test_yahoo_finance_tool()
    test_currency_parser()
    test_research_agent()
    print("All agent and tool unit tests passed!")
