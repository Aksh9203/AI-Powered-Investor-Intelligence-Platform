import logging
from typing import Any, Dict, Optional

logger = logging.getLogger("backend.tools.yahoo_finance")


class YahooFinanceTool:
    """
    Yahoo Finance integration tool for fetching real-time market data,
    analyst targets, valuation multiples, and price performance.
    100% free and requires no API key.
    """

    def __init__(self):
        pass

    def fetch_live_market_data(self, ticker: str) -> Dict[str, Any]:
        """
        Fetches live market statistics and analyst consensus for a public company ticker.
        """
        clean_ticker = (ticker or "").strip().upper()
        if not clean_ticker:
            return {"success": False, "error": "Ticker symbol is required"}

        logger.info(f"Querying Yahoo Finance live market data for {clean_ticker}...")

        try:
            import yfinance as yf

            stock = yf.Ticker(clean_ticker)
            info = stock.info or {}

            # Handle case where ticker is not found
            if not info or ("currentPrice" not in info and "regularMarketPrice" not in info and "previousClose" not in info):
                return {
                    "success": False,
                    "ticker": clean_ticker,
                    "error": f"No live market data available for ticker '{clean_ticker}'"
                }

            current_price = info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose")
            prev_close = info.get("previousClose")
            
            day_change = None
            day_change_pct = None
            if current_price and prev_close:
                day_change = round(current_price - prev_close, 2)
                day_change_pct = round((day_change / prev_close) * 100, 2)

            market_cap = info.get("marketCap")
            market_cap_str = self._format_currency(market_cap) if market_cap else "N/A"

            trailing_pe = info.get("trailingPE")
            forward_pe = info.get("forwardPE")
            fifty_two_high = info.get("fiftyTwoWeekHigh")
            fifty_two_low = info.get("fiftyTwoWeekLow")
            target_mean_price = info.get("targetMeanPrice")
            recommendation = info.get("recommendationKey")

            return {
                "success": True,
                "ticker": clean_ticker,
                "company_name": info.get("shortName") or info.get("longName") or clean_ticker,
                "current_price": f"${current_price:,.2f}" if current_price else "N/A",
                "day_change": f"{day_change:+,.2f} ({day_change_pct:+.2f}%)" if day_change is not None else "N/A",
                "market_cap": market_cap_str,
                "market_cap_raw": market_cap,
                "fifty_two_week_range": f"${fifty_two_low:,.2f} - ${fifty_two_high:,.2f}" if (fifty_two_low and fifty_two_high) else "N/A",
                "trailing_pe": round(trailing_pe, 2) if trailing_pe else "N/A",
                "forward_pe": round(forward_pe, 2) if forward_pe else "N/A",
                "analyst_target_price": f"${target_mean_price:,.2f}" if target_mean_price else "N/A",
                "analyst_consensus": recommendation.upper() if recommendation else "N/A",
                "currency": info.get("currency", "USD"),
                "exchange": info.get("exchange", "NASDAQ")
            }

        except Exception as exc:
            logger.warning(f"Yahoo Finance fetch failed for {clean_ticker}: {exc}")
            return {
                "success": False,
                "ticker": clean_ticker,
                "error": str(exc)
            }

    @staticmethod
    def _format_currency(val: Optional[float]) -> str:
        if val is None:
            return "N/A"
        if val >= 1_000_000_000_000:
            return f"${val / 1_000_000_000_000:.2f}T"
        if val >= 1_000_000_000:
            return f"${val / 1_000_000_000:.2f}B"
        if val >= 1_000_000:
            return f"${val / 1_000_000:.2f}M"
        return f"${val:,.2f}"


yahoo_finance_tool = YahooFinanceTool()
