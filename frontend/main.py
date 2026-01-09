import httpx
from nicegui import ui, events
import asyncio

# Configuration
BACKEND_URL = "http://localhost:8000"

# Unified Studio State
state = {
    "page": "upload", # upload, project, modeling, generate
    "project_id": None,
    "project_data": None, # { project: {}, tables: [ {columns: []} ], relations: [] }
    "graph_data": None,
    "num_rows": 100,
    "seed": 42,
    "is_generating": False,
    "download_url": None,
    "dialect": "postgres",
    "selected_table_index": 0,
    "generation_plan": None
}

def refresh_all():
    upload_view.refresh()
    project_view.refresh()
    modeling_view.refresh()
    generate_view.refresh()
    nav_bar.refresh()

@ui.refreshable
def nav_bar():
    with ui.row().classes('w-full bg-blue-50 p-4 items-center justify-between mb-4 shadow-sm'):
        ui.label('NEXUS SYNTH STUDIO').classes('text-h5 font-bold text-blue-800')
        with ui.row().classes('gap-4'):
            ui.button('1. Upload', on_click=lambda: switch_page('upload')).props('flat' if state['page'] != 'upload' else '')
            ui.button('2. Project Workspace', on_click=lambda: switch_page('project')).props('flat' if state['page'] != 'project' else '').set_enabled(bool(state['project_id']))
            ui.button('3. Modeling Studio', on_click=lambda: switch_page('modeling')).props('flat' if state['page'] != 'modeling' else '').set_enabled(bool(state['project_id']))
            ui.button('4. Generate', on_click=lambda: switch_page('generate')).props('flat' if state['page'] != 'generate' else '').set_enabled(bool(state['project_id']))

def switch_page(name):
    state["page"] = name
    if name in ['project', 'modeling', 'generate']:
        asyncio.create_task(load_project())
    refresh_all()

async def load_project():
    try:
        response = await httpx.AsyncClient().get(f"{BACKEND_URL}/project/{state['project_id']}", timeout=30.0)
        state["project_data"] = response.json()
        
        # Also load the generation plan
        plan_resp = await httpx.AsyncClient().get(f"{BACKEND_URL}/project/{state['project_id']}/plan", params={"base_rows": state["num_rows"]}, timeout=10.0)
        state["generation_plan"] = plan_resp.json()
        
        refresh_all()
    except Exception as e:
        ui.notify(f"Error loading project/plan: {e}")

async def handle_upload_response(response):
    response.raise_for_status()
    data = response.json()
    state["project_id"] = data["project_id"]
    ui.notify("Project Created Successfully")
    switch_page('project')

async def handle_csv_upload(e: events.UploadEventArguments):
    try:
        content = await e.file.read()
        files = {'file': (e.file.name, content, 'text/csv')}
        async with httpx.AsyncClient() as client:
            response = await client.post(f"{BACKEND_URL}/upload", files=files, timeout=60.0)
            await handle_upload_response(response)
    except Exception as ex:
        ui.notify(f"Upload failed: {str(ex)}", type='negative')

async def handle_add_table(e: events.UploadEventArguments):
    try:
        content = await e.file.read()
        files = {'file': (e.file.name, content, 'text/csv')}
        async with httpx.AsyncClient() as client:
            await client.post(f"{BACKEND_URL}/project/{state['project_id']}/add-table", files=files, timeout=60.0)
            ui.notify(f"Table {e.file.name} added!")
            await load_project()
    except Exception as ex:
        ui.notify(f"Add table failed: {str(ex)}", type='negative')

async def handle_ddl_upload(e: events.UploadEventArguments):
    try:
        content = await e.file.read()
        files = {'file': (e.file.name, content, 'application/sql')}
        params = {"dialect": state["dialect"]}
        async with httpx.AsyncClient() as client:
            response = await client.post(f"{BACKEND_URL}/upload-ddl", files=files, params=params, timeout=60.0)
            await handle_upload_response(response)
    except Exception as ex:
        ui.notify(f"DDL Analysis failed: {str(ex)}", type='negative')

@ui.refreshable
def upload_view():
    if state["page"] == "upload":
        with ui.row().classes('w-full gap-8 mx-auto justify-center mt-20'):
            with ui.card().classes('w-96 p-8'):
                ui.label('Option A: CSV Ingestion').classes('text-h5 mb-4')
                ui.label('Start with a CSV to profile and synthesize.').classes('mb-6 text-gray-600')
                ui.upload(on_upload=handle_csv_upload, label='Select Primary CSV', auto_upload=True).classes('w-full')
            
            with ui.card().classes('w-96 p-8'):
                ui.label('Option B: DDL Blueprint').classes('text-h5 mb-4')
                ui.select(['postgres', 'mysql', 'sqlite'], label='SQL Dialect').bind_value(state, 'dialect').classes('w-full mb-4')
                ui.label('Upload a .sql DDL file for schema-only generation.').classes('mb-6 text-gray-600')
                ui.upload(on_upload=handle_ddl_upload, label='Select DDL (.sql)', auto_upload=True).classes('w-full')

