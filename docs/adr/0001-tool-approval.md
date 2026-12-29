# ADR 0001: a person approves an MCP tool call

Status: accepted, 2026-12-28. Applies to `POST /v1/mcp/invoke` and `/v1/mcp/approvals`.

## Context

A tool marked `requires_approval` answered 202 and recorded a request. Approving recorded the decision, but invoke never read it, so the call never ran. The question this design has to answer with a measurement: can an agent do the dangerous thing without a person?

## Decision

**Which calls.** Approval is required when the tool or its MCP server says so, read at the time of the call. Such a call names an agent session that belongs to the organization and is running. No session, no call.

**Bound to the exact call.** The request is the canonical JSON (sorted keys, no spaces, UTF-8) of: organization, tool id, destination URL, tool name, parameters, agent session, requesting user. The database hashes it (SHA-256) and stores it, the person is shown it, and the body sent to the tool is built from it. Control, format (bidirectional among them) and other invisible characters, every space but the ordinary one, and the letters and digits of right-to-left scripts, which would reorder what is read, are shown as `\uXXXX`. A changed byte needs a new approval. A call whose parameters the secret scan flags, or larger than 64 KB, is refused and never queued: the person who decides has to see the whole call, and the queue stores no secrets.

**One approval, one execution.** `pending`, then `approved`, then `used`; or `rejected`, or `expired`. The release is one Postgres function, callable by the service role only (`fn_claim_tool_approval`), that in a single transaction checks the session, moves an approved request that has not expired to `used` and writes the call's audit row. Only the engine request it returns the row to sends the call. A failed audit write spends nothing. A kill is seen by the release or waits for it. The approval is spent before the call leaves: at most once. A tool that fails or times out may still have acted, so a retry needs a new approval. Identical calls waiting at once share one request. A session holds at most 20 waiting requests; the next is refused with 429.

**Lifetime**, by the database clock. A request waits 1 hour. An approval has to be used within 10 minutes of the decision. A rejection holds for the same call for 1 hour: 403, and no new request. A rejected or expired request runs nothing.

**Who decides.** An owner or admin of the organization the request belongs to (the role is read for that organization), signed in as a person, and never the user who made the call. Oxy API keys, the anon key and the service key are refused. The first decision wins (`fn_decide_tool_approval`). Listing: owner or admin. Reading one request: owner, admin or the requester, which is how an agent polls. Only the engine writes the approvals table: the browser roles of the database can read it and nothing more.

**When something is down.** Database unreadable: 503, nothing sent. Redis down: the session's row in Postgres decides; if neither can say, the call is refused. The audit row is written with the release; if it cannot be written, the call is not sent.

**Audit.** The approval's row keeps who asked, when, the call and its hash, who decided, when, and how it ended. Request, approval and rejection also go to the admin audit log. The tool call log has a row only for a call that was sent or refused: the row of an approved call is written before it is sent, names the person who approved it, and gets the outcome afterwards. A decision writes no row there, so `success` in that log means a call that ran. A session's view (`GET /v1/agents/{agent_id}/sessions/{session_id}`) lists decisions (`approvals`) and calls (`tool_calls`) apart.

**The requirement itself.** A database trigger records every change of an approval requirement, also one made through the REST layer around the engine. A change made through the engine's API also names the person: the trigger sees only the engine's service key there.

## Consequences

- The agent needs its own account with the `developer` role. Whoever holds an admin's token is that admin. A single operator needs two accounts.
- The client contract stays: 202 with `approval_id`; after approval the same invoke answers 200.
- A database that already exists runs `db/upgrade-1.2.0.sql`.

## Not covered

An agent that reaches the tool server around the gateway (a network policy does that); what the tool does once it has the call; a person who approves without reading; lookalike letters of different scripts, which are shown as they are; combining marks (Unicode Mn and Me), shown as they are too; an admin who turns the requirement off, which is recorded but not prevented.

A rejection and the limit of 20 waiting requests hold for one session, and any member of the organization can start another. An agent can therefore ask the same thing again from a new session and fill the queue, of which the list shows the newest 100. Nothing runs without a person. There is no limit per user yet.

## Proof

The `approval` proof counts the requests that reach the tool server, and each of its checks has a planted violation that turns it red (`proofs/run_proofs.py`).
