import requests, json, uuid

agents = [
    "http://192.168.56.101:5000/http_load",
    "http://192.168.56.102:5000/http_load",
]

run_id = str(uuid.uuid4())
payload = {
    "url": "http://192.168.56.101:8080/",
    "requests": 3000,
    "concurrency": 50,
    "run_id": run_id
}

results = []
for a in agents:
    r = requests.post(a, json=payload, timeout=300)
    res = r.json()
    print(a, res["status"], res.get("metrics"))
    results.append(res)

with open(f"results_http_{run_id}.json", "w", encoding="utf-8") as f:
    json.dump(results, f, indent=2)

print("Guardado:", f"results_http_{run_id}.json")
