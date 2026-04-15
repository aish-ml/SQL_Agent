import json
import os

filepath = 'c:/Users/Aishwarya/projects/poc-rag/servicenow_schema_description.json'

cmn_department = {
  "description": "Represents an organizational department within a company. Used for tracking where users belong, cost center allocation, and CI ownership.",
  "purpose": "Group users and assets by functional business unit or department.",
  "primary_key": "sys_id",
  "foreign_keys": [
    { "column": "company", "references": "core_company.sys_id", "description": "Company this department belongs to" },
    { "column": "dept_head", "references": "sys_user.sys_id", "description": "The head or manager of the department" },
    { "column": "parent", "references": "cmn_department.sys_id", "description": "Parent department in the hierarchy" }
  ],
  "relationships": {
    "referenced_by": ["sys_user (department)", "cmdb_ci (department)"],
    "self_referential": ["parent"]
  },
  "columns": {
    "sys_id": { "type": "TEXT", "primary_key": True, "description": "Unique GUID for the department." },
    "name": { "type": "TEXT", "description": "Name of the department (e.g., 'Engineering', 'HR')." },
    "description": { "type": "TEXT", "description": "Description of the department's function." },
    "id": { "type": "TEXT", "description": "Optional generic ID code for integration." },
    "company": { "type": "TEXT", "foreign_key": "core_company.sys_id", "description": "Company reference." },
    "dept_head": { "type": "TEXT", "foreign_key": "sys_user.sys_id", "description": "Department leader or head." },
    "parent": { "type": "TEXT", "foreign_key": "cmn_department.sys_id", "description": "Parent department." }
  }
}

cmn_location = {
  "description": "Represents a physical or logical geographic location, such as a city, building, floor, or room. Used for routing location-based incidents, asset deployment, and user profiles.",
  "purpose": "Define geographic or facility-based locations linking users, hardware assets, and localized incidents.",
  "primary_key": "sys_id",
  "foreign_keys": [
    { "column": "company", "references": "core_company.sys_id", "description": "Company that operates this location" },
    { "column": "parent", "references": "cmn_location.sys_id", "description": "Parent location in the geographic hierarchy" },
    { "column": "contact", "references": "sys_user.sys_id", "description": "Primary user contact for this location" }
  ],
  "relationships": {
    "referenced_by": ["sys_user (location)", "cmdb_ci (location)", "task (location)", "incident (via caller location)"],
    "self_referential": ["parent"]
  },
  "columns": {
    "sys_id": { "type": "TEXT", "primary_key": True, "description": "Unique GUID for the location." },
    "name": { "type": "TEXT", "description": "Name of the location (e.g., 'London', 'Building 4')." },
    "full_name": { "type": "TEXT", "description": "Hierarchical full name (e.g., 'UK/London/Building 4')." },
    "street": { "type": "TEXT", "description": "Street address." },
    "city": { "type": "TEXT", "description": "City where the location is based." },
    "state": { "type": "TEXT", "description": "State or province." },
    "zip": { "type": "TEXT", "description": "Postal code." },
    "country": { "type": "TEXT", "description": "Country where the location is based." },
    "latitude": { "type": "TEXT", "description": "Geo latitude." },
    "longitude": { "type": "TEXT", "description": "Geo longitude." },
    "parent": { "type": "TEXT", "foreign_key": "cmn_location.sys_id", "description": "Parent geographic location." },
    "contact": { "type": "TEXT", "foreign_key": "sys_user.sys_id", "description": "Primary point of contact for the location." }
  }
}

try:
    with open(filepath, 'r', encoding='utf-8') as f:
        data = json.load(f)
        
    if "cmn_department" not in data["schema_metadata"]["tables"]:
        data["schema_metadata"]["tables"].append("cmn_department")
        data["schema_metadata"]["tables"].append("cmn_location")
    
    data["tables"]["cmn_department"] = cmn_department
    data["tables"]["cmn_location"] = cmn_location
    
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    print("Successfully patched servicenow_schema_description.json")
except Exception as e:
    print(f"Error: {e}")