@ui.refreshable
def project_view():
    if state["page"] == "project":
        if not state["project_data"]:
            with ui.column().classes('w-full items-center justify-center mt-20'):
                ui.spinner(size='lg')
                ui.label('Loading Studio Workspace...')
            return

        with ui.column().classes('w-full'):
            project = state["project_data"]["project"]
            ui.label(f"Project: {project['name']}").classes('text-h4 mb-4')
            
            with ui.row().classes('w-full gap-4'):
                # Left Column: Tables & Relations
                with ui.column().classes('w-1/3 gap-4'):
                    with ui.card().classes('w-full p-4'):
                        ui.label('Schema Tables').classes('font-bold border-b pb-2 mb-2')
                        for table in state["project_data"]["tables"]:
                            with ui.row().classes('justify-between w-full'):
                                ui.label(table['name']).classes('text-sm')
                                ui.label(f"{table['row_count'] or 0} rows").classes('text-xs text-gray-400')
                        
                        if project['source_type'] == 'CSV':
                            ui.separator().classes('my-4')
                            ui.label('Add Another Table').classes('text-xs font-bold mb-2')
                            ui.upload(on_upload=handle_add_table, label='Upload CSV', auto_upload=True).classes('w-full').props('compact')

                    with ui.card().classes('w-full p-4'):
                        ui.label('Entity Relations Graph').classes('font-bold border-b pb-2 mb-2')
                        if state["project_data"]["relations"]:
                            mermaid_code = "graph TD\n"
                            for rel in state["project_data"]["relations"]:
                                # parent -> child using HMA logic
                                optional_tag = " (opt)" if rel.get('is_optional') else ""
                                mermaid_code += f"    {rel['to_table']} -- \"{rel.get('cardinality','1:N')}{optional_tag}\" --> {rel['from_table']}\n"
                            ui.mermaid(mermaid_code).classes('w-full')
                        else:
                            ui.label('No relations...').classes('italic text-xs text-gray-400')
                        
                        if project['source_type'] == 'CSV' and len(state["project_data"]["tables"]) > 1:
                            ui.button('Add Link', on_click=lambda: link_dialog.open()).classes('mt-4 w-full h-8 text-xs')

                # Right Column: Profiler Grid
                with ui.card().classes('flex-grow p-4'):
                    ui.label('Data Profiler (Selection)').classes('font-bold border-b pb-2 mb-2')
                    table_names = [t['name'] for t in state["project_data"]["tables"]]
                    ui.select(table_names, label='View Stats for Table', on_change=project_view.refresh).bind_value(state, 'selected_table_index', 
                                                                                  forward=lambda v: table_names.index(v) if v in table_names else 0).classes('w-64 mb-4')
                    
                    selected_table = state["project_data"]["tables"][state["selected_table_index"]]
                    ui.aggrid({
                        'columnDefs': [
                            {'headerName': 'Column', 'field': 'name'},
                            {'headerName': 'Nulls', 'field': 'null_count'},
                            {'headerName': 'Min', 'field': 'min_val'},
                            {'headerName': 'Max', 'field': 'max_val'},
                            {'headerName': 'Cardinality', 'field': 'cardinality'},
                        ],
                        'rowData': selected_table['columns'],
                    }).classes('h-96 w-full')

            ui.button('Proceed to Modeling', on_click=lambda: switch_page('modeling')).classes('mt-6 self-end bg-blue-800 text-white')

# Relation Dialog
with ui.dialog() as link_dialog, ui.card().classes('p-6'):
    ui.label('Define Foreign Key Link').classes('text-h6 mb-4')
    from_t = ui.select([], label='Child Table (From)')
    from_c = ui.select([], label='FK Column')
    
    ui.label('references').classes('text-center my-2 text-gray-400')
    
    to_t = ui.select([], label='Parent Table (To)')
    to_c = ui.select([], label='PK Column')
    
    def update_cols():
        if state["project_data"]:
            from_t.options = [t['name'] for t in state["project_data"]["tables"]]
            to_t.options = [t['name'] for t in state["project_data"]["tables"]]
            
            def on_child_change():
                table = next(t for t in state["project_data"]["tables"] if t['name'] == from_t.value)
                from_c.options = [c['name'] for c in table['columns']]
            
            def on_parent_change():
                table = next(t for t in state["project_data"]["tables"] if t['name'] == to_t.value)
                to_c.options = [c['name'] for c in table['columns']]
                
            from_t.on('change', on_child_change)
            to_t.on('change', on_parent_change)

    async def save_rel():
        async with httpx.AsyncClient() as client:
            await client.post(f"{BACKEND_URL}/project/{state['project_id']}/add-relation", params={
                "from_table": from_t.value,
                "from_col": from_c.value,
                "to_table": to_t.value,
                "to_col": to_c.value
            })
            ui.notify("Relation saved!")
            link_dialog.close()
            await load_project()

    ui.button('Create Link', on_click=save_rel).classes('w-full mt-6')
    link_dialog.on('open', update_cols)

