import duckdb
import random
from faker import Faker
from typing import List, Dict, Any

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
    Generates mock data directly into a DuckDB connection.
    Guarantees stability at millions of rows by avoiding Pandas/RAM bottlenecks.
    """
    fake = Faker()
    fake.seed_instance(seed)
    random.seed(seed)
    
    generation_order = order if order else sorted(list(set(t['table_name'] for t in tables)))
    
    for table_name in generation_order:
        table_cols = [c for c in tables if c['table_name'] == table_name]
        
        # 1. Map DDL types to DuckDB types (Simplistic mapping)
        col_defs = []
        for col in table_cols:
            c_type = col['data_type'].upper()
            if "INT" in c_type: dtype = "BIGINT"
            elif "BOOL" in c_type: dtype = "BOOLEAN"
            elif "DATE" in c_type: dtype = "DATE"
            elif "FLOAT" in c_type or "DECIMAL" in c_type: dtype = "DOUBLE"
            else: dtype = "VARCHAR"
            col_defs.append(f'"{col["column_name"]}" {dtype}')
        
        conn.execute(f"DROP TABLE IF EXISTS {table_name}")
        conn.execute(f"CREATE TABLE {table_name} ({', '.join(col_defs)})")
        
        rows_to_gen = row_counts.get(table_name, num_rows) if row_counts else num_rows
        
        # 2. Chunked Generation Logic
        CHUNK_SIZE = 20000
        for chunk_start in range(0, rows_to_gen, CHUNK_SIZE):
            chunk_end = min(chunk_start + CHUNK_SIZE, rows_to_gen)
            current_chunk_size = chunk_end - chunk_start
            
            # Pre-fetch FK samples for this chunk to avoid row-by-row queries
            fk_samples = {}
            for col in table_cols:
                fk_rel = next((r for r in relations if r['from_table'] == table_name and r['from_column'] == col['column_name']), None)
                if fk_rel:
                    parent_table = fk_rel['to_table']
                    parent_col = fk_rel['to_column']
                    # Sample some IDs from parent. Sample count >= chunk size for diversity.
                    try:
                        sample_count = max(100, current_chunk_size)
                        res = conn.execute(f'SELECT "{parent_col}" FROM {parent_table} USING SAMPLE {sample_count}').fetchall()
                        fk_samples[col['column_name']] = [r[0] for r in res]
                    except:
                        fk_samples[col['column_name']] = [1] # Fallback if parent empty

            chunk_data = []
            for i in range(chunk_start, chunk_end):
                row = []
                for col in table_cols:
                    col_name = col['column_name']
                    col_type = col['data_type'].upper()
                    is_pk = col['is_primary_key']
                    
                    # FK Logic
                    if col_name in fk_samples:
                        is_nullable = col.get('is_nullable', True)
                        if is_nullable and random.random() < 0.1:
                            val = None
                        else:
                            val = random.choice(fk_samples[col_name])
                    
                    # PK Logic
                    elif is_pk:
                        val = i + 1 if "INT" in col_type else str(fake.uuid4())
                    
                    # General Data Logic
                    else:
                        if "INT" in col_type: val = random.randint(0, 1000000)
                        elif "BOOL" in col_type: val = random.choice([True, False])
                        elif "DATE" in col_type: val = fake.date_this_decade()
                        elif "VARCHAR" in col_type or "TEXT" in col_type:
                            if "NAME" in col_name.upper(): val = fake.name()
                            elif "EMAIL" in col_name.upper(): val = fake.email()
                            elif "PHONE" in col_name.upper(): val = fake.phone_number()
                            else: val = fake.word()
                        else: val = fake.word()
                    
                    row.append(val)
                chunk_data.append(tuple(row))
            
            # Fast batch insert
            placeholders = ', '.join(['?'] * len(table_cols))
            conn.executemany(f"INSERT INTO {table_name} VALUES ({placeholders})", chunk_data)

    return generation_order
