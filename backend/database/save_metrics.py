import json
import re
from decimal import Decimal, InvalidOperation
from sqlalchemy import text
from backend.config.settings import get_settings
from backend.database.postgres_sql import get_engine

SCALE_SUFFIXES = {"K": 10**3, "M": 10**6, "B": 10**9, "T": 10**12}


def parse_currency(val_str) -> float | None:
    """Parses a number or a display string ("$96.77B", "(1,234)"). Missing or unparseable is None, stored as NULL."""
    if val_str is None:
        return None
    cleaned = re.sub(r'[$,\s]', '', str(val_str)).upper()
    if cleaned.startswith('(') and cleaned.endswith(')'):
        cleaned = "-" + cleaned[1:-1]
    scale = SCALE_SUFFIXES.get(cleaned[-1:], 1)
    if scale != 1:
        cleaned = cleaned[:-1]
    try:
        value = Decimal(cleaned) * scale
    except InvalidOperation:
        return None
    return float(value) if value.is_finite() else None

def save_metrics(company: str, year: int, metrics: dict) -> None:
    table = get_settings().DYNAMODB_METRICS_TABLE
    if table:
        from backend.database.dynamodb_metrics import get_metrics_store
        get_metrics_store(table).save_metrics(company=company, year=year, metrics=metrics)
        return

    engine = get_engine()

    query = """
    INSERT INTO financial_metrics (
        company, year, revenue, net_income, operating_income, 
        cash_flow, total_assets, total_liabilities, risk_factors, growth_drivers
    )
    VALUES (
        :company, :year, :revenue, :net_income, :operating_income, 
        :cash_flow, :total_assets, :total_liabilities, :risk_factors, :growth_drivers
    )
    """

    params = {
        "company": company,
        "year": str(year),
        "revenue": parse_currency(metrics.get("Revenue") or metrics.get("revenue")),
        "net_income": parse_currency(metrics.get("Net Income") or metrics.get("net_income")),
        "operating_income": parse_currency(metrics.get("Operating Income") or metrics.get("operating_income")),
        "cash_flow": parse_currency(metrics.get("Cash Flow from Operating Activities") or metrics.get("cash_flow")),
        "total_assets": parse_currency(metrics.get("Total Assets") or metrics.get("total_assets")),
        "total_liabilities": parse_currency(metrics.get("Total Liabilities") or metrics.get("total_liabilities")),
        "risk_factors": json.dumps(metrics.get("Top Risk Factors", []) or metrics.get("risk_factors", [])),
        "growth_drivers": json.dumps(metrics.get("Top Growth Drivers", []) or metrics.get("growth_drivers", []))
    }

    with engine.begin() as connection:
        connection.execute(text(query), params)

    print(f"Successfully saved metrics for {company} {year}")

if __name__ == "__main__":
    sample_metrics = {
        "Revenue": "$391,035",
        "Net Income": "$93,736",
        "Operating Income": "$123,216",
        "Cash Flow from Operating Activities": "$118,254",
        "Total Assets": "$364,980",
        "Total Liabilities": "$308,030",
        "Top Risk Factors": [
            'Macroeconomic conditions including inflation, interest rates, and currency fluctuations could materially impact results.',
            'High competition with aggressive pricing, short product life cycles, and rapid technological changes.'
        ],
        "Top Growth Drivers": [
            'Increased Services revenue from advertising, App Store, and cloud services.',
            'Higher Mac sales driven by increased laptop demand.'
        ]
    }
    save_metrics(company="Apple", year=2024, metrics=sample_metrics)