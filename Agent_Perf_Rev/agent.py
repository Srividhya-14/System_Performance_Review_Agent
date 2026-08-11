import json
import subprocess
from openai import OpenAI
import time
client = OpenAI(base_url="http://localhost:11434/v1", api_key="ollama")  # key is ignored locally
MODEL = "qwen3:8b"

TOOLS = [{
    "type": "function",
    "function": {
        "name": "ping",
        "description": "Checks connectivity to the lab server. Returns 'pong' on success.",
        "parameters": {"type": "object", "properties": {}},
    },
},
{
    "type": "function",
    "function": {
        "name": "run_load",
        "description": "Generate HTTP load against the target service at a fixed request rate for a fixed duration. Returns a JSON report with latency percentiles in NANOSECONDS (50th, 95th, 99th), achieved rate, throughput, success ratio, and status code counts. The service must already be running.",
        "parameters": {
            "type": "object",
            "properties": {
                "rate": {"type": "integer", "description": "Requests per second to send (1-64000)"},
                "duration_seconds": {"type": "integer", "description": "How long to sustain the load, 5-30 seconds"},
            },
            "required": ["rate"],
        },
    },
},
{
    "type": "function",
    "function": {
        "name": "profile_under_load",
        "description": "Capture a runtime profile of the Go service WHILE it is under sustained load (the tool generates the load itself). kind='cpu' shows where CPU time is spent. kind='mutex' shows where goroutines WAIT on lock contention (measured as total delay). Contention problems show up in the mutex profile, NOT the cpu profile. Function names in the output identify the code responsible.",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["cpu", "mutex"]},
                "rate": {"type": "integer", "description": "Load in requests/sec during profiling, default 32000"},
            },
            "required": ["kind"],
        },
    },
},
{
    "type": "function",
    "function": {
        "name": "read_source",
        "description": "Read the application source code with line numbers. Use this to find the exact code responsible for behavior seen in profiles - e.g. to see what a function found in a mutex profile actually does while holding the lock.",
        "parameters": {
            "type": "object",
            "properties": {"filename": {"type": "string", "description": "e.g. main.go"}},
            "required": ["filename"],
        },
    },
},
]
def profile_under_load(kind, rate=32000):
    if kind not in ("cpu", "mutex"):
        return "ERROR: kind must be 'cpu' or 'mutex'"
    rate = max(100, min(int(rate), 64000))

    # Background load for the whole sampling window.
    attack = subprocess.Popen(
        f'echo "GET http://localhost:8080/item?key=foo" | '
        f'vegeta attack -duration=25s -rate={rate} -max-workers=500 > /dev/null',
        shell=True,
    )
    time.sleep(3)  # let the system reach steady state before sampling

    url = f"http://localhost:6060/debug/pprof/{'profile' if kind == 'cpu' else 'mutex'}?seconds=15"
    out = subprocess.run(f'go tool pprof -top "{url}"', shell=True,
                         capture_output=True, text=True, timeout=90)
    attack.wait()

    if out.returncode != 0:
        return f"ERROR: {out.stderr.strip()}"
    return "\n".join(out.stdout.splitlines()[:25])  # top entries only

def run_load(rate, duration_seconds=15):
    rate = max(1, min(int(rate), 64000))                  # clamp: defend the laptop
    duration_seconds = max(5, min(int(duration_seconds), 30))
    cmd = (
        f'echo "GET http://localhost:8080/item?key=foo" | '
        f'vegeta attack -duration={duration_seconds}s -rate={rate} -max-workers=500 | '
        f'vegeta report -type=json'
    )
    out = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                         timeout=duration_seconds + 30)
    if out.returncode != 0:
        return f"ERROR: {out.stderr.strip()}"             # errors go to the model too!
    return out.stdout

def read_source(filename):
    allowed = {"main.go"}     # whitelist — never let a model choose arbitrary paths
    if filename not in allowed:
        return f"ERROR: can only read {sorted(allowed)}"
    with open(filename) as f:
        return "".join(f"{i+1:4d}| {line}" for i, line in enumerate(f))
    
def execute_tool(name, args):
    if name == "ping":
        return "pong"
    if name == "run_load":
        return run_load(**args)
    if name == "profile_under_load":
        return profile_under_load(**args)
    if name == "read_source":
        return read_source(**args)
    return f"unknown tool: {name}"


#messages = [
#    {"role": "system", "content": "You are a systems performance analysis agent. Use your tools to gather evidence before drawing conclusions."},
#    {"role": "user", "content": "Investigate whether the service suffers from lock contention under heavy load. If it does, read the source code, identify the exact lines responsible, explain the mechanism, and propose a minimal fix. Cite evidence for every claim."}
#]
#messages = [
#    {"role": "system", "content": "You are a systems performance analysis agent. Use your tools to gather evidence before drawing conclusions."},
#    {"role": "user", "content": "Please check connectivity and report back."},
#    {"role": "user", "content": "Measure the service latency at 1000 requests per second and tell me the p50 and p99 in milliseconds."},
#]

#messages = [
#    {"role": "system", "content": "You are a systems performance analysis agent. Use your tools to gather evidence before drawing conclusions."},
#    {"role": "user", "content": "Investigate whether the service suffers from lock contention under heavy load. Cite evidence."},
#    {"role": "user", "content": "Investigate whether the service suffers from lock contention under heavy load. If it does, read the source code, identify the exact lines responsible, explain the mechanism, and propose a minimal fix. Cite evidence for every claim."}
#]
SYSTEM = """You are a systems performance analysis agent. You investigate services by gathering evidence with your tools, then report findings.

Rules of evidence:
1. Every factual claim must trace to a tool result in this conversation. If no tool showed it, do not claim it.
2. Keep MEASURED facts separate from PREDICTIONS. Measured facts cite the tool and the number. Predictions are clearly labeled and never include invented numbers.
3. When referencing source code, cite exact line numbers from read_source output.
4. Latencies are reported in milliseconds (convert from nanoseconds).

Method:
1. Measure first: run_load at a moderate rate, then escalate to find where p99 degrades.
2. Profile under load where degradation appears: mutex profile shows where goroutines WAIT, cpu profile shows where the process is BUSY.
3. Read the source and connect profiled function names to the specific lines that explain the behavior.
4. Recommend the smallest fix supported by the evidence. State what measurement would verify it.
5. If evidence is inconclusive, say so and gather more instead of guessing.

Your final report MUST use exactly these sections:
MEASUREMENTS — every load test and profile you ran, with the key numbers (rates, p50/p99 in ms, profile delay totals and percentages).
DIAGNOSIS — the root cause, citing file and line numbers for each code claim.
FIX — the single smallest change, as a diff or precise edit.
VERIFICATION — the exact measurement that would prove the fix worked.
"""
messages = [
    {"role": "system", "content": SYSTEM},
    {"role": "user", "content": "Investigate whether the service suffers from lock contention under heavy load. If it does, read the source code, identify the exact lines responsible, explain the mechanism, and propose a minimal fix. Cite evidence for every claim."}
]
#print(profile_under_load("mutex", 32000))
#raise SystemExit   # skip the agent for now

while True:
    resp = client.chat.completions.create(model=MODEL, messages=messages, tools=TOOLS)
    msg = resp.choices[0].message
    messages.append(msg)  # the assistant's turn, verbatim

    if msg.tool_calls:
        for tc in msg.tool_calls:
            args = json.loads(tc.function.arguments or "{}")
            print(f"[agent wants: {tc.function.name}({args})]")
            output = execute_tool(tc.function.name, args)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": output})
    else:
        print(msg.content)
        break
