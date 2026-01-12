import os
import shutil
import uuid
from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
import zipfile
import io

from app.engine.profiler import get_csv_stats
from app.engine.synthesizer import generate_synthetic_data
from app.engine.metadata import init_db, get_db_connection
from app.engine.schema_parser import parse_ddl, normalize_schema
from app.engine.mock_generator import generate_mock_from_schema
from app.engine.multi_table_synthesizer import generate_multi_table_data
from app.engine.graph_builder import build_schema_graph, get_topological_sort
from app.engine.relational_planner import RelationalPlanner
import pandas as pd
import numpy as np

def safe_df_to_dict(df):
    """Replaces NaN/Inf with None so it's JSON compliant."""
    return df.replace({np.nan: None, np.inf: None, -np.inf: None}).to_dict('records')

app = FastAPI(title="Nexus Synth Studio API")

# Initialize metadata DB on startup
@app.on_event("startup")
async def startup_event():
    init_db()

# Enable CORS for frontend development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

UPLOAD_DIR = "data/uploads"
EXPORT_DIR = "data/exports"
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(EXPORT_DIR, exist_ok=True)

@app.get("/")
async def root():
    return {"message": "Nexus Synth Studio API is running"}

@app.post("/upload")
async def upload_csv(file: UploadFile = File(...)):
    if not file.filename.endswith('.csv'):
        raise HTTPException(status_code=400, detail="Only CSV files are allowed")
    
    project_id = str(uuid.uuid4())
    table_id = str(uuid.uuid4())
    file_path = os.path.join(UPLOAD_DIR, f"{table_id}.csv")
    
    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    
    try:
        stats = get_csv_stats(file_path)
        
        conn = get_db_connection()
        # 1. Create Project
        conn.execute("INSERT INTO projects (id, name, source_type) VALUES (?, ?, ?)",
                     (project_id, file.filename, 'CSV'))
        
        # 2. Create Table
        conn.execute("INSERT INTO tables (id, project_id, name, file_path, row_count) VALUES (?, ?, ?, ?, ?)",
                     (table_id, project_id, "primary_table", file_path, stats["total_rows"]))
        
        # 3. Create Columns and Profiles
        for col in stats["columns"]:
            col_id = str(uuid.uuid4())
            conn.execute("""
                INSERT INTO columns (id, table_id, name, data_type) 
                VALUES (?, ?, ?, ?)
            """, (col_id, table_id, col["column"], col["type"]))
            
            conn.execute("""
                INSERT INTO column_profiles (id, column_id, null_count, min_val, max_val, cardinality)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (str(uuid.uuid4()), col_id, col["nulls"], col["min"], col["max"], col["cardinality"]))
            
        conn.close()

        return {
            "project_id": project_id,
            "filename": file.filename,
            "stats": stats
        }
    except Exception as e:
        if os.path.exists(file_path): os.remove(file_path)
        raise HTTPException(status_code=500, detail=f"Error processing CSV: {str(e)}")

@app.post("/upload-ddl")
async def upload_ddl_api(file: UploadFile = File(...), dialect: str = "postgres"):
    if not file.filename.endswith('.sql'):
        raise HTTPException(status_code=400, detail="Only SQL files are allowed")
    
    content = (await file.read()).decode("utf-8")
    project_id = str(uuid.uuid4())
    
    try:
        tables = parse_ddl(content, dialect=dialect)
        conn = get_db_connection()
        
        # 1. Create Project
        conn.execute("INSERT INTO projects (id, name, source_type) VALUES (?, ?, ?)",
                     (project_id, file.filename, 'DDL'))
        
        for table in tables:
            table_id = str(uuid.uuid4())
            conn.execute("INSERT INTO tables (id, project_id, name) VALUES (?, ?, ?)",
                         (table_id, project_id, table["table_name"]))
            
            for col in table["columns"]:
                is_pk = col["name"] in table["primary_keys"]
                conn.execute("""
                    INSERT INTO columns (id, table_id, name, data_type, is_pk, is_nullable)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (str(uuid.uuid4()), table_id, col["name"], col["type"], is_pk, col["is_nullable"]))
            
            for fk in table["foreign_keys"]:
                print(f"DEBUG: Found FK in {table['table_name']}: {fk}")
                for i, from_col in enumerate(fk["columns"]):
                    to_col = fk["ref_columns"][i]
                    # Detect optionality from column nullability
                    col_info = next((c for c in table["columns"] if c["name"] == from_col), {})
                    is_optional = col_info.get("is_nullable", True)
                    
                    conn.execute("""
                        INSERT INTO relations (id, project_id, from_table, from_column, to_table, to_column, cardinality, is_optional)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (str(uuid.uuid4()), project_id, table["table_name"], from_col, fk["ref_table"], to_col, '1:N', is_optional))
        
        conn.close()
        return {"project_id": project_id, "tables": tables}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DDL Parsing failed: {str(e)}")

@app.get("/project/{project_id}")
async def get_project(project_id: str):
    conn = get_db_connection()
    try:
        project = safe_df_to_dict(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).df())[0]
        tables = safe_df_to_dict(conn.execute("SELECT * FROM tables WHERE project_id = ?", (project_id,)).df())
        
        for table in tables:
            table_id = table['id']
            # Get columns joined with profiles if they exist
            cols = safe_df_to_dict(conn.execute("""
                SELECT c.*, p.null_count, p.min_val, p.max_val, p.cardinality 
                FROM columns c
                LEFT JOIN column_profiles p ON c.id = p.column_id
                WHERE c.table_id = ?
            """, (table_id,)).df())
            table['columns'] = cols
            
        relations = safe_df_to_dict(conn.execute("SELECT * FROM relations WHERE project_id = ?", (project_id,)).df())
        
        return {
            "project": project,
            "tables": tables,
            "relations": relations
        }
    finally:
        conn.close()

@app.post("/project/{project_id}/config/update")
async def update_project_config(project_id: str, config: list):
    """Expects a list of column updates, each with id and fields like is_pii, generator_type, etc."""
    conn = get_db_connection()
    try:
        for col in config:
            conn.execute("""
                UPDATE columns 
                SET is_pii = ?, generator_type = ?, randomization_pct = ?
                WHERE id = ?
            """, (col["is_pii"], col["generator_type"], col.get("randomization_pct", 0.0), col["id"]))
        return {"message": "Config updated"}
    finally:
        conn.close()

@app.post("/project/{project_id}/add-table")
async def add_table(project_id: str, file: UploadFile = File(...)):
    if not file.filename.endswith('.csv'):
        raise HTTPException(status_code=400, detail="Only CSV files are allowed")
    
    table_id = str(uuid.uuid4())
    file_path = os.path.join(UPLOAD_DIR, f"{table_id}.csv")
    
    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    
    try:
        stats = get_csv_stats(file_path)
        conn = get_db_connection()
        # Create Table
        conn.execute("INSERT INTO tables (id, project_id, name, file_path, row_count) VALUES (?, ?, ?, ?, ?)",
                     (table_id, project_id, file.filename.replace('.csv', ''), file_path, stats["total_rows"]))
        
        # Create Columns and Profiles
        for col in stats["columns"]:
            col_id = str(uuid.uuid4())
            conn.execute("INSERT INTO columns (id, table_id, name, data_type) VALUES (?, ?, ?, ?)", 
                         (col_id, table_id, col["column"], col["type"]))
            conn.execute("INSERT INTO column_profiles (id, column_id, null_count, min_val, max_val, cardinality) VALUES (?, ?, ?, ?, ?, ?)",
                         (str(uuid.uuid4()), col_id, col["nulls"], col["min"], col["max"], col["cardinality"]))
        conn.close()
        return {"table_id": table_id, "stats": stats}
    except Exception as e:
        if os.path.exists(file_path): os.remove(file_path)
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/project/{project_id}/add-relation")
async def add_relation(project_id: str, from_table: str, from_col: str, to_table: str, to_col: str):
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO relations (id, project_id, from_table, from_column, to_table, to_column) 
            VALUES (?, ?, ?, ?, ?, ?)
        """, (str(uuid.uuid4()), project_id, from_table, from_col, to_table, to_col))
        return {"message": "Relation added"}
    finally:
        conn.close()

