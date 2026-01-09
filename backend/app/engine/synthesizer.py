import pandas as pd
from sdv.single_table import GaussianCopulaSynthesizer
from sdv.metadata import SingleTableMetadata

def generate_synthetic_data(file_path: str, output_path: str, num_rows: int, seed: int = None):
    """
    Loads a CSV, trains an SDV GaussianCopula model, and saves synthetic data.
    """
    # Load data
    data = pd.read_csv(file_path)
    
    # Detect metadata
    metadata = SingleTableMetadata()
    metadata.detect_from_dataframe(data)
    
    # Initialize and fit synthesizer
    synthesizer = GaussianCopulaSynthesizer(metadata)
    
    # Note: Fitting process itself can have randomness, but for GaussianCopula 
    # the main reproducibility is in the sampling.
    synthesizer.fit(data)
    
    # Sample synthetic data with seed for reproducibility
    if seed is not None:
        import torch
        import numpy as np
        import random
        # SDV often uses torch/numpy under the hood
        torch.manual_seed(seed)
        np.random.seed(seed)
        random.seed(seed)
    
    synthetic_data = synthesizer.sample(num_rows=num_rows)
    
    # Save to CSV
    synthetic_data.to_csv(output_path, index=False)
    
    return output_path
