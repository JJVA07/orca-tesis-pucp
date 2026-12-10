import requests

EMBY = "http://192.168.35.241:8096"
API_KEY = "<CLAVE_ELIMINADA>"  # la clave original se retiró antes de publicar
LIB_NAME = "Music videos"   # cambia si luego tienes más

def get(path, params=None):
    params = params or {}
    params["api_key"] = API_KEY
    r = requests.get(EMBY.rstrip("/") + path, params=params, timeout=15)
    r.raise_for_status()
    return r.json()

# 1) user_id
users = get("/Users")
user_id = users[0]["Id"]
print("USER_ID =", user_id)

# 2) librerías
views = get(f"/Users/{user_id}/Views")
print("\n=== LIBRERIAS ===")
for v in views.get("Items", []):
    print(f'{v.get("Name")} | {v.get("Id")} | {v.get("CollectionType")}')

# 3) escoger librería
lib = next((v for v in views.get("Items", []) if v.get("Name") == LIB_NAME), None)
if not lib:
    raise SystemExit(f"No encuentro la librería '{LIB_NAME}'.")

lib_id = lib["Id"]
print("\nLIB_ID =", lib_id)

# 4) listar videos (solo MusicVideo + Video + Movie)
items = get(f"/Users/{user_id}/Items", params={
    "ParentId": lib_id,
    "Recursive": "true",
    "IncludeItemTypes": "MusicVideo,Video,Movie,Episode",
    "Limit": "200",
    "StartIndex": "0",
    "SortBy": "SortName",
    "SortOrder": "Ascending"
})

print("\n=== VIDEOS (Name | Type | Id) ===")
print("TOTAL =", items.get("TotalRecordCount", 0))
for it in items.get("Items", []):
    print(f'{it.get("Name")} | {it.get("Type")} | {it.get("Id")}')
