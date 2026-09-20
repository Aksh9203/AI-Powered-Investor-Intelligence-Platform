import json
import logging
import re
from typing import Any, Dict, Optional

from backend.llm.bedrock_client import bedrock_client

logger = logging.getLogger("backend.rag.kpi_extractor")


class KPIExtractor:
    """
    Extracts structured financial metrics, key growth drivers,
    and major risk factors from financial reports using Amazon Bedrock Claude 3 Haiku.
    """

    SYSTEM_PROMPT = """You are a Principal Financial Analyst and SEC filing specialist.
Your task is to analyze the provided excerpt from an annual (10-K) or quarterly (10-Q) corporate report and extract structured financial figures and qualitative insights.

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

If any specific metric is missing in the excerpt, provide null for numbers and "$0" for display strings, but try your best to estimate or extract all key figures. Do not include markdown fences, preamble, or comments—only the raw JSON object.
"""

    def extract_kpis(
        self,
        document_text: str,
        company_hint: Optional[str] = None,
        year_hint: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Extracts financial KPIs from document text using Claude 3 Haiku.
        """
        # Trim or summarize input text to fit within token budget (e.g. first 12,000 chars)
        context_slice = document_text[:15000]

        prompt = f"""Extract financial KPIs and qualitative drivers/risks from this financial document:

Company Hint: {company_hint or 'Unknown'}
Year Hint: {year_hint or 'Unknown'}

Document Excerpt:
----------------
{context_slice}
----------------

JSON Output:"""

        try:
            raw_response = bedrock_client.generate_text(
                prompt=prompt,
                system_prompt=self.SYSTEM_PROMPT,
                max_tokens=2048,
                temperature=0.0
            )

            # Strip markdown fences if present
            cleaned_text = re.sub(r"^```json\s*", "", raw_response.strip())
            cleaned_text = re.sub(r"^```\s*", "", cleaned_text)
            cleaned_text = re.sub(r"\s*```$", "", cleaned_text)

            parsed_data = json.loads(cleaned_text)
            return parsed_data

        except Exception as exc:
            logger.error(f"Failed to extract KPIs via Bedrock: {exc}")
            # Return safe default structure on error
            return {
                "company": company_hint or "Unknown Corp",
                "year": year_hint or "2024",
                "revenue": 0,
                "revenue_display": "$0",
                "net_income": 0,
                "net_income_display": "$0",
                "operating_income": 0,
                "operating_income_display": "$0",
                "cash_flow": 0,
                "cash_flow_display": "$0",
                "total_assets": 0,
                "total_assets_display": "$0",
                "total_liabilities": 0,
                "total_liabilities_display": "$0",
                "growth_drivers": ["Extraction pending or unavailable"],
                "risk_factors": ["Extraction pending or unavailable"]
            }


kpi_extractor = KPIExtractor()
