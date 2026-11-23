from sqlalchemy import text
try:
    from backend.database.postgres_sql import get_engine
except ImportError:
    from database.postgres_sql import get_engine

def get_metrics():
    engine = get_engine()

    query = """
    SELECT *
    FROM (
        SELECT *,
               ROW_NUMBER() OVER (
                   PARTITION BY company, year
                   ORDER BY created_at DESC
               ) AS rn
        FROM financial_metrics
    ) t
    WHERE rn = 1
    ORDER BY company
    """

    with engine.connect() as connection:
        result = connection.execute(text(query))
        rows = []
        for row in result:
            row_dict = dict(row._mapping)
            
            for col in ['revenue', 'net_income', 'operating_income', 'cash_flow', 'total_assets', 'total_liabilities']:
                if row_dict.get(col) is not None:
                    row_dict[col] = str(row_dict[col])
            
            for col in ['risk_factors', 'growth_drivers']:
                if isinstance(row_dict.get(col), list):
                    row_dict[col] = "\n".join(row_dict[col])

            if row_dict.get('created_at') is not None:
                row_dict['created_at'] = row_dict['created_at'].isoformat()

            rows.append(row_dict)

    return rows