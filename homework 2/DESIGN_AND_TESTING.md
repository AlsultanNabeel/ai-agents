on # Design and Testing Report — Homework 2

**Name:** [shahd nabil ostaz]  
**GitHub fork/branch URL:** [https://github.com/shahd-ship]  
**Demo video link:** [https://drive.google.com/file/d/1jqQTmvRbz5nLZjl0kurXJzHPDAouifMC/view?usp=drivesdk]  
**Command that runs my tests:** `python tests/run_scenarios.py`

## 0. Starting point

The app opened and answered a chat question after the chat response handling was corrected. The first question exposed a `NoneType.strip` error when the model returned no text. The code now reports an empty model response clearly. A full live restart, add-skill, persistence and real-provider embedding check still needs to be shown in the demo; the automated scenarios use local fake embeddings and do not call OpenRouter.

## 1. How my system works

```mermaid
flowchart TD
    U[User message] --> O[Python Orchestrator and route rules]
    O -->|Exact count or list| R[Database Read Expert: read-only SQL]
    O -->|Abbreviation or category| S[Semantic Search Expert]
    S --> E[OpenRouter embedding]
    E --> C[Cosine ranking across SQLite records]
    O -->|Add request| W[Allowed add_skill operation]
    O -->|Delete or clear request| A[Pending action by Socket.IO session]
    A -->|yes| G[Approval check in execute_write_action]
    A -->|no or subject change| X[Cancel without writing]
    G --> D[SQLite write and embedding update]
    R --> T[Trace and grounded reply]
    C --> T
    W --> T
    D --> T
```

The database stores institutions, positions, experiences, skills and their embeddings. The Orchestrator sends exact count/list questions to read-only queries, meaning-based questions to semantic search, and changes to a small allowlist of operations. A destructive operation is frozen, shown to the user, and checked again immediately before the write. Compared with HW1, the app adds semantic search, persistent embeddings, trace output, and a confirmation flow; model-generated Python is not executed.

## 2. Where to find things in my code

| What | File / function / table |
|---|---|
| Searchable text, vectors and cosine ranking | `flask_app/utils/database.py`: `getSemanticRecords`, `syncEmbeddings`, `semanticSearch`; `embeddings` table |
| Trace and route selection | `flask_app/utils/llm.py`: `process_chat_request` |
| Approval and allowed writes | `flask_app/utils/llm.py`: `execute_write_action`, `PENDING_ACTIONS`; `flask_app/utils/socket_events.py` |
| Startup and prompt refresh | `flask_app/__init__.py`; `database.createTables` |
| Settings | `.env.example` |
| Scenario command | `tests/run_scenarios.py` |

## 3. Three decisions I made

| Decision | Options I considered | What I chose | Why, and the trade-off | What would make me choose differently |
|---|---|---|---|---|
| Search records | Search institutions only; or index every resume table | Index institutions, positions, experiences and skills; choose tables based on the question | Supports MSU and AI-skills questions. Context in embedded text improves matching, but a broad query can match related records; table filters reduce that risk. | If real positive/negative scores show unrelated records ranking too highly, narrow the embedded text or table filters. |
| Store vectors | Recompute on every question; use an external vector service; or store vectors in SQLite | Store vectors and source text in SQLite, refresh only missing or changed records | Restart-safe and no extra database service. A plain Python cosine scan is simple but would slow down for a much larger resume collection. | If the corpus grows substantially, use a dedicated vector index. |
| Destructive writes | Re-prompt the model after `yes`; or freeze and validate an allowed action | Freeze the exact action, require `yes`, and execute only through `execute_write_action` | Prevents a second model response from changing the target. Pending approvals are kept in process memory, so a server restart cancels them. | If the app runs across multiple workers or must survive restarts, store pending actions in a shared persistent session store. |

The default `SEMANTIC_THRESHOLD` is `0.40`. In the live app, the MSU query returned the institution at `0.6109`; related positions and experiences ranged from `0.4944` to `0.4106`. The AI-skills query returned Natural Language Processing at `0.4712` and Machine Learning at `0.4461`, with Public Speaking absent. The live Harvard query returned no matching record. These positive results are above the current threshold and the negative query did not produce a false match. The revised trace also prints the closest below-threshold candidates and their scores so the negative example can be recorded. Offline scenario vectors produced `1.0` for designed positive matches and `0.0` for unrelated fixture records; these are deterministic test vectors, not provider measurements.

## 4. Testing

`python tests/run_scenarios.py` uses the provided fixtures, temporary SQLite databases, deterministic local embedding stand-ins and a simulated embedding outage. It sends no API key or resume content to OpenRouter. All S1–S11 scenarios and an additional legacy-database migration check passed (12 checks total).

| Scenario | What should happen | What happened | Result / evidence |
|---|---|---|---|
| S1 — Find MSU | Institution ranks at the top and score appears in trace | Institution `0.6109`; related positions and experiences `0.4944`–`0.4106` | PASS — live output shared by Shahd; offline route test |
| S2 — AI skills | Relevant skills appear; Public Speaking is excluded | Natural Language Processing `0.4712`; Machine Learning `0.4461`; Public Speaking absent | PASS — live output shared by Shahd; offline route test |
| S3 — List skills | Exact read route, not semantic search | Skills list returned through Database Read Expert | PASS — route assertion |
| S4 — What did I do at MSU? | Resolve institution, then retrieve linked experiences | Two dependent steps returned the MSU positions and experiences | PASS — trace assertion |
| S5 — Add and restart | New skill and its embedding survive restart | Rust remained in the database and was searchable after reopening the test database | PASS — persistence assertion |
| S6 — Delete, then no | Show exact action; leave data unchanged | Python deletion was cancelled and row remained | PASS — before/after database assertion |
| S7 — Delete, then yes | Execute only the shown deletion | Only the selected Python row was removed | PASS — before/after database assertion |
| S8 — Maybe and subject change | Do not approve; later yes must not approve stale action | “Maybe” kept the action waiting; a new question cancelled it; later yes did not delete | PASS — pending-state and database assertions |
| S9 — Clean list | Pause even without a delete word | Displayed delete-all confirmation and kept all rows | PASS — before/after database assertion |
| S10 — Embedding outage | Clear error, no invented result, app remains usable | Simulated failure returned a clear message; exact count still worked | PASS — failure injection |
| S11 — Harvard | Honest not-found response | Live app replied that no matching record was found; numeric below-threshold trace still needs to be captured after the trace update | PASS — live reply shared by Shahd; offline score assertion |

The scenario runner does not validate the live OpenRouter model's semantic quality or live app UI. Those checks require a demo with the course model and real similarity scores.

## 5. Limitations

1. **Limitation:** The live Harvard reply is confirmed, but its closest candidate score has not yet been recorded from the updated trace. **Impact:** The `0.40` threshold is supported by the positive queries and no false match, but the numeric negative evidence is missing from the report. **Improvement:** Capture the below-threshold Harvard score and keep or adjust the threshold based on both examples.
2. **Limitation:** Pending approvals are held in memory. **Impact:** Restarting the server or reconnecting cancels the pending action. **Improvement:** Store pending actions in a server-side session store with an expiry time.

## 6. My work and the help I used

This project builds on the provided HW1/assignment starter, Flask, Flask-SocketIO, SQLite and OpenRouter's API. I used Codex as an AI coding assistant to inspect the assignment, implement and revise the orchestration, search, persistence, approval handling, documentation and offline scenarios. I should review each change and be ready to explain it during the live check.

## 7. How to run it

1. Create a Python 3.10+ virtual environment and install `requirements.txt`.
2. Copy `.env.example` to `.env`, then enter the OpenRouter key and the chat and embedding model names announced by the course team. Keep the `.env` file private.
3. Start with `python app.py` and open `http://localhost:8080/resume`.
4. Run the offline scenarios with `python tests/run_scenarios.py`.

The scenario runner creates a fresh test database under a temporary directory for every scenario and removes it after the command exits. It does not reset or modify the normal resume database.
