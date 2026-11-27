"""
Example 17: A2A, handing a task to an agent you don't own.

§7's subagent lives in your process. You wrote it, you share its sandbox, and
calling it is a function call. A2A (Agent2Agent) is for the other case: the
agent belongs to another team or vendor and sits across a network boundary.
You can't import it. All you get is what it publishes and what it sends back.

This example plays both sides with no network and no SDK. A "currency" agent,
owned by an imaginary other team, is reachable only through a fake transport
that carries JSON text. Nothing but strings crosses the boundary, which is the
point: no shared objects, no shared memory, no peeking at the other side.

The flow follows the A2A v1.0 spec (a2a-protocol.org), cut down:

  1. Discovery. GET /.well-known/agent-card.json returns the Agent Card: name,
     skills, capabilities, and which interfaces (URL + protocol binding) it has.
  2. SendMessage. A JSON-RPC call carrying a Message (role + parts).
  3. The reply is a Task with a status. Here the first reply is
     TASK_STATE_INPUT_REQUIRED, because the request left out the amount.
  4. A second message on the same taskId continues the task. The result comes
     back as an Artifact, a typed output made of parts, not as chat text.
  5. GetTask reads the task's current state again.

What this leaves out, on purpose: HTTP, auth (the card can declare OAuth,
mTLS, API keys and more), streaming, push notifications, signed cards, and
random UUIDs (the ids here are counters so the output is stable). Those are
exactly the parts that make A2A worth a spec, and exactly why you don't want
it between two agents in the same process.

Run it (offline, no key, standard library only):

    python examples/17_a2a_handoff.py
"""

import json

A2A_VERSION = "1.0"
AGENT_URL = "https://fx.other-team.example/a2a/v1"
RATES = {("EUR", "USD"): 1.10, ("USD", "EUR"): 0.91}


# --- the remote side: another team's agent ---------------------------------
# Imagine this runs on their servers. The client never touches these objects.

AGENT_CARD = {
    "name": "FX Agent",
    "description": "Converts amounts between currencies at today's rate.",
    "version": "2.3.0",
    "supportedInterfaces": [
        {"url": AGENT_URL, "protocolBinding": "JSONRPC", "protocolVersion": A2A_VERSION}
    ],
    "capabilities": {"streaming": False, "pushNotifications": False},
    "defaultInputModes": ["text/plain"],
    "defaultOutputModes": ["application/json"],
    "skills": [
        {
            "id": "convert",
            "name": "Convert currency",
            "description": "Convert an amount from one currency to another.",
            "tags": ["fx", "currency"],
            "examples": ["convert 250 EUR to USD"],
        }
    ],
}

_tasks: dict[str, dict] = {}
_ids = {"task": 0, "msg": 0, "artifact": 0}


def _next(kind: str) -> str:
    _ids[kind] += 1
    return f"{kind}-{_ids[kind]}"


def _agent_reply(text: str) -> dict:
    return {"messageId": _next("msg"), "role": "ROLE_AGENT", "parts": [{"text": text}]}


def _remote_handle(method: str, params: dict) -> dict:
    """The other team's agent logic. A rule-based stand-in for a model."""
    if method == "GetTask":
        return {"task": _tasks[params["id"]]}
    if method != "SendMessage":
        raise ValueError(f"method not found: {method}")

    msg = params["message"]
    text = " ".join(p["text"] for p in msg["parts"] if "text" in p).upper()
    task = _tasks.get(msg.get("taskId", ""))
    if task is None:
        task = {"id": _next("task"), "contextId": "ctx-1", "history": []}
        _tasks[task["id"]] = task
    task["history"].append(msg)

    # Gather what we know so far from every message on this task.
    words = " ".join(
        p["text"] for m in task["history"] for p in m["parts"] if "text" in p
    ).upper().split()
    amount = next((float(w) for w in words if w.replace(".", "", 1).isdigit()), None)
    codes = [w for w in words if w in {"EUR", "USD"}]

    if len(codes) < 2:
        task["status"] = {"state": "TASK_STATE_REJECTED",
                          "message": _agent_reply("I only convert between EUR and USD.")}
    elif amount is None:
        task["status"] = {"state": "TASK_STATE_INPUT_REQUIRED",
                          "message": _agent_reply("How much do you want to convert?")}
    else:
        src, dst = codes[0], codes[1]
        result = round(amount * RATES[(src, dst)], 2)
        task["status"] = {"state": "TASK_STATE_COMPLETED"}
        task["artifacts"] = [{
            "artifactId": _next("artifact"),
            "name": "conversion",
            "parts": [{"data": {"from": src, "to": dst, "amount": amount, "result": result},
                       "mediaType": "application/json"}],
        }]
    return {"task": task}


