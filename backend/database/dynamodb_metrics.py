"""AWS-mode structured financial metrics store backed by Amazon DynamoDB.

Key schema: PK = company (S), SK = year (S). Re-ingesting a company/year replaces that item,
so get_metrics() returns one latest row per (company, year) in the same JSON-safe shape as Postgres.
"""
from datetime import datetime, timezone
from decimal import Decimal
from functools import cache
import json
from typing import Any, Dict, List

from backend.database.dynamodb_client import create_dynamodb_client

NUMERIC_FIELDS = (
    ("revenue", ("Revenue", "revenue")),
    ("net_income", ("Net Income", "net_income")),
    ("operating_income", ("Operating Income", "operating_income")),
    ("cash_flow", ("Cash Flow from Operating Activities", "cash_flow")),
    ("total_assets", ("Total Assets", "total_assets")),
    ("total_liabilities", ("Total Liabilities", "total_liabilities")),
)


def _decimal_str(value: float) -> str:
    """Plain decimal string (no scientific notation) for DynamoDB N and dashboard.html's number parser."""
    normalized = Decimal(str(value)).normalize()
    text = format(normalized, "f")
    return "0" if text == "-0" else text


class DynamoDBMetricsStore:
    """One item per (company, year) in DYNAMODB_METRICS_TABLE."""

    def __init__(self, table: str, client=None):
        self.table = table
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = create_dynamodb_client()
        return self._client

    def check_connection(self) -> bool:
        """Checks that the DynamoDB metrics table is reachable."""
        self.client.describe_table(TableName=self.table)
        return True

    def save_metrics(self, company: str, year: int, metrics: dict) -> None:
        from backend.database.save_metrics import parse_currency

        year_str = str(year)
        risk_factors = metrics.get("Top Risk Factors", []) or metrics.get("risk_factors", [])
        growth_drivers = metrics.get("Top Growth Drivers", []) or metrics.get("growth_drivers", [])

        item: Dict[str, Any] = {
            "company": {"S": company},
            "year": {"S": year_str},
            "risk_factors": {"S": json.dumps(risk_factors)},
            "growth_drivers": {"S": json.dumps(growth_drivers)},
            "created_at": {"S": datetime.now(timezone.utc).isoformat()},
        }

        for col, keys in NUMERIC_FIELDS:
            raw = None
            for k in keys:
                val = metrics.get(k)
                if val is not None and val != "":
                    raw = val
                    break
            parsed = parse_currency(raw)
            if parsed is not None:
                item[col] = {"N": _decimal_str(parsed)}

        self.client.put_item(TableName=self.table, Item=item)
        print(f"Successfully saved metrics for {company} {year}")

    def get_metrics(self) -> List[Dict[str, Any]]:
        """Scans all stored (company, year) items with consistent reads, sorted by company and year."""
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {"TableName": self.table, "ConsistentRead": True}
        while True:
            response = self.client.scan(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key

        rows: List[Dict[str, Any]] = []
        for item in items:
            company = item["company"]["S"]
            year = item["year"]["S"]
            row: Dict[str, Any] = {
                "id": f"{company}#{year}",
                "company": company,
                "year": year,
                "risk_factors": json.loads(item["risk_factors"]["S"]) if "risk_factors" in item else [],
                "growth_drivers": json.loads(item["growth_drivers"]["S"]) if "growth_drivers" in item else [],
                "created_at": item["created_at"]["S"] if "created_at" in item else None,
            }
            for col, _ in NUMERIC_FIELDS:
                row[col] = item[col]["N"] if col in item else None
            rows.append(row)

        rows.sort(key=lambda r: (r["company"], r["year"]))
        return rows


@cache
def get_metrics_store(table: str) -> DynamoDBMetricsStore:
    """Cached DynamoDB metrics store per table name so boto3 connections are reused."""
    return DynamoDBMetricsStore(table)
