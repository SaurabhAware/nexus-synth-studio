import sqlglot
from sqlglot import exp, parse_one
from typing import List, Dict, Any

def parse_ddl(sql_text: str, dialect: str = "postgres") -> List[Dict[str, Any]]:
    """
    Parses DDL SQL text and extracts table definitions, columns, PKs, and FKs.
    Supports 'postgres' and 'mysql' dialects via sqlglot.
    """
    tables = []
    
    # Split by semicolon or try to parse the whole block
    # sqlglot.parse can handle multiple statements
    expressions = sqlglot.parse(sql_text, read=dialect)
    
    for expression in expressions:
        if isinstance(expression, exp.Create):
            # We are looking for CREATE TABLE
            if expression.args.get("kind") == "TABLE":
                table_def = expression.this
                table_name = table_def.this.name
                
                columns = []
                primary_keys = []
                foreign_keys = []
                
                # Iterate through column and constraint definitions
                for part in table_def.expressions:
                    if isinstance(part, exp.ColumnDef):
                        col_name = part.this.name
                        col_type = part.args.get("kind")
                        
                        columns.append({
                            "name": col_name,
                            "type": str(col_type),
                            "is_nullable": not part.args.get("not_null")
                        })
                        
                        # Check for inline primary key
                        if any(isinstance(c, exp.PrimaryKeyColumnConstraint) for c in part.args.get("constraints", [])):
                            primary_keys.append(col_name)
                            
                    elif isinstance(part, exp.PrimaryKey):
                        # Multi-column primary key or named PK constraint
                        for col in part.expressions:
                            if isinstance(col, exp.Column):
                                primary_keys.append(col.name)
                                
                    elif isinstance(part, exp.ForeignKey):
                        # Foreign key constraint
                        cols = [c.name for c in part.expressions if isinstance(c, exp.Column)]
                        ref_table = part.args.get("reference").this.name
                        ref_cols = [c.name for c in part.args.get("reference").expressions if isinstance(c, exp.Column)]
                        
                        foreign_keys.append({
                            "columns": cols,
                            "ref_table": ref_table,
                            "ref_columns": ref_cols
                        })
                
                tables.append({
                    "table_name": table_name,
                    "columns": columns,
                    "primary_keys": primary_keys,
                    "foreign_keys": foreign_keys
                })
                
    return tables

def normalize_schema(raw_tables: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Normalizes the raw parsed tables into a canonical schema model.
    """
    return {
        "tables": raw_tables,
        "version": "1.0"
    }