@app.get("/generate/{project_id}")
async def generate_dispatch(project_id: str, num_rows: int = 100, seed: int = 42):
    conn = get_db_connection()
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).df().to_dict('records')[0]
    tables = conn.execute("SELECT * FROM tables WHERE project_id = ?", (project_id,)).df().to_dict('records')
    relations = conn.execute("SELECT * FROM relations WHERE project_id = ?", (project_id,)).df().to_dict('records')
    conn.close()
    
    if project['source_type'] == 'CSV':
        if len(tables) == 1:
            # Single Table CSV
            table = tables[0]
            output_filename = f"synthetic_{project_id}.csv"
            output_path = os.path.join(EXPORT_DIR, output_filename)
            generate_synthetic_data(table['file_path'], output_path, num_rows, seed=seed)
            return FileResponse(output_path, filename=f"synthetic_{table['name']}.csv")
        else:
            # Multi-Table CSV (HMA)
            table_dict = {t['name']: pd.read_csv(t['file_path']) for t in tables}
            synth_dict = generate_multi_table_data(table_dict, relations, num_rows, seed)
            
            # ZIP multiple CSVs
            zip_buffer = io.BytesIO()
            with zipfile.ZipFile(zip_buffer, "a", zipfile.ZIP_DEFLATED, False) as zip_file:
                for t_name, df in synth_dict.items():
                    zip_file.writestr(f"{t_name}_synthetic.csv", df.to_csv(index=False))
            
            zip_buffer.seek(0)
            return StreamingResponse(
                zip_buffer,
                media_type="application/x-zip-compressed",
                headers={"Content-Disposition": f"attachment; filename=project_{project_id}_multi_synthetic.zip"}
            )
    else:
        # DDL Project (Mock)
        return await generate_from_schema(project_id, num_rows, seed)

