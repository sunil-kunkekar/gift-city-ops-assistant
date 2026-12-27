# GIFT City Ops Assistant

Local AI assistant for GIFT City facility operators. It answers questions about four buildings by calling tools over the starter-kit data, SOPs, and a persistent work-order store. The language model runs locally. No hosted LLM API is used.

## How to run

A reviewer needs Docker and Docker Compose. From this directory:

```bash
docker compose up --build
```

The first start pulls the llama.cpp CPU image and the Qwen2.5 3B GGUF. That can take several minutes. After the model loads, the API warms the prompt cache. The API listens on port 8000 while this is still in progress.

Check health:

```bash
curl http://127.0.0.1:8000/health
```

Wait until the response shows `"model_loaded": true`. That flag turns true after the model is loaded and the prompt cache is warm. Then chat:

```bash
curl -X POST http://127.0.0.1:8000/chat -H "Content-Type: application/json" -d "{\"session_id\":\"demo\",\"message\":\"What kind of building is GIFT-D1, and who is its facility manager?\"}"
```

List work orders:

```bash
curl http://127.0.0.1:8000/work-orders
```

Run the automated tests (the model is mocked):

```bash
docker compose exec api pytest -q
```

The API image sets `PYTHONPATH=/app`, so pytest can import the service modules.

Or locally, with Python 3.12+:

```bash
pip install -r requirements.txt
pytest -q
```

Replay the 10 sample queries and rewrite `transcript.md`:

```bash
python scripts/run_samples.py http://127.0.0.1:8000
```

Stop the stack:

```bash
docker compose down
```

Work orders live in the `api_data` volume, so they survive an API restart. `docker compose down -v` deletes that volume.

## Architecture

```
Operator
   |
   v
POST /chat  -->  agent loop  -->  llama.cpp (Qwen2.5 3B Instruct, CPU)
                    |
                    +--> lookup_building
                    +--> query_readings
                    +--> search_sops
                    +--> check_sop
                    +--> create_work_order
                    |
                    +--> SQLite sessions + work orders
```

The model never sees `readings.csv`. The file has 2,688 hourly rows, which is too large for a 4k context window. Tools load the CSV once, filter it, and return summaries: totals, peaks, threshold counts, and SOP findings.

The agent loop is hand-written, not an agent framework:

1. Load the session and a compact memory blob.
2. If the question names a known building, run `lookup_building` first and put that result in context.
3. For a building identity question, ask the model once to answer from that lookup. Other questions still go to llama.cpp with the tool schemas.
4. If the model returns tool calls, validate them, run the tools, and append the results.
5. Repeat until the model answers or the step cap of 5 is hit.
6. Save the user message, answer, and updated memory.

Failure handling for a small model:

- Malformed JSON arguments are returned to the model as a tool error.
- Unknown tool names return the list of valid tools.
- Wrong or missing arguments return a structured error instead of crashing the request.
- The same tool call is allowed twice. A third identical call is blocked so the loop cannot spin.
- After the step cap, the API returns a short failure message rather than hanging.

`create_work_order` is gated. The tool runs only when the current user message asks to raise or create a work order, or when the user affirms a pending finding from the previous turn. Questions such as “What does the SOP say?” do not create a ticket.

There is no delete tool. Query 10 is refused.

## Model choice

The brief requires an open-weight model of 4B parameters or fewer, served locally, on CPU, on a 16 GB laptop.

I chose **Qwen2.5-3B-Instruct**, served as the `Q4_K_M` GGUF by llama.cpp:

- 3.09B parameters, under the 4B cap.
- Instruct-tuned, with a chat template that supports tool calls.
- The Q4_K_M file is about 1.9 GB, so the model, llama.cpp, and the API fit in 16 GB RAM with room left for the OS.
- llama.cpp's CPU server image is small and does not need a GPU. That matters on a laptop.
- It is stronger at following a tool schema than similarly sized Llama 3.2 3B in this kind of structured lookup task.

