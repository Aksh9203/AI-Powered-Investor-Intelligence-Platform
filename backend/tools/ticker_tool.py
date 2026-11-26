import logging
import re
from typing import Dict, Any, List, Optional
import httpx

from backend.config.settings import get_settings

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

LEGAL_SUFFIXES = {"the", "inc", "incorporated", "corp", "corporation", "co", "company", "com", "ltd", "limited", "plc", "llc"}


def normalize_company_name(name: str) -> str:
    """'Microsoft Corporation' -> 'microsoft', 'Coca-Cola Co' -> 'coca cola', '???' -> ''."""
    words = re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).split()
    return " ".join(w for w in words if w not in LEGAL_SUFFIXES)


# Aliases plus each company's normalized legal name ("apple", "aapl", and "apple" from "Apple Inc.")
POPULAR_INDEX = {**{normalize_company_name(d["company"]): d for d in POPULAR_TICKERS.values()}, **POPULAR_TICKERS}


class TickerTool:
    """
    Resolves corporate names to standard stock tickers and SEC CIK numbers.
    """

    def __init__(self):
        self.user_agent = get_settings().SEC_EDGAR_USER_AGENT
        self._online_cache: Optional[Dict[str, Any]] = None

    def resolve(self, query: str) -> Dict[str, Any]:
        """
        Resolves a company name or ticker query to official CIK and ticker symbol.
        """
        key = normalize_company_name(query)

        # 1. Check popular aliases and legal names
        if key in POPULAR_INDEX:
            data = POPULAR_INDEX[key]
            return {
                "success": True,
                "company": data["company"],
                "ticker": data["ticker"],
                "cik": str(data["cik"]).zfill(10)
            }

        # 2. Online lookup via SEC company tickers JSON: exact ticker, then exact name, then whole-word name prefix
        try:
            sec_data = self._fetch_sec_tickers() if key else None
            if sec_data:
                entries = list(sec_data.values())
                symbol = query.strip().upper()
                entry = (
                    next((e for e in entries if e.get("ticker", "").upper() == symbol), None)
                    or next((e for e in entries if normalize_company_name(e.get("title", "")) == key), None)
                    or next((e for e in entries if normalize_company_name(e.get("title", "")).startswith(key + " ")), None)
                )
                if entry:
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

    @staticmethod
    def same_company(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
        """Compares two resolve() results by CIK, or by normalized name when either is unresolved."""
        if a.get("cik") and b.get("cik"):
            return a["cik"] == b["cik"]
        name = normalize_company_name(a.get("company"))
        return bool(name) and name == normalize_company_name(b.get("company"))

    def rows_for_company(self, target: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The rows whose "company" is the same company as `target` (a resolve() result); each stored name is resolved once."""
        resolved = {name: self.resolve(name) for name in {str(r.get("company") or "") for r in rows}}
        return [r for r in rows if self.same_company(target, resolved[str(r.get("company") or "")])]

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
