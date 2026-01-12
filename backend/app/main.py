import os
import duckdb
import shutil
import uuid
from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
import zipfile
import io
import time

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

# Task tracking
tasks = {} # task_id -> { status: 'running'|'done'|'failed', progress: 0-100, logs: [], file_path: str }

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

def run_generation_task(task_id: str, project_id: str, num_rows: int, seed: int, output_format: str):
    start_time = time.time()
    tasks[task_id] = {"status": "running", "progress": 0, "logs": [f"Starting generation for project {project_id}..."], "file_path": None}
    try:
        tasks[task_id]["logs"].append(f"Initialization: Fetching metadata and planning...")
        conn = get_db_connection()
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).df().to_dict('records')[0]
        tables = conn.execute("SELECT * FROM tables WHERE project_id = ?", (project_id,)).df().to_dict('records')
        relations = conn.execute("SELECT * FROM relations WHERE project_id = ?", (project_id,)).df().to_dict('records')
        conn.close()

        tasks[task_id]["logs"].append(f"Source type: {project['source_type']}")
        tasks[task_id]["progress"] = 10

        if project['source_type'] == 'CSV':
            if len(tables) == 1:
                tasks[task_id]["logs"].append(f"Single-table CSV synthesis target: {num_rows} rows.")
                table = tables[0]
                ext = ".csv" if output_format == "csv" else ".parquet"
                output_filename = f"synth_{task_id}{ext}"
                output_path = os.path.join(EXPORT_DIR, output_filename)
                
                tasks[task_id]["logs"].append("Fitting model and sampling data (GaussianCopula)...")
                temp_csv = os.path.join(EXPORT_DIR, f"temp_{task_id}.csv")
                generate_synthetic_data(table['file_path'], temp_csv, num_rows, seed=seed)
                
                if output_format == "parquet":
                    tasks[task_id]["logs"].append("Converting result to Parquet via DuckDB Streaming...")
                    duckdb.execute(f"COPY (SELECT * FROM read_csv_auto('{temp_csv}')) TO '{output_path}' (FORMAT PARQUET)")
                    os.remove(temp_csv)
                else:
                    os.rename(temp_csv, output_path)
                
                tasks[task_id]["file_path"] = output_path
                tasks[task_id]["status"] = "done"
                tasks[task_id]["progress"] = 100
                
                duration = round(time.time() - start_time, 2)
                tasks[task_id]["logs"].append(f"Generation successful in {duration}s. Output: {output_filename}")
            else:
                tasks[task_id]["logs"].append(f"Multi-table HMA synthesis target scale: {num_rows} base rows.")
                tasks[task_id]["logs"].append("Loading source tables into memory...")
                table_dict = {t['name']: pd.read_csv(t['file_path']) for t in tables}
                
                tasks[task_id]["logs"].append("Fitting HMA models (this may take time for large datasets)...")
                synth_dict = generate_multi_table_data(table_dict, relations, num_rows, seed)
                tasks[task_id]["progress"] = 80

                tasks[task_id]["logs"].append("Packaging results into archive...")
                output_filename = f"multi_synth_{task_id}.zip"
                output_path = os.path.join(EXPORT_DIR, output_filename)
                with zipfile.ZipFile(output_path, "w") as z:
                    for t_name, df in synth_dict.items():
                        if output_format == "parquet":
                            buf = io.BytesIO()
                            df.to_parquet(buf)
                            z.writestr(f"{t_name}.parquet", buf.getvalue())
                        else:
                            z.writestr(f"{t_name}.csv", df.to_csv(index=False))
                
                tasks[task_id]["file_path"] = output_path
                tasks[task_id]["status"] = "done"
                tasks[task_id]["progress"] = 100
                duration = round(time.time() - start_time, 2)
                tasks[task_id]["logs"].append(f"Multi-table generation successful in {duration}s.")

        else:
            tasks[task_id]["logs"].append(f"Schema-based mock generation starting for {num_rows} rows...")
            conn = get_db_connection()
            tables_data = conn.execute("""
                SELECT t.name as table_name, c.name as column_name, c.data_type, c.is_pk as is_primary_key 
                FROM tables t JOIN columns c ON t.id = c.table_id WHERE t.project_id = ?
            """, (project_id,)).df().to_dict('records')
            
            tables_metadata = conn.execute("SELECT * FROM tables WHERE project_id = ?", (project_id,)).df().to_dict('records')
            planner = RelationalPlanner(tables_metadata, relations)
            plan = planner.get_plan(num_rows)
            conn.close()

            tasks[task_id]["logs"].append("Generating relational data directly into DuckDB Sandbox...")
            
            # Create a localized sandbox for this task
            sandbox_path = os.path.join(EXPORT_DIR, f"sandbox_{task_id}.db")
            sandbox_conn = duckdb.connect(sandbox_path)
            
            table_names = generate_mock_from_schema(
                tables_data, 
                relations, 
                num_rows, 
                sandbox_conn,
                seed,
                order=plan['order'],
                row_counts=plan['row_counts']
            )
            tasks[task_id]["progress"] = 90

            tasks[task_id]["logs"].append(f"Exporting {len(table_names)} tables from Sandbox to Archive...")
            output_filename = f"mock_{task_id}.zip"
            output_path = os.path.join(EXPORT_DIR, output_filename)
            
            with zipfile.ZipFile(output_path, "w") as z:
                for t_name in table_names:
                    # Use DuckDB to stream CSV/Parquet content via a temporary file (zero Pandas)
                    ext = "csv" if output_format == "csv" else "parquet"
                    tmp_file = os.path.join(EXPORT_DIR, f"temp_{t_name}_{task_id}.{ext}")
                    
                    if output_format == "csv":
                        sandbox_conn.execute(f"COPY {t_name} TO '{tmp_file}' (FORMAT CSV, HEADER)")
                    else:
                        sandbox_conn.execute(f"COPY {t_name} TO '{tmp_file}' (FORMAT PARQUET)")
                    
                    z.write(tmp_file, f"{t_name}.{ext}")
                    os.remove(tmp_file)
            
            sandbox_conn.close()
            if os.path.exists(sandbox_path): os.remove(sandbox_path)
            
            tasks[task_id]["file_path"] = output_path
            tasks[task_id]["status"] = "done"
            tasks[task_id]["progress"] = 100
            duration = round(time.time() - start_time, 2)
            tasks[task_id]["logs"].append(f"Direct-to-Disk generation successful in {duration}s.")

    except Exception as e:
        tasks[task_id]["status"] = "failed"
        tasks[task_id]["logs"].append(f"CRITICAL ERROR: {str(e)}")
        # Log the full error to stdout for debugging
        import traceback
        traceback.print_exc()

@app.get("/generate/{project_id}")
async def generate_dispatch(project_id: str, background_tasks: BackgroundTasks, num_rows: float = 100, seed: int = 42, format: str = "csv"):
    task_id = str(uuid.uuid4())
    # Cast num_rows to int in case it came as a float string from JS
    rows_int = int(num_rows)
    background_tasks.add_task(run_generation_task, task_id, project_id, rows_int, seed, format)
    return {"task_id": task_id}

@app.get("/task/{task_id}")
async def get_task_status(task_id: str):
    if task_id not in tasks:
        raise HTTPException(status_code=404, detail="Task not found")
    return tasks[task_id]

@app.get("/task/{task_id}/download")
async def download_task_file(task_id: str):
    if task_id not in tasks or tasks[task_id]["status"] != "done":
        raise HTTPException(status_code=404, detail="File not ready or task failed")
    return FileResponse(tasks[task_id]["file_path"], filename=os.path.basename(tasks[task_id]["file_path"]))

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
