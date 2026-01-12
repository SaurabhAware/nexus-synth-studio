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
        "generation_plan": None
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
                with ui.card().classes('w-96 p-8'):
                    ui.label('Option A: CSV Ingestion').classes('text-h5 mb-4')
                    ui.upload(on_upload=handle_csv_upload, label='Select Primary CSV', auto_upload=True).classes('w-full')
                with ui.card().classes('w-96 p-8'):
                    ui.label('Option B: DDL Blueprint').classes('text-h5 mb-4')
                    ui.select(['postgres', 'mysql', 'sqlite'], label='Dialect').bind_value(local_state, 'dialect').classes('w-full mb-4')
                    ui.upload(on_upload=handle_ddl_upload, label='Select DDL', auto_upload=True).classes('w-full')

    @ui.refreshable
    def project_view():
        if local_state["page"] == "project":
            if not local_state["project_data"]:
                ui.spinner()
                return

            with ui.column().classes('w-full'):
                project = local_state["project_data"]["project"]
                ui.label(f"Project: {project['name']}").classes('text-h4 mb-4')
                
                with ui.row().classes('w-full gap-4'):
                    with ui.column().classes('w-1/3 gap-4'):
                        with ui.card().classes('w-full p-4'):
                            ui.label('Tables').classes('font-bold border-b pb-2 mb-2')
                            for table in local_state["project_data"]["tables"]:
                                ui.label(f"{table['name']} ({table['row_count'] or 0} rows)").classes('text-sm')

                        with ui.card().classes('w-full p-4'):
                            ui.label('Relations Graph').classes('font-bold border-b pb-2 mb-2')
                            if local_state["project_data"]["relations"]:
                                mermaid = "graph TD\n"
                                for rel in local_state["project_data"]["relations"]:
                                    mermaid += f"    {rel['to_table']} --> {rel['from_table']}\n"
                                ui.mermaid(mermaid).classes('w-full')
                            else:
                                ui.label('No relations...')

                    with ui.card().classes('flex-grow p-4'):
                        table_names = [t['name'] for t in local_state["project_data"]["tables"]]
                        
                        def on_table_select(e):
                            local_state['selected_table_index'] = table_names.index(e.value)
                            project_view.refresh()

                        ui.select(table_names, label='View Table', 
                                  value=table_names[local_state['selected_table_index']],
                                  on_change=on_table_select).classes('w-64 mb-4')
                        
                        sel = local_state["project_data"]["tables"][local_state['selected_table_index']]
                        ui.aggrid({
                            'columnDefs': [{'field': 'name'}, {'field': 'null_count'}, {'field': 'cardinality'}], 
                            'rowData': sel['columns']
                        }).classes('h-96 w-full')

                ui.button('Proceed to Modeling', on_click=lambda: switch_page('modeling')).classes('mt-6 self-end bg-blue-800 text-white')

    @ui.refreshable
    def modeling_view():
        if local_state["page"] == "modeling" and local_state["project_data"]:
            with ui.column().classes('w-full px-4'):
                ui.label('Modeling Studio').classes('text-h4 mb-2')
                all_cols = []
                for table in local_state["project_data"]["tables"]:
                    ui.label(table['name']).classes('text-h6 mt-4')
                    for col in table["columns"]:
                        all_cols.append(col)
                        with ui.card().classes('w-full mb-2 p-2'):
                            with ui.row().classes('w-full items-center justify-between'):
                                ui.label(col['name'])
                                with ui.row().classes('gap-4'):
                                    ui.checkbox('PII').bind_value(col, 'is_pii')
                                    ui.select(['auto', 'categorical', 'numerical'], label='Gen').bind_value(col, 'generator_type').classes('w-32')

                ui.button('Save Blueprint', on_click=lambda: save_modeling(all_cols)).classes('mt-8 bg-green-700 text-white w-full')
            
            ui.button('Proceed to Generation', on_click=lambda: switch_page('generate')).classes('mt-4 self-end bg-blue-800 text-white')

    async def save_modeling(config_list):
        async with httpx.AsyncClient() as client:
            await client.post(f"{BACKEND_URL}/project/{local_state['project_id']}/config/update", json=config_list)
        ui.notify("Saved")

    @ui.refreshable
    def generate_view():
        if local_state["page"] == "generate" and local_state["project_data"]:
            plan = local_state["generation_plan"]
            with ui.row().classes('w-full gap-4'):
                with ui.card().classes('w-1/3 p-8 shadow-lg'):
                    ui.label('Pipeline').classes('text-h4')
                    ui.number(label='Base Rows').bind_value(local_state, 'num_rows').classes('w-full')
                    ui.button('Generate', on_click=lambda: ui.download(f"{BACKEND_URL}/generate/{local_state['project_id']}?num_rows={local_state['num_rows']}")).classes('w-full py-6 mt-4')

                with ui.card().classes('flex-grow p-8'):
                    ui.label('Execution Plan').classes('text-h5 mb-4')
                    if plan:
                        for i, tier in enumerate(plan['tiers']):
                            with ui.row().classes('gap-2 mb-2'):
                                ui.label(f"Tier {i}:").classes('font-bold')
                                for t in tier:
                                    ui.label(t).classes('bg-blue-100 px-2 rounded')

    # Initial Layout
    nav_bar()
    with ui.column().classes('max-w-6xl mx-auto w-full p-4'):
        upload_view()
        project_view()
        modeling_view()
        generate_view()

ui.run(title="Nexus Synth Studio", port=8080)
