import json
import re
from typing import Any, Dict, Optional

from backend.llm import get_llm_client

# A full 10-K is about 200k characters (about 50k tokens) and its financial statements come late,
# so the whole filing is sent. The cap only guards against unusually large documents.
KPI_TEXT_LIMIT = 600_000
# Gemini 2.5 counts thinking tokens against the output limit. The JSON is about 1k tokens, so a
# capped budget leaves it ample room; unbounded thinking on a whole 10-K could use the entire limit.
KPI_THINKING_BUDGET = 2048
KPI_MAX_TOKENS = 8192


class KPIExtractor:
    """
    Extracts structured financial metrics, key growth drivers,
    and major risk factors from financial reports using Gemini.
    """

    SYSTEM_PROMPT = """You are a Principal Financial Analyst and SEC filing specialist.
Your task is to analyze the provided annual (10-K) or quarterly (10-Q) corporate report and extract structured financial figures and qualitative insights.

Output ONLY valid JSON matching this exact structure:
{
  "company": "Company Name",
  "year": "2023",
  "revenue": 96773000000,
  "revenue_display": "$96.77B",
  "net_income": 14974000000,
  "net_income_display": "$14.97B",
  "operating_income": 8891000000,
  "operating_income_display": "$8.89B",
  "cash_flow": 13256000000,
  "cash_flow_display": "$13.26B",
  "total_assets": 106618000000,
  "total_assets_display": "$106.62B",
  "total_liabilities": 43009000000,
  "total_liabilities_display": "$43.01B",
  "growth_drivers": [
    "Expansion into new regional manufacturing hubs",
    "Increased vehicle deliveries and energy storage deployments"
  ],
  "risk_factors": [
    "Supply chain volatility in key battery components",
    "Intense competition and price compression in EV markets"
  ]
}

If a metric is not stated in the document, use null for the number and "$0" for its display string. Never estimate or invent a figure. Do not include markdown fences, preamble, or comments—only the raw JSON object.
"""

    def extract_kpis(
        self,
        document_text: str,
        company_hint: Optional[str] = None,
        year_hint: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Extracts financial KPIs from document text using Gemini.
        """
        context_slice = document_text[:KPI_TEXT_LIMIT]

        prompt = f"""Extract financial KPIs and qualitative drivers/risks from this financial document:

Company Hint: {company_hint or 'Unknown'}
Year Hint: {year_hint or 'Unknown'}

Document:
----------------
{context_slice}
----------------

JSON Output:"""

        result = get_llm_client().complete(
            prompt=prompt,
            system_prompt=self.SYSTEM_PROMPT,
            max_tokens=KPI_MAX_TOKENS,
            temperature=0.0,
            thinking_budget=KPI_THINKING_BUDGET
        )
        if result["degraded_reason"] == "llm_truncated":
            raise ValueError("KPI extraction was cut off: Gemini reached its output token limit before finishing the JSON")
        raw_response = result["text"]

        # Strip markdown fences if present
        cleaned_text = re.sub(r"^```json\s*", "", raw_response.strip())
        cleaned_text = re.sub(r"^```\s*", "", cleaned_text)
        cleaned_text = re.sub(r"\s*```$", "", cleaned_text)

        try:
            parsed_data = json.loads(cleaned_text)
        except json.JSONDecodeError as exc:
            raise ValueError("KPI extraction returned invalid JSON") from exc
        if not isinstance(parsed_data, dict):
            raise ValueError("KPI extraction returned JSON that is not an object")
        return parsed_data


kpi_extractor = KPIExtractor()
