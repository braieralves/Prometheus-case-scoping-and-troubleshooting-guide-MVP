"""A tiny MCP server over stdio used by the tests: one tool, get_case, that returns a support case as JSON."""
import json
import sys

CASE = {
    "caseNumber": "2412010040001234",
    "title": "Missing custom Prometheus metrics on AKS",
    "description": "<p>Our custom redis exporter metrics are missing in the workspace, but the default metrics are fine.</p>",
    "notes": [
        {"createdOn": "2026-11-30", "author": "Customer", "body": "Cluster /subscriptions/00000000-1111-2222-3333-444444444444/resourceGroups/rg-aks/providers/Microsoft.ContainerService/managedClusters/aks-demo uses a PodMonitor."},
        {"createdOn": "2026-12-01", "author": "Engineer", "body": "Asked for the PodMonitor YAML."},
    ],
}

def handle(message):
    """The JSON-RPC answer for one request, or None for a notification."""
    method, request_id = message.get("method"), message.get("id")
    if request_id is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-supportiq", "version": "0"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "search_documents", "description": "x", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}}},
                            {"name": "get_case_details", "description": "Get a case", "inputSchema": {"type": "object", "properties": {"caseNumber": {"type": "string"}}, "required": ["caseNumber"]}}]}
    elif method == "tools/call":
        arguments = message["params"]["arguments"]
        if arguments.get("caseNumber") == CASE["caseNumber"]:
            result = {"content": [{"type": "text", "text": json.dumps({"case": CASE})}]}
        else:
            result = {"isError": True, "content": [{"type": "text", "text": "Case not found"}]}
    else:
        result = {}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


if __name__ == "__main__":
    for line in sys.stdin:
        answer = handle(json.loads(line))
        if answer is not None:
            sys.stdout.write(json.dumps(answer) + "\n")
            sys.stdout.flush()
