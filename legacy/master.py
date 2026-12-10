import requests, uuid, json, time
from concurrent.futures import ThreadPoolExecutor, as_completed

agents = [
    "http://192.168.56.101:5000/run",
    "http://192.168.56.102:5000/run"
]

levels = [("bajo", 1), ("medio", 2), ("alto", 4)]
all_results = []
run_id = str(uuid.uuid4())

def call_agent(url, payload):
    r = requests.post(url, json=payload, timeout=120)
    return url, r.json()

for level_name, workers in levels:
    print(f"\n=== Nivel: {level_name} (workers={workers}) ===")
    payload = {"test": "cpu", "duration": 10, "workers": workers, "run_id": run_id, "level": level_name}

    with ThreadPoolExecutor(max_workers=len(agents)) as ex:
        futures = [ex.submit(call_agent, a, payload) for a in agents]
        for f in as_completed(futures):
            url, res = f.result()
            print(url, res.get("metrics", {}), res.get("status"), "dur:", res.get("duration_real"))
            all_results.append(res)

    time.sleep(2)

with open(f"results_cpu_{run_id}.json", "w", encoding="utf-8") as f:
    json.dump(all_results, f, indent=2)

print("\nGuardado:", f"results_cpu_{run_id}.json")
