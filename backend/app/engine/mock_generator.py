import duckdb
import random
from faker import Faker
from typing import List, Dict, Any

def generate_pool(faker_func_name: str, size: int, seed: int) -> List[Any]:
    fake = Faker()
    fake.seed_instance(seed)
    func = getattr(fake, faker_func_name)
    return [func() for _ in range(size)]

def generate_mock_from_schema(
    tables: List[Dict[str, Any]], 
    relations: List[Dict[str, Any]], 
    num_rows: int, 
    conn: duckdb.DuckDBPyConnection,
    seed: int = 42,
    order: List[str] = None,
    row_counts: Dict[str, int] = None
):
    """
    TURBO DATA ENGINE v2
    - Micro-chunking (100k batches)
    - Vectorized SQL generation (Zero Python loops for rows)
    - Optimized Semantic Pooling
    """
    random.seed(seed)
    generation_order = order if order else sorted(list(set(t['table_name'] for t in tables)))
    
    # Safety: Allow scalar subqueries to pick random row if they accidentally match multiple
    conn.execute("SET scalar_subquery_error_on_multiple_rows=false")
    
    for table_name in generation_order:
        table_cols = [c for c in tables if c['table_name'] == table_name]
        rows_to_gen = row_counts.get(table_name, num_rows) if row_counts else num_rows
        
        # 1. Create table
        col_defs = []
        for col in table_cols:
            c_type = col['data_type'].upper()
            if "INT" in c_type: dtype = "BIGINT"
            elif "BOOL" in c_type: dtype = "BOOLEAN"
            elif "DATE" in c_type: dtype = "DATE"
            elif "FLOAT" in c_type or "DECIMAL" in c_type: dtype = "DOUBLE"
            else: dtype = "VARCHAR"
            col_defs.append(f'"{col["column_name"]}" {dtype}')
        
        conn.execute(f"CREATE TABLE {table_name} ({', '.join(col_defs)})")

        # 2. Setup semantic pools
        sql_cols = []
        for col in table_cols:
            col_name = col['column_name']
            c_type = col['data_type'].upper()
            is_pk = col['is_primary_key']
            fk_rel = next((r for r in relations if r['from_table'] == table_name and r['from_column'] == col_name), None)

            if fk_rel:
                parent_table = fk_rel['to_table']
                parent_col = fk_rel['to_column']
                # Subquery approach for FK (DuckDB is quite fast at this if tables are small, 
                # but for 20M rows we might need to be careful)
                sql_cols.append(f'(SELECT "{parent_col}" FROM {parent_table} USING SAMPLE 1000 ORDER BY random() LIMIT 1)')
            elif is_pk:
                sql_cols.append(f"i + 1 + {{offset}}" if "INT" in c_type else "uuid()")
            else:
                faker_type = None
                upper_name = col_name.upper()
                if "NAME" in upper_name: faker_type = "name"
                elif "EMAIL" in upper_name: faker_type = "email"
                elif "PHONE" in upper_name: faker_type = "phone_number"
                elif "ADDRESS" in upper_name: faker_type = "address"
                
                if faker_type:
                    pool_table = f"pool_{table_name}_{col_name}"
                    pool_size = 20000 # Sufficient for variety
                    vals = generate_pool(faker_type, pool_size, seed + hash(col_name))
                    
                    conn.execute(f"CREATE TEMP TABLE {pool_table} (id INTEGER, val VARCHAR)")
                    # Ingest pool without giant string concatenation
                    conn.executemany(f"INSERT INTO {pool_table} VALUES (?, ?)", list(enumerate(vals)))
                    
                    sql_cols.append(f'(SELECT val FROM {pool_table} WHERE id = CAST(random() * {pool_size-1} AS INT) LIMIT 1)')
                else:
                    if "INT" in c_type: sql_cols.append("CAST(random() * 1000000 AS BIGINT)")
                    elif "FLOAT" in c_type or "DOUBLE" in c_type or "DECIMAL" in c_type: sql_cols.append("random() * 10000")
                    elif "BOOL" in c_type: sql_cols.append("random() > 0.5")
                    elif "DATE" in c_type: sql_cols.append("CURRENT_DATE - CAST(random() * 3650 AS INT)")
                    else: sql_cols.append("'val_' || CAST(random() * 1000 AS INT)")

        # 3. Chunked Execution
        CHUNK_SIZE = 100000
        for chunk_offset in range(0, rows_to_gen, CHUNK_SIZE):
            count = min(CHUNK_SIZE, rows_to_gen - chunk_offset)
            # We format the string to inject the correct offset for numerical PKs
            current_cols = [c.format(offset=chunk_offset) for c in sql_cols]
            conn.execute(f"INSERT INTO {table_name} SELECT {', '.join(current_cols)} FROM range({count}) t(i)")

    return generation_order