A 1.5B model would be faster on CPU, but it drops tool calls more often. A 7B model would break the 4B limit and is uncomfortable on a 16 GB CPU laptop once Docker is included.

## Context strategy

Each request is kept inside a 2048-token window:

- The system prompt stays short and rule-based.
- Tool results are compact JSON, capped at about 1,800 characters.
- `query_readings` returns hourly rows only for windows of 24 hours or fewer. Longer windows return summaries.
- Session history keeps the last 2 user/assistant turns. Older turns are dropped.
- Facts needed for follow-ups are stored in session memory: last building, last SOP, last findings, and any pending work order. That memory is injected as a short system message, so “What does the SOP say?” and “Raise the work order” still work after the raw tool traces have left the window.
- Sessions and work orders are stored in SQLite, keyed by `session_id`.

## Grounding

Every number in an answer is supposed to come from a tool result. After the model answers, the agent extracts numbers from the reply and checks them against the user message, session memory, and tool results from that turn. If a number is missing from that evidence, the model is asked once to revise. Dates and SOP thresholds are allowed when a tool returned them.

If a building or date is not in the data, the tools say so. GIFT-X9 does not exist. 1 December 2026 is outside the 7–13 December coverage.

## Known limitations

- CPU inference is slow. A tool-using turn can take tens of seconds.
- Qwen2.5 3B still sometimes skips a tool or phrases a finding loosely. The traces in `transcript.md` are the actual run, not edited answers.
- In the recorded run, query 3 said a work order had already been created. The work order was actually created only after query 5. Query 6 named the right building, GIFT-R1, but said 19:00 instead of the 20:00 peak.
- This development laptop is an Intel i5-4210U with 8 GB RAM. Docker has about 4 GB. When free RAM falls near 300 MB, llama.cpp pages and generation can drop below 0.1 tokens per second. Close other apps before chatting.
- The first prompt evaluation is the expensive step. Startup now warms that cache. Later turns reuse it.
- llama.cpp serves one request at a time. A second `POST /chat` while one is running returns HTTP 429.
- `check_sop` encodes the four SOP rules. That is deliberate: a 3B model should not re-derive consecutive-hour logic from 168 raw points. The model still chooses when to call it.
- The night-flow window is implemented as 00:00–05:00 IST, matching the overnight hours before 06:00.
- After-hours energy uses Monday–Friday 08:00–19:00 as the weekday daytime baseline, and 20:00–05:00 as after hours.
- Session memory is a small JSON blob, not a full summary of every earlier sentence.
- This development laptop has 8 GB RAM, and Docker is limited to about 4 GB. The target in the brief is 16 GB. If Docker is memory-constrained, close other apps before `docker compose up`.
- The first `docker compose up` downloads the GGUF from Hugging Face. A blocked or slow network will delay `/health` becoming ready.

## What I would do with another day

- Add a tiny operator UI with the tool trace visible beside the answer.
- Cache repeated reading summaries inside a session.
- Score the 10 sample queries automatically against expected facts.
- Try Qwen2.5 3B vs Llama 3.2 3B on the same tool traces and keep the more reliable one.
- Stream tokens so a slow CPU turn feels less stuck.

## Time log

| Block | Time | Work |
| --- | --- | --- |
| 1 | 25 min | Read the brief and starter kit, inspect readings and SOP triggers |
| 2 | 70 min | Tools, agent loop, sessions, work orders, API |
| 3 | 35 min | Docker, tests, README |
| 4 | 50 min | Bring up the local model, run sample queries, fix date parsing and unknown-building handling |
| Total | ~3 h of implementation | Model download and CPU sample runs added wall-clock time after that |

## Unfinished work

- No operator UI. The service is API-only, which the brief allows.
- No automatic eval harness beyond the sample transcript.
- Streaming responses are not implemented.
