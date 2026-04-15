import os
import csv
import requests
from dotenv import load_dotenv
from servicenow_tables import TABLES_ORDERED

def fetch_table_data():
    load_dotenv()
    instance = os.getenv("SN_INSTANCE", "").strip().rstrip("/")
    user = os.getenv("SN_USER", "").strip()
    password = os.getenv("SN_PASS", "").strip()
    
    if not instance or not user or not password:
        print("Missing credentials in .env")
        return

    out_dir = os.path.join("data", "csv_export")
    os.makedirs(out_dir, exist_ok=True)

    print(f"Fetching raw data from API: {instance}")
    print("-" * 60)

    for table in TABLES_ORDERED:
        url = f"{instance}/api/now/table/{table}"
        # We explicitly set sysparm_display_value=false to force the API to return pure Database values (sys_ids, Integers)
        params = {
            "sysparm_limit": 10000,
            "sysparm_display_value": "false",
            "sysparm_exclude_reference_link": "true"
        }
        print(f"[{table}] Fetching...")
        
        all_records = []
        offset = 0
        limit = 10000
        
        while True:
            params = {
                "sysparm_limit": limit,
                "sysparm_offset": offset,
                "sysparm_display_value": "false",
                "sysparm_exclude_reference_link": "true"
            }
            try:
                response = requests.get(url, auth=(user, password), params=params, timeout=120)
                if response.status_code == 200:
                    records = response.json().get("result", [])
                    all_records.extend(records)
                    print(f"    -> Fetched {len(records)} rows (Offset: {offset})")
                    if len(records) < limit:
                        break
                    offset += limit
                else:
                    print(f"  -> Error {response.status_code}: {response.text}")
                    break
            except Exception as e:
                print(f"  -> Exception fetching {table} at offset {offset}: {e}")
                break

        if not all_records:
            print(f"  -> No data found for {table}")
            
            # Create an empty file with no headers so servicenow_tables.py safely ignores it
            csv_path = os.path.join(out_dir, f"{table}.csv")
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                pass
            continue
            
        # Collect headers
        headers = set()
        for r in all_records:
            headers.update(r.keys())
        headers = sorted(list(headers))
        
        csv_path = os.path.join(out_dir, f"{table}.csv")
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            
            for r in all_records:
                flat_r = {}
                for k, v in r.items():
                    if isinstance(v, dict) and "value" in v:
                        flat_r[k] = v["value"]
                    else:
                        flat_r[k] = v
                writer.writerow(flat_r)
                
        print(f"  -> Saved {len(all_records)} TOTAL raw rows to {csv_path}")

if __name__ == "__main__":
    fetch_table_data()
