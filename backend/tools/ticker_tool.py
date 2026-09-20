import logging
import os
import re
from typing import Dict, Any, Optional
import httpx

logger = logging.getLogger("backend.tools.ticker")

# Comprehensive offline dictionary of major publicly traded companies
POPULAR_TICKERS = {
    "apple": {"company": "Apple Inc.", "ticker": "AAPL", "cik": "0000320193"},
    "aapl": {"company": "Apple Inc.", "ticker": "AAPL", "cik": "0000320193"},
    "microsoft": {"company": "Microsoft Corporation", "ticker": "MSFT", "cik": "0000789019"},
    "msft": {"company": "Microsoft Corporation", "ticker": "MSFT", "cik": "0000789019"},
    "tesla": {"company": "Tesla, Inc.", "ticker": "TSLA", "cik": "0001318605"},
    "tsla": {"company": "Tesla, Inc.", "ticker": "TSLA", "cik": "0001318605"},
    "amazon": {"company": "Amazon.com, Inc.", "ticker": "AMZN", "cik": "0001018724"},
    "amzn": {"company": "Amazon.com, Inc.", "ticker": "AMZN", "cik": "0001018724"},
    "google": {"company": "Alphabet Inc.", "ticker": "GOOGL", "cik": "0001652044"},
    "alphabet": {"company": "Alphabet Inc.", "ticker": "GOOGL", "cik": "0001652044"},
    "googl": {"company": "Alphabet Inc.", "ticker": "GOOGL", "cik": "0001652044"},
    "goog": {"company": "Alphabet Inc.", "ticker": "GOOG", "cik": "0001652044"},
    "nvidia": {"company": "NVIDIA Corporation", "ticker": "NVDA", "cik": "0001045810"},
    "nvda": {"company": "NVIDIA Corporation", "ticker": "NVDA", "cik": "0001045810"},
    "meta": {"company": "Meta Platforms, Inc.", "ticker": "META", "cik": "0001326801"},
    "facebook": {"company": "Meta Platforms, Inc.", "ticker": "META", "cik": "0001326801"},
    "netflix": {"company": "Netflix, Inc.", "ticker": "NFLX", "cik": "0001065280"},
    "nflx": {"company": "Netflix, Inc.", "ticker": "NFLX", "cik": "0001065280"},
    "berkshire": {"company": "Berkshire Hathaway Inc.", "ticker": "BRK-B", "cik": "0001067983"},
    "jpmorgan": {"company": "JPMorgan Chase & Co.", "ticker": "JPM", "cik": "0000019617"},
    "jpm": {"company": "JPMorgan Chase & Co.", "ticker": "JPM", "cik": "0000019617"},
    "visa": {"company": "Visa Inc.", "ticker": "V", "cik": "0001403161"},
    "walmart": {"company": "Walmart Inc.", "ticker": "WMT", "cik": "0000104169"},
    "wmt": {"company": "Walmart Inc.", "ticker": "WMT", "cik": "0000104169"},
    "disney": {"company": "The Walt Disney Company", "ticker": "DIS", "cik": "0001744489"},
    "dis": {"company": "The Walt Disney Company", "ticker": "DIS", "cik": "0001744489"},
}


class TickerTool:
    """
    Resolves corporate names to standard stock tickers and SEC CIK numbers.
    """

    def __init__(self):
        self.user_agent = os.getenv(
            "SEC_EDGAR_USER_AGENT",
            "InvestorIntelligencePlatform research@investor-intelligence.com"
        )
        self._online_cache: Optional[Dict[str, Any]] = None

    def resolve(self, query: str) -> Dict[str, Any]:
        """
        Resolves a company name or ticker query to official CIK and ticker symbol.
        """
        cleaned = re.sub(r'[^a-zA-Z0-9\s]', '', query.strip().lower())
        
        # 1. Check direct popular mapping
        if cleaned in POPULAR_TICKERS:
            data = POPULAR_TICKERS[cleaned]
            return {
                "success": True,
                "company": data["company"],
                "ticker": data["ticker"],
                "cik": str(data["cik"]).zfill(10)
            }

        # 2. Check tokenized partial matches in popular list
        tokens = cleaned.split()
        for token in tokens:
            if token in POPULAR_TICKERS:
                data = POPULAR_TICKERS[token]
                return {
                    "success": True,
                    "company": data["company"],
                    "ticker": data["ticker"],
                    "cik": str(data["cik"]).zfill(10)
                }

        # 3. Online lookup via SEC company tickers JSON
        try:
            sec_data = self._fetch_sec_tickers()
            if sec_data:
                for entry in sec_data.values():
                    c_title = entry.get("title", "").lower()
                    c_ticker = entry.get("ticker", "").lower()
                    if cleaned == c_ticker or cleaned in c_title or c_title in cleaned:
                        return {
                            "success": True,
                            "company": entry.get("title"),
                            "ticker": entry.get("ticker"),
                            "cik": str(entry.get("cik_str")).zfill(10)
                        }
        except Exception as exc:
            logger.warning(f"Online SEC ticker resolution failed: {exc}")

        return {
            "success": False,
            "error": f"Could not resolve company name or ticker for '{query}'",
            "company": query,
            "ticker": query.upper(),
            "cik": None
        }

    def _fetch_sec_tickers(self) -> Optional[Dict[str, Any]]:
        if self._online_cache is not None:
            return self._online_cache

        url = "https://www.sec.gov/files/company_tickers.json"
        headers = {"User-Agent": self.user_agent}
        try:
            with httpx.Client(timeout=5.0) as client:
                res = client.get(url, headers=headers)
                if res.status_code == 200:
                    self._online_cache = res.json()
                    return self._online_cache
        except Exception as exc:
            logger.warning(f"Failed to fetch SEC tickers online: {exc}")
        return None


ticker_tool = TickerTool()
