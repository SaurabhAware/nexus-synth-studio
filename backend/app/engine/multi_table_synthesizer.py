import pandas as pd
from sdv.multi_table import HMASynthesizer
from sdv.metadata import MultiTableMetadata
from typing import Dict, List, Any

def generate_multi_table_data(
    table_data: Dict[str, pd.DataFrame], 
    relationships: List[Dict[str, Any]], 
    num_rows_scale: int = 100, 
    seed: int = 42
):
    """
    Trains an HMASynthesizer on multiple related tables and samples a new dataset.
    
    table_data: { "table_name": df }
    relationships: [ { "from_table": "orders", "from_column": "user_id", "to_table": "users", "to_column": "id" } ]
    """
    metadata = MultiTableMetadata()
    
    # 1. Detect metadata for each table
    for table_name, df in table_data.items():
        metadata.detect_from_dataframe(table_name=table_name, data=df)
    
    # 2. Add relationships
    for rel in relationships:
        # Relationships in SDV: (parent_table_name, child_table_name, parent_primary_key, child_foreign_key)
        # In our schema: from_table (child) -> to_table (parent)
        parent_table = rel['to_table']
        child_table = rel['from_table']
        parent_pk = rel['to_column']
        child_fk = rel['from_column']
        
        metadata.add_relationship(
            parent_table_name=parent_table,
            child_table_name=child_table,
            parent_primary_key=parent_pk,
            child_foreign_key=child_fk
        )
    
    # 3. Initialize and fit
    synthesizer = HMASynthesizer(metadata)
    
    if seed is not None:
        import torch
        import numpy as np
        import random
        torch.manual_seed(seed)
        np.random.seed(seed)
        random.seed(seed)
        
    synthesizer.fit(table_data)
    
    # 4. Sample
    # num_rows_scale in HMA is usually a multiplier for the parent table size, 
    # but we can pass a specific scale or use standard sampling.
    synthetic_data = synthesizer.sample(scale=num_rows_scale / 100.0 if num_rows_scale > 0 else 1.0)
    
    return synthetic_data