@ui.refreshable
def modeling_view():
    if state["page"] == "modeling" and state["project_data"]:
        with ui.column().classes('w-full px-4'):
            ui.label('Relational Modeling Studio').classes('text-h4 mb-2')
            
            all_cols = []
            for table in state["project_data"]["tables"]:
                ui.label(f"Table: {table['name']}").classes('text-h6 mt-4 mb-2 text-blue-800 border-l-4 border-blue-800 pl-2')
                for col in table["columns"]:
                    all_cols.append(col)
                    with ui.card().classes('w-full mb-2 p-2'):
                        with ui.row().classes('w-full items-center justify-between'):
                            with ui.column().classes('w-1/4'):
                                ui.label(col['name']).classes('text-bold')
                                ui.label(col['data_type']).classes('text-xs text-gray-400')
                            with ui.row().classes('gap-4 items-center'):
                                ui.checkbox('PII').bind_value(col, 'is_pii')
                                ui.select(['auto', 'categorical', 'numerical', 'datetime'], label='Gen').bind_value(col, 'generator_type').classes('w-32')
                                ui.slider(min=0, max=100).bind_value(col, 'randomization_pct').classes('w-32')

            ui.button('Save Modeling Blueprint', on_click=lambda: save_modeling(all_cols)).classes('mt-8 bg-green-700 text-white w-full py-4')

async def save_modeling(config_list):
    try:
        await httpx.AsyncClient().post(f"{BACKEND_URL}/project/{state['project_id']}/config/update", json=config_list)
        ui.notify("Blueprint Saved")
    except Exception as e:
        ui.notify(f"Save failed: {e}", type='negative')

@ui.refreshable
def generate_view():
    if state["page"] == "generate" and state["project_data"]:
        project = state["project_data"]["project"]
        tables = state["project_data"]["tables"]
        plan = state["generation_plan"]
        
        with ui.row().classes('w-full gap-4'):
            # Controls
            with ui.card().classes('w-1/3 p-8 shadow-lg'):
                ui.label('Synthesis Pipeline').classes('text-h4 mb-2')
                ui.label(f"Mode: {'Relational' if len(tables) > 1 else 'Flat'}").classes('mb-8 text-blue-600')
                
                ui.number(label='Base Row Count', value=100).bind_value(state, 'num_rows').classes('w-full mb-4')
                ui.number(label='Global Seed', value=42).bind_value(state, 'seed').classes('w-full mb-8')
                
                def trigger_gen():
                    url = f"{BACKEND_URL}/generate/{state['project_id']}?num_rows={state['num_rows']}&seed={state['seed']}"
                    ui.download(url)
                    ui.notify("Pipeline started!")

                ui.button('Launch Pipeline', on_click=trigger_gen).classes('w-full py-6 bg-blue-800 text-white text-xl font-bold')

            # Plan Visualization
            with ui.card().classes('flex-grow p-8 shadow-lg'):
                ui.label('Generation Plan (DAG Execution)').classes('text-h5 mb-4')
                if plan:
                    with ui.column().classes('w-full gap-4'):
                        for i, tier in enumerate(plan['tiers']):
                            with ui.row().classes('w-full items-center gap-4'):
                                ui.label(f"TIER {i}").classes('font-bold text-gray-400 w-16')
                                with ui.row().classes('flex-grow gap-2'):
                                    for t_name in tier:
                                        rows = plan['row_counts'].get(t_name, 0)
                                        with ui.card().classes('bg-blue-50 p-2 border border-blue-200'):
                                            ui.label(t_name).classes('text-sm font-bold')
                                            ui.label(f"{rows} rows").classes('text-xs text-blue-800')
                else:
                    ui.label('Computing plan...').classes('italic text-gray-400')

# Initial Page Layout
nav_bar()
with ui.column().classes('max-w-6xl mx-auto w-full p-4'):
    upload_view()
    project_view()
    modeling_view()
    generate_view()

ui.run(title="Nexus Synth Studio", port=8080)