# --- the fake transport: only JSON text crosses it --------------------------

def transport(method: str, url: str, headers: dict, body: str = "") -> str:
    if method == "GET" and url == "https://fx.other-team.example/.well-known/agent-card.json":
        return json.dumps(AGENT_CARD)
    if method == "POST" and url == AGENT_URL:
        if headers.get("A2A-Version") != A2A_VERSION:
            raise ValueError("unsupported A2A-Version")
        req = json.loads(body)
        result = _remote_handle(req["method"], req["params"])
        return json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result})
    raise ValueError(f"404 {method} {url}")


# --- the local side: your agent, acting as an A2A client -------------------

_rpc_id = 0


def rpc(url: str, method: str, params: dict) -> dict:
    global _rpc_id
    _rpc_id += 1
    body = json.dumps({"jsonrpc": "2.0", "id": _rpc_id, "method": method, "params": params})
    raw = transport("POST", url, {"A2A-Version": A2A_VERSION}, body)
    return json.loads(raw)["result"]


def user_message(text: str, task_id: str | None = None) -> dict:
    msg = {"messageId": f"client-msg-{_rpc_id + 1}", "role": "ROLE_USER",
           "parts": [{"text": text}]}
    if task_id:
        msg["taskId"] = task_id
    return msg


def show(task: dict) -> None:
    status = task["status"]
    print(f"   {task['id']}: {status['state']}")
    if "message" in status:
        print(f"   agent says: {status['message']['parts'][0]['text']}")
    for art in task.get("artifacts", []):
        print(f"   artifact '{art['name']}': {json.dumps(art['parts'][0]['data'])}")


def main() -> None:
    print("1. Discover: fetch the Agent Card from the well-known path")
    card = json.loads(transport(
        "GET", "https://fx.other-team.example/.well-known/agent-card.json", {}))
    iface = card["supportedInterfaces"][0]  # the first entry is the preferred one
    print(f"   {card['name']} v{card['version']}: {card['description']}")
    print(f"   skills: {[s['id'] for s in card['skills']]}")
    print(f"   interface: {iface['protocolBinding']} at {iface['url']}")

    print("\n2. SendMessage, but forget the amount")
    task = rpc(iface["url"], "SendMessage",
               {"message": user_message("convert EUR to USD")})["task"]
    show(task)

    print("\n3. Answer on the same taskId, so it continues the task")
    task = rpc(iface["url"], "SendMessage",
               {"message": user_message("250", task_id=task["id"])})["task"]
    show(task)

    print("\n4. GetTask: ask for the state again later")
    again = rpc(iface["url"], "GetTask", {"id": task["id"]})["task"]
    print(f"   {again['id']} is still {again['status']['state']}, "
          f"{len(again['history'])} client messages in its history")

    print("\n5. A request outside the agent's skills")
    show(rpc(iface["url"], "SendMessage",
             {"message": user_message("convert 10 GBP to JPY")})["task"])

    print(
        "\nEverything the client knew came from the card and the replies. It never\n"
        "saw RATES or the remote code. That is the case A2A is for. If you own both\n"
        "agents and they share a process, §7's Subagent does this in one function\n"
        "call, with none of the discovery, ids, or task states. Use that instead."
    )


if __name__ == "__main__":
    main()
