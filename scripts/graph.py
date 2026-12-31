"""Run Cypher on Neo4j over HTTPS. Standard library only.

  python3 scripts/graph.py query 'MATCH (t:Task {id:$id}) RETURN t.status' '{"id":12}'
  python3 scripts/graph.py backup graph-backup.json
"""
import base64, json, os, sys, urllib.error, urllib.request


def run(statement, parameters=None):
    try:
        url = os.environ["NEO4J_QUERY_URL"]
        login = f'{os.environ["NEO4J_USERNAME"]}:{os.environ["NEO4J_PASSWORD"]}'
    except KeyError as e:
        sys.exit(f"GRAPH ERROR: {e.args[0]} is not set")
    request = urllib.request.Request(
        url,
        data=json.dumps({"statement": statement, "parameters": parameters or {}}).encode(),
        headers={
            "Authorization": "Basic " + base64.b64encode(login.encode()).decode(),
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.load(response)
    except urllib.error.HTTPError as e:
        sys.exit(f"GRAPH ERROR: HTTP {e.code} {e.read().decode(errors='replace')[:500]}")
    except (OSError, ValueError) as e:
        sys.exit(f"GRAPH ERROR: cannot reach Neo4j ({e}). Is the instance paused?")
    if body.get("errors"):
        sys.exit(f"GRAPH ERROR: {body['errors']}")
    data = body.get("data", {})
    return [dict(zip(data.get("fields", []), row)) for row in data.get("values", [])]


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] not in ("query", "backup"):
        sys.exit(__doc__)
    if sys.argv[1] == "query":
        rows = run(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {})
        print(json.dumps(rows, indent=2))
    else:
        nodes = run("MATCH (n) RETURN elementId(n) AS id, labels(n) AS labels, properties(n) AS props ORDER BY id")
        if not nodes:
            sys.exit("GRAPH ERROR: graph is empty, keeping the old backup")
        links = run("MATCH (a)-[r]->(b) RETURN elementId(a) AS from, type(r) AS type, elementId(b) AS to, properties(r) AS props ORDER BY from, type, to")
        with open(sys.argv[2], "w") as f:
            json.dump({"nodes": nodes, "links": links}, f, indent=2, sort_keys=True)
        print(f"Saved {len(nodes)} nodes and {len(links)} links")