@app.get("/project/{project_id}/plan")
async def get_project_plan(project_id: str, base_rows: int = 100):
    conn = get_db_connection()
    try:
        tables = safe_df_to_dict(conn.execute("SELECT * FROM tables WHERE project_id = ?", (project_id,)).df())
        relations = safe_df_to_dict(conn.execute("SELECT * FROM relations WHERE project_id = ?", (project_id,)).df())
        
        if not tables:
            raise HTTPException(status_code=404, detail="Project not found")
            
        planner = RelationalPlanner(tables, relations)
        return planner.get_plan(base_rows)
    finally:
        conn.close()

async def generate_from_schema(project_id: str, num_rows: int = 100, seed: int = 42):
    conn = get_db_connection()
    try:
        # Unified table/column fetch
        tables_data = conn.execute("""
            SELECT t.name as table_name, c.name as column_name, c.data_type, c.is_pk as is_primary_key 
            FROM tables t 
            JOIN columns c ON t.id = c.table_id 
            WHERE t.project_id = ?
        """, (project_id,)).df().to_dict('records')
        
        relations = conn.execute("SELECT * FROM relations WHERE project_id = ?", (project_id,)).df().to_dict('records')
        
        if not tables_data:
            raise HTTPException(status_code=404, detail="Project not found or has no tables")
            
        # Get execution plan
        conn_tables = conn.execute("SELECT * FROM tables WHERE project_id = ?", (project_id,)).df().to_dict('records')
        planner = RelationalPlanner(conn_tables, relations)
        plan = planner.get_plan(num_rows)
        
        df_dict = generate_mock_from_schema(
            tables_data, 
            relations, 
            num_rows, 
            seed,
            order=plan['order'],
            row_counts=plan['row_counts']
        )
        
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "a", zipfile.ZIP_DEFLATED, False) as zip_file:
            for table_name, df in df_dict.items():
                zip_file.writestr(f"{table_name}.csv", df.to_csv(index=False))
        
        zip_buffer.seek(0)
        return StreamingResponse(
            zip_buffer,
            media_type="application/x-zip-compressed",
            headers={"Content-Disposition": f"attachment; filename=project_{project_id}_data.zip"}
        )
    finally:
        conn.close()

@app.get("/download/{project_id}")
async def download(project_id: str):
    output_filename = f"synthetic_{project_id}.csv"
    output_path = os.path.join(EXPORT_DIR, output_filename)
    if not os.path.exists(output_path):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path=output_path, filename=f"synthetic_data_{project_id}.csv", media_type='text/csv')

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
