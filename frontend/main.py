import httpx
from nicegui import ui, events, app
import asyncio
import numpy as np
import uuid

# Configuration
BACKEND_URL = "http://localhost:8000"

@ui.page('/')
async def main_page():
    # Session-local state
    local_state = {
        "page": "upload", # upload, project, modeling, generate
        "project_id": None,
        "project_data": None,
        "num_rows": 100,
        "seed": 42,
        "dialect": "postgres",
        "selected_table_index": 0,
        "generation_plan": None,
        
        # Generation Task State
        "output_format": "csv",
        "task_id": None,
        "task_status": "idle", # idle, running, done, failed
        "task_progress": 0,
        "task_logs": [],
        "task_file_url": None
    }

    @ui.refreshable
    def nav_bar():
        with ui.row().classes('w-full bg-blue-50 p-4 items-center justify-between mb-4 shadow-sm'):
            ui.label('NEXUS SYNTH STUDIO').classes('text-h5 font-bold text-blue-800')
            with ui.row().classes('gap-4'):
                ui.button('1. Upload', on_click=lambda: switch_page('upload')).props('flat' if local_state['page'] != 'upload' else '')
                ui.button('2. Project Workspace', on_click=lambda: switch_page('project')).props('flat' if local_state['page'] != 'project' else '').set_enabled(bool(local_state['project_id']))
                ui.button('3. Modeling Studio', on_click=lambda: switch_page('modeling')).props('flat' if local_state['page'] != 'modeling' else '').set_enabled(bool(local_state['project_id']))
                ui.button('4. Generate', on_click=lambda: switch_page('generate')).props('flat' if local_state['page'] != 'generate' else '').set_enabled(bool(local_state['project_id']))

    def switch_page(name):
        local_state["page"] = name
        if name in ['project', 'modeling', 'generate']:
            asyncio.create_task(load_project())
        refresh_all()

    async def load_project():
        try:
            if not local_state['project_id']: return
            async with httpx.AsyncClient() as client:
                response = await client.get(f"{BACKEND_URL}/project/{local_state['project_id']}", timeout=30.0)
                local_state["project_data"] = response.json()
                
                plan_resp = await client.get(f"{BACKEND_URL}/project/{local_state['project_id']}/plan", params={"base_rows": local_state["num_rows"]}, timeout=10.0)
                local_state["generation_plan"] = plan_resp.json()
            
            refresh_all()
        except Exception as e:
            ui.notify(f"Error loading project: {e}")

    def refresh_all():
        nav_bar.refresh()
        upload_view.refresh()
        project_view.refresh()
        modeling_view.refresh()
        generate_view.refresh()

    async def handle_csv_upload(e: events.UploadEventArguments):
        try:
            content = await e.file.read()
            files = {'file': (e.file.name, content, 'text/csv')}
            async with httpx.AsyncClient() as client:
                response = await client.post(f"{BACKEND_URL}/upload", files=files, timeout=60.0)
                data = response.json()
                local_state["project_id"] = data["project_id"]
                switch_page('project')
        except Exception as ex:
            ui.notify(f"Upload failed: {str(ex)}", type='negative')

    async def handle_ddl_upload(e: events.UploadEventArguments):
        try:
            content = await e.file.read()
            files = {'file': (e.file.name, content, 'application/sql')}
            params = {"dialect": local_state["dialect"]}
            async with httpx.AsyncClient() as client:
                response = await client.post(f"{BACKEND_URL}/upload-ddl", files=files, params=params, timeout=60.0)
                data = response.json()
                local_state["project_id"] = data["project_id"]
                switch_page('project')
        except Exception as ex:
            ui.notify(f"DDL failed: {str(ex)}", type='negative')

    @ui.refreshable
    def upload_view():
        if local_state["page"] == "upload":
            with ui.row().classes('w-full gap-8 mx-auto justify-center mt-20'):
                with ui.card().classes('w-96 p-8 shadow-xl'):
                    ui.label('Option A: CSV Ingestion').classes('text-h4 mb-4 text-blue-900')
                    ui.label('Upload an existing dataset to synthesize high-fidelity data.').classes('text-gray-500 mb-6')
                    ui.upload(on_upload=handle_csv_upload, label='Drop Primary CSV', auto_upload=True).classes('w-full')
                with ui.card().classes('w-96 p-8 shadow-xl'):
                    ui.label('Option B: DDL Blueprint').classes('text-h4 mb-4 text-emerald-900')
                    ui.select(['postgres', 'mysql', 'sqlite'], label='SQL Dialect').bind_value(local_state, 'dialect').classes('w-full mb-4')
                    ui.label('Build complex mock schemas starting from just a DDL file.').classes('text-gray-500 mb-6')
                    ui.upload(on_upload=handle_ddl_upload, label='Drop DDL File', auto_upload=True).classes('w-full')

    @ui.refreshable
    def project_view():
        if local_state["page"] == "project":
            if not local_state["project_data"]:
                ui.spinner()
                return

            with ui.column().classes('w-full'):
                project = local_state["project_data"]["project"]
                ui.label(f"Project: {project['name']}").classes('text-h4 mb-4 font-bold text-slate-800')
                
                with ui.row().classes('w-full gap-4'):
                    with ui.column().classes('w-1/4 gap-4'):
                        with ui.card().classes('w-full p-4 border-t-4 border-blue-500'):
                            ui.label('Detected Tables').classes('font-bold border-b pb-2 mb-2 text-slate-700')
                            for table in local_state["project_data"]["tables"]:
                                ui.label(f"{table['name']}").classes('text-sm px-2 py-1 rounded hover:bg-slate-100 cursor-default')
                                ui.label(f"↳ {table['row_count'] or 0} records").classes('text-xs text-slate-400 pl-4 mb-2')

                        with ui.card().classes('w-full p-4 border-t-4 border-indigo-500'):
                            ui.label('Entity Relations').classes('font-bold border-b pb-2 mb-2 text-slate-700')
                            if local_state["project_data"]["relations"]:
                                mermaid = "graph TD\n"
                                for rel in local_state["project_data"]["relations"]:
                                    mermaid += f"    {rel['to_table']} --> {rel['from_table']}\n"
                                ui.mermaid(mermaid).classes('w-full h-48')
                            else:
                                ui.label('No relations detected.').classes('text-slate-400 italic text-sm')

                    with ui.card().classes('flex-grow p-4 shadow-sm'):
                        table_names = [t['name'] for t in local_state["project_data"]["tables"]]
                        
                        def on_table_select(e):
                            local_state['selected_table_index'] = table_names.index(e.value)
                            project_view.refresh()

                        with ui.row().classes('items-center mb-4 gap-4'):
                            ui.label('Data Profile for:').classes('font-bold text-slate-600')
                            ui.select(table_names, value=table_names[local_state['selected_table_index']],
                                      on_change=on_table_select).classes('w-64')
                        
                        sel = local_state["project_data"]["tables"][local_state['selected_table_index']]
                        ui.aggrid({
                            'columnDefs': [
                                {'headerName': 'Column Name', 'field': 'name', 'sortable': True},
                                {'headerName': 'Null Count', 'field': 'null_count', 'width': 120},
                                {'headerName': 'Approx. Cardinality', 'field': 'cardinality', 'width': 180}
                            ], 
                            'rowData': sel['columns']
                        }).classes('h-96 w-full')

                ui.button('Go to Modeling Studio', on_click=lambda: switch_page('modeling')).classes('mt-6 self-end bg-blue-800 text-white px-8 py-2 rounded-lg shadow')

    @ui.refreshable
    def modeling_view():
        if local_state["page"] == "modeling" and local_state["project_data"]:
            with ui.column().classes('w-full px-4'):
                ui.label('Relational Modeling Studio').classes('text-h4 mb-2 font-bold text-slate-800')
                ui.label('Fine-tune your entity-relationship blueprint before generation.').classes('mb-6 text-slate-500')
                
                all_cols = []
                for table in local_state["project_data"]["tables"]:
                    with ui.card().classes('w-full mb-6 p-0 overflow-hidden border-0 shadow-md'):
                        ui.label(f"TABLE: {table['name']}").classes('bg-slate-800 text-white w-full px-6 py-2 font-bold text-sm tracking-widest')
                        with ui.column().classes('p-4 w-full gap-2'):
                            for col in table["columns"]:
                                all_cols.append(col)
                                with ui.row().classes('w-full items-center justify-between hover:bg-slate-50 p-2 rounded transition-colors'):
                                    with ui.column().classes('w-1/4'):
                                        ui.label(col['name']).classes('font-bold text-slate-700')
                                        ui.label(col['data_type'] or 'UNKNOWN').classes('text-xs text-slate-400')
                                    with ui.row().classes('gap-8 items-center'):
                                        with ui.row().classes('items-center gap-2'):
                                            ui.checkbox('').bind_value(col, 'is_pii')
                                            ui.label('PII').classes('text-xs font-bold text-rose-500' if col['is_pii'] else 'text-xs text-slate-400')
                                        ui.select(['auto', 'categorical', 'numerical', 'datetime'], label='Generator').bind_value(col, 'generator_type').classes('w-48')

                with ui.row().classes('w-full mt-8 gap-4 justify-end'):
                    ui.button('Save Blueprint', on_click=lambda: save_modeling(all_cols)).classes('bg-green-600 text-white px-8 py-3 rounded-lg shadow font-bold')
                    ui.button('Proceed to Generate', on_click=lambda: switch_page('generate')).classes('bg-blue-800 text-white px-8 py-3 rounded-lg shadow font-bold')

    async def save_modeling(config_list):
        try:
            async with httpx.AsyncClient() as client:
                await client.post(f"{BACKEND_URL}/project/{local_state['project_id']}/config/update", json=config_list)
            ui.notify("Blueprint Synced with Backend", type='positive')
        except Exception as e:
            ui.notify(f"Save Failed: {e}", type='negative')

    async def poll_task():
        if not local_state["task_id"]: return
        error_count = 0
        while local_state["task_status"] == "running":
            try:
                # Use a small timeout for polling to keep UI responsive
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(f"{BACKEND_URL}/task/{local_state['task_id']}")
                    data = resp.json()
                    local_state["task_status"] = data["status"]
                    local_state["task_progress"] = data["progress"]
                    local_state["task_logs"] = data["logs"]
                    error_count = 0 # Reset on success
                
                generate_view.refresh()
                if local_state["task_status"] in ["done", "failed"]:
                    break
                await asyncio.sleep(2)
            except Exception as e:
                error_count += 1
                if error_count > 5: # Only fail after multiple consecutive drops
                    local_state["task_status"] = "failed"
                    local_state["task_logs"].append(f"Lost connection to server: {str(e)}")
                    generate_view.refresh()
                    break
                await asyncio.sleep(3) # Wait before retry

    async def start_generation():
        local_state["task_status"] = "running"
        local_state["task_progress"] = 0
        local_state["task_logs"] = ["Initializing server request... (Seed determines reproducibility)"]
        generate_view.refresh()
        
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                params = {
                    "num_rows": int(local_state["num_rows"]),
                    "seed": int(local_state["seed"]),
                    "format": local_state["output_format"]
                }
                resp = await client.get(f"{BACKEND_URL}/generate/{local_state['project_id']}", params=params)
                if resp.status_code == 422:
                    local_state["task_status"] = "failed"
                    local_state["task_logs"].append(f"Validation Error (422): Check row counts and types.")
                    generate_view.refresh()
                    return
                
                data = resp.json()
                local_state["task_id"] = data["task_id"]
                asyncio.create_task(poll_task())
        except Exception as e:
            local_state["task_status"] = "failed"
            local_state["task_logs"].append(f"Connection Error: {str(e)}")
            local_state["task_logs"].append("Tip: Ensure the backend server is running and reachable.")
            generate_view.refresh()

    @ui.refreshable
    def generate_view():
        if local_state["page"] == "generate" and local_state["project_data"]:
            plan = local_state["generation_plan"]
            with ui.row().classes('w-full gap-4'):
                # Control Center
                with ui.column().classes('w-1/3 gap-4'):
                    with ui.card().classes('w-full p-8 shadow-lg border-l-4 border-blue-800'):
                        ui.label('Generation Config').classes('text-h4 mb-6 font-bold text-slate-800')
                        ui.number(label='Rows to Generate', value=100).bind_value(local_state, 'num_rows').classes('w-full mb-4').props('outlined')
                        ui.number(label='Target Seed', value=42).bind_value(local_state, 'seed').classes('w-full mb-6').props('outlined')
                        
                        ui.label('Output Extension').classes('text-xs font-bold text-slate-400 mb-2')
                        ui.radio(['csv', 'parquet'], value='csv').bind_value(local_state, 'output_format').props('inline')
                        
                        ui.button('LAUNCH SYNTHESIS', icon='bolt', 
                                  on_click=start_generation).classes('w-full py-4 mt-8 bg-blue-800 text-white text-lg font-bold rounded-xl shadow-xl hover:scale-105 transition-transform')
                    
                    if local_state["task_status"] != "idle":
                        with ui.card().classes('w-full p-4 bg-slate-50'):
                            ui.label('Pipeline Status').classes('text-sm font-bold text-slate-500 mb-2')
                            ui.linear_progress().bind_value(local_state, 'task_progress', forward=lambda v: v/100.0).classes('mb-2 rounded-full h-3')
                            
                            status_colors = {"running": "blue-500", "done": "green-600", "failed": "rose-600", "idle": "slate-400"}
                            ui.label(local_state["task_status"].upper()).classes(f'text-center font-bold text-{status_colors.get(local_state["task_status"])}')

                # Log & Details Area
                with ui.column().classes('flex-grow gap-4'):
                    with ui.card().classes('w-full p-8 shadow-sm'):
                        ui.label('Logical Dependency Plan').classes('text-h5 mb-4 font-bold text-slate-700 border-b pb-2')
                        if plan:
                            for i, tier in enumerate(plan['tiers']):
                                with ui.row().classes('w-full items-center mb-2'):
                                    ui.label(f"Phase {i+1}").classes('w-20 text-xs font-black text-slate-300')
                                    with ui.row().classes('flex-grow gap-2'):
                                        for t in tier:
                                            with ui.card().classes('bg-blue-50 px-3 py-1 border border-blue-100 flex-row items-center gap-2'):
                                                ui.icon('table_view', size='xs').classes('text-blue-400')
                                                ui.label(t).classes('text-xs font-bold text-blue-900')
                                                ui.label(f"{plan['row_counts'].get(t, 0)} obs").classes('text-[10px] text-blue-400 font-mono')
                        
                    if local_state["task_status"] != "idle":
                        with ui.card().classes('w-full p-4 bg-black text-emerald-400 font-mono text-xs shadow-inner'):
                            ui.label('SYSTEM LOGS').classes('text-slate-500 border-b border-slate-800 mb-2 pb-1')
                            with ui.scroll_area().classes('h-48 w-full'):
                                for log in local_state["task_logs"]:
                                    ui.label(f"> {log}").classes('mb-1')
                            
                            if local_state["task_status"] == "done":
                                ui.button('DOWNLOAD ASSETS', icon='download',
                                          on_click=lambda: ui.download(f"{BACKEND_URL}/task/{local_state['task_id']}/download")).classes('mt-4 w-full bg-emerald-600 font-bold text-white')

    # Initial Layout
    nav_bar()
    with ui.column().classes('max-w-6xl mx-auto w-full p-4'):
        upload_view()
        project_view()
        modeling_view()
        generate_view()

ui.run(title="Nexus Synth Studio", port=8080)
