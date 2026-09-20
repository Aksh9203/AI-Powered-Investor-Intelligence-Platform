import logging
import os
import re
from typing import Dict, Any, List, Optional
import httpx

from backend.tools.ticker_tool import ticker_tool

logger = logging.getLogger("backend.tools.sec_edgar")


class SecEdgarTool:
    """
    Direct SEC EDGAR API tool to fetch official 10-K filings for public companies.
    Adheres to SEC fair access policies and User-Agent requirements.
    """

    def __init__(self):
        self.user_agent = os.getenv(
            "SEC_EDGAR_USER_AGENT",
            "InvestorIntelligencePlatform research@investor-intelligence.com"
        )
        self.base_headers = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "gzip, deflate",
            "Host": "data.sec.gov"
        }

    def fetch_recent_10k_filings(
        self,
        company_or_ticker: str,
        limit_years: int = 5
    ) -> Dict[str, Any]:
        """
        Retrieves metadata and download URLs for up to `limit_years` of 10-K filings.
        """
        resolution = ticker_tool.resolve(company_or_ticker)
        if not resolution.get("success") or not resolution.get("cik"):
            return {
                "success": False,
                "error": f"Could not identify SEC CIK for {company_or_ticker}",
                "filings": []
            }

        cik = resolution["cik"]
        ticker = resolution["ticker"]
        company_name = resolution["company"]

        url = f"https://data.sec.gov/submissions/CIK{cik}.json"
        logger.info(f"Querying SEC EDGAR submissions for {company_name} (CIK: {cik})...")

        try:
            with httpx.Client(timeout=10.0) as client:
                res = client.get(url, headers=self.base_headers)
                if res.status_code != 200:
                    logger.warning(f"SEC submissions request failed with status {res.status_code}")
                    return {
                        "success": False,
                        "error": f"SEC EDGAR returned status {res.status_code}",
                        "company": company_name,
                        "ticker": ticker,
                        "filings": []
                    }

                data = res.json()
                recent = data.get("filings", {}).get("recent", {})
                forms = recent.get("form", [])
                filing_dates = recent.get("filingDate", [])
                report_dates = recent.get("reportDate", [])
                accession_numbers = recent.get("accessionNumber", [])
                primary_docs = recent.get("primaryDocument", [])

                matching_10ks = []
                for i, form in enumerate(forms):
                    if form.upper() == "10-K":
                        acc_raw = accession_numbers[i]
                        acc_clean = acc_raw.replace("-", "")
                        prim_doc = primary_docs[i]
                        f_date = filing_dates[i] if i < len(filing_dates) else "Unknown"
                        r_date = report_dates[i] if i < len(report_dates) else f_date
                        year = r_date[:4] if r_date else f_date[:4]

                        # Document download URL on SEC Archives
                        archive_url = (
                            f"https://www.sec.gov/Archives/edgar/data/"
                            f"{int(cik)}/{acc_clean}/{prim_doc}"
                        )

                        matching_10ks.append({
                            "form": "10-K",
                            "year": year,
                            "filing_date": f_date,
                            "report_date": r_date,
                            "accession_number": acc_raw,
                            "primary_document": prim_doc,
                            "url": archive_url
                        })

                        if len(matching_10ks) >= limit_years:
                            break

                return {
                    "success": True,
                    "company": company_name,
                    "ticker": ticker,
                    "cik": cik,
                    "count": len(matching_10ks),
                    "filings": matching_10ks
                }

        except Exception as exc:
            logger.error(f"Error fetching 10-K filings from SEC EDGAR: {exc}")
            return {
                "success": False,
                "error": str(exc),
                "company": company_name,
                "ticker": ticker,
                "filings": []
            }

    def download_filing_content(self, url: str) -> Optional[bytes]:
        """
        Downloads raw filing content (HTML/PDF/Text) from SEC EDGAR Archives.
        """
        headers = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "gzip, deflate"
        }
        try:
            with httpx.Client(timeout=20.0, follow_redirects=True) as client:
                res = client.get(url, headers=headers)
                if res.status_code == 200:
                    return res.content
        except Exception as exc:
            logger.error(f"Failed to download filing from {url}: {exc}")
        return None


sec_edgar_tool = SecEdgarTool()
