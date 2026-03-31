# DESIGN.md - System Architecture

## Overview

IIIS OnCall Agent is an AI-powered automated incident response system designed to handle infrastructure tickets for the IIIS AI platform. The system combines a web-based ticketing interface with an intelligent agent that can diagnose and repair common infrastructure issues automatically.

## Design Goals

1. **Automation-first**: Reduce manual intervention for common infrastructure issues
2. **Real-time transparency**: Users see agent diagnostics in real-time via SSE
3. **Safety**: Strict tool permissions, repair limits, and escalation mechanisms
4. **Scalability**: Async queue-based architecture handles concurrent tickets
5. **Auditability**: Full event logs for every diagnostic step

## System Components

### 1. Web Frontend (Static HTML/JS)

**Location**: `static/`

Three main pages:
- **`index.html`**: User ticket submission form with SSO login
  - Keycloak PKCE authentication flow
  - Ticket category selection (litellm, model_error, cluster, deployment, other)
  - Real-time SSE stream showing agent diagnostics
  - Queue position indicator

- **`admin.html`**: Administrator dashboard
  - All tickets view with filtering by status
  - System statistics (resolution rate, avg time, category breakdown)
  - Full event logs for each ticket

- **`callback.html`**: OAuth PKCE redirect handler
  - Exchanges authorization code for access token
  - Stores JWT in localStorage
  - Redirects to main page

**Tech stack**: Vanilla JavaScript, Server-Sent Events (EventSource API), Bootstrap CSS

### 2. API Layer (FastAPI)

**Location**: `app.py`

#### Authentication

Two authentication methods:
1. **Keycloak JWT** (primary):
   - Fetches JWKS from `https://sso.iiis.co:9443/realms/iiis/protocol/openid-connect/certs`
   - Verifies RS256 signatures
   - Caches public keys for 1 hour
   - Extracts user email from `email` claim

2. **Legacy session tokens** (fallback for admin):
   - Simple password-based `/api/login` endpoint
   - In-memory session store (ephemeral)

#### API Endpoints

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/tickets` | POST | User/Admin | Create ticket (with duplicate detection) |
| `/api/tickets/{id}/stream` | GET | User/Admin | SSE stream of agent events |
| `/api/tickets/{id}/queue` | GET | User/Admin | Get queue position |
| `/api/my/tickets` | GET | User/Admin | User's ticket history |
| `/api/my/tickets/{id}` | GET | Owner/Admin | Ticket detail (access control) |
| `/api/admin/tickets` | GET | Admin | List all tickets |
| `/api/admin/tickets/{id}` | GET | Admin | Admin ticket detail |
| `/api/admin/stats` | GET | Admin | System statistics |
| `/api/sso/config` | GET | Public | Frontend SSO config |
| `/api/login` | POST | Public | Legacy admin login |
| `/api/health` | GET | Public | Health check |

#### Duplicate Detection

When a ticket is created:
1. Query last 10 minutes of tickets in the same category
2. Use Claude Sonnet 4 to semantically compare new ticket with candidates
3. If duplicate, mark as `status=duplicate` and link to original via `duplicate_of` field
4. Return immediately without queueing for agent processing

**Prompt structure**: Agent receives new ticket title/description + candidate list, returns original ticket ID or 0.

### 3. Agent Worker

**Location**: `agent.py`

#### Architecture

```
┌────────────────────────────────────────┐
│       asyncio.Queue (ticket_queue)     │
│                                        │
│  ┌───────────┐  ┌───────────┐        │
│  │ Ticket 42 │→ │ Ticket 43 │→ ...   │
│  └───────────┘  └───────────┘        │
└────────────────┬───────────────────────┘
                 │
                 ▼
         agent_worker()
         (background task)
                 │
                 ▼
         agent.handle_ticket()
                 │
                 ▼
    ┌────────────────────────────┐
    │   Claude Sonnet 4 API      │
    │   (Anthropic tool use)     │
    └────────────────────────────┘
                 │
                 ▼
    Tool calls → execute_tool()
                 │
                 ▼
    ┌─────────────────────────────┐
    │ Diagnostic/Repair Functions │
    │ (tools.py)                  │
    └─────────────────────────────┘
```

#### Agent Loop

```python
messages = [{"role": "user", "content": ticket_description}]
repair_count = 0

for iteration in range(MAX_ITERATIONS):
    response = anthropic.messages.create(
        model="claude-sonnet-4-20250514",
        system=SYSTEM_PROMPT,
        messages=messages,
        tools=TOOL_DEFINITIONS
    )
    
    if response.stop_reason == "tool_use":
        # Execute tools, accumulate results
        tool_results = []
        for tool_block in response.content:
            result = await execute_tool(tool_block.name, tool_block.input)
            tool_results.append(result)
            
            # Track repair operations
            if tool_block.name in REPAIR_TOOLS:
                repair_count += 1
                if repair_count > 3:
                    escalate("超过最大修复次数")
                    return
        
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": tool_results})
    
    elif response.stop_reason == "end_turn":
        final_text = extract_text(response.content)
        verdict = parse_verdict(final_text)  # [RESOLVED] or [ESCALATED]
        update_ticket(verdict, final_text)
        return
```

#### System Prompt

The agent receives a comprehensive system prompt (`SYSTEM_PROMPT` in `agent.py`) containing:
- Role definition: "你是 IIIS AI 平台的基础设施 oncall agent"
- Rules: Diagnosis-first, Chinese responses, verify fixes, max 3 repairs, no guessing
- Infrastructure architecture:
  - LiteLLM Router topology (K8s deployment, API routing rules)
  - AWS Japan proxy details (ports, services, certificates)
  - K8s cluster info (contexts, namespaces, Harbor registry)
  - Network topology (RTT measurements, bandwidth limits)
- Playbooks: Step-by-step diagnostic flows for common issues
- Response format: Must end with `[RESOLVED]` or `[ESCALATED]`

#### Safety Mechanisms

1. **Repair limit**: Maximum 3 repair tool calls per ticket
2. **Tool restrictions**:
   - Namespace allowlist: `weixu`, `gpu-operator`, `kube-system`
   - Service name regex validation
   - No arbitrary command execution (only predefined tools)
3. **Timeout**:
   - Per-tool timeout: 30s (configurable)
   - Per-ticket timeout: 300s (5 minutes)
4. **Escalation**: Any error or uncertainty triggers `[ESCALATED]` status

### 4. Tool Execution Layer

**Location**: `tools.py`

#### Tool Categories

**Diagnostic (Read-only)**:
- `check_litellm_health`: HTTP GET to `/health` and `/v1/models`
- `check_litellm_models`: List models from LiteLLM router
- `test_model_call`: Attempt a real API call to test a model
- `check_proxy_health`: Check AWS proxy service status
- `check_proxy_logs`: Retrieve systemd logs via SSH
- `check_proxy_token_status`: Query Codex token pool status
- `check_proxy_cert`: Parse and verify SSL certificate expiration
- `check_k8s_pods`: kubectl get pods (filtered by namespace)
- `check_k8s_pod_logs`: kubectl logs (with tail limit)
- `describe_k8s_pod`: kubectl describe pod
- `check_k8s_nodes`: kubectl get nodes (status, GPU info)
- `check_gpu_status`: GPU allocation across cluster
- `run_kubectl_readonly`: Generic kubectl for GET operations only

**Repair (Automated actions)**:
- `restart_proxy_service`: SSH to AWS → `sudo systemctl restart {api-proxy|codex-proxy}`
- `restart_litellm`: kubectl rollout restart deployment/litellm
- `restart_model_pod`: kubectl delete pod (by name)

#### Tool Definition Schema

Each tool is defined as an Anthropic tool schema:

```python
{
    "name": "check_litellm_health",
    "description": "Check LiteLLM router health (/health and /v1/models endpoints). Use this first when diagnosing LiteLLM issues.",
    "input_schema": {
        "type": "object",
        "properties": {},
        "required": []
    }
}
```

#### Execution Flow

```python
async def execute_tool(name: str, input: dict) -> dict:
    """Dispatcher for all tool calls"""
    if name == "check_litellm_health":
        return await check_litellm_health()
    elif name == "restart_proxy_service":
        validate_input(input)  # Ensure only allowed services
        return await restart_proxy_service(input["service"])
    # ... etc
    else:
        raise ToolExecutionError(f"Unknown tool: {name}")
```

### 5. SSH Manager

**Location**: `ssh_manager.py`

Simplified wrapper for local command execution:

- **kubectl**: Assumes autossh tunnel is active (`autossh-k8s-tunnel.service`)
  - Tunnel: `ssh -L 6443:localhost:6443 jump_host`
  - Context: `weixu-k8s.iiis` configured to use `localhost:6443`
  
- **Direct SSH**: For AWS proxy operations
  - Target: `ec2-user@13.208.212.186`
  - Key: `/home/ec2-user/.ssh/iiis_ai`

No persistent connections maintained (stateless execution per call).

### 6. Database Layer

**Location**: `database.py`

#### Schema

**`tickets` table**:
```sql
CREATE TABLE tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    user_email TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    resolved_at DATETIME,
    result TEXT,
    duplicate_of INTEGER,
    email_sent INTEGER DEFAULT 0
)
```

**`ticket_events` table**:
```sql
CREATE TABLE ticket_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL,
    actor TEXT NOT NULL,  -- 'user', 'agent', 'system'
    type TEXT NOT NULL,   -- 'created', 'diagnosis', 'action', 'result', 'escalate'
    content TEXT NOT NULL,
    metadata TEXT,        -- JSON blob for tool call details
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (ticket_id) REFERENCES tickets(id)
)
```

#### Key Operations

- `create_ticket()`: Insert new ticket + initial event
- `get_ticket()`: Fetch by ID
- `update_ticket_status()`: Change status (open → investigating → resolved/escalated)
- `add_event()`: Append diagnostic event (logged for audit)
- `get_events()`: Retrieve full history for SSE stream
- `find_recent_candidates()`: Query for duplicate detection
- `mark_duplicate()`: Set `status=duplicate, duplicate_of=X`
- `get_queue_position()`: Count open tickets created before this one
- `get_stats()`: Admin dashboard statistics

**Concurrency**: SQLite with WAL mode + 5s busy timeout

## Data Flow

### Ticket Lifecycle

```
1. User submits ticket
   └→ POST /api/tickets
       ├→ find_recent_candidates() [DB]
       ├→ check_duplicate_with_llm() [Claude API]
       │   └→ If duplicate:
       │       ├→ mark_duplicate()
       │       └→ return immediately (no queue)
       └→ If not duplicate:
           ├→ create_ticket() [DB]
           ├→ send_confirmation_email() [SMTP, background]
           └→ ticket_queue.put(ticket_id)

2. Agent worker picks up ticket
   └→ agent.handle_ticket(ticket_id)
       ├→ update_ticket_status("investigating")
       ├→ add_event("开始自动诊断...")
       └→ Agent loop:
           ├→ Claude API call with tools
           ├→ execute_tool() for each tool_use block
           ├→ add_event() for each tool result
           ├→ Broadcast SSE to connected clients
           └→ Repeat until [RESOLVED] or [ESCALATED]

3. Completion
   └→ update_ticket_status(verdict, result_text)
       ├→ set resolved_at timestamp
       ├→ send_result_email() [SMTP, background]
       └→ If escalated:
           └→ send_result_email() to admin [SMTP]
```

### SSE Event Stream

```
Client                     Server
  │                          │
  │ GET /tickets/42/stream   │
  ├─────────────────────────→│
  │                          │ 1. Fetch historical events from DB
  │←─────────────────────────┤    data: {type: "history", ...}
  │←─────────────────────────┤    data: {type: "history", ...}
  │                          │
  │                          │ 2. Check if already done
  │                          │    If status=resolved/escalated:
  │←─────────────────────────┤      data: {type: "done", ...}
  │                          │      close stream
  │                          │
  │                          │ 3. Subscribe to live queue
  │                          │    _ticket_streams[42].append(queue)
  │                          │
  │                          │ 4. Agent broadcasts events
  │                          │    _broadcast(42, "tool_call", ...)
  │←─────────────────────────┤    data: {type: "tool_call", ...}
  │←─────────────────────────┤    data: {type: "tool_result", ...}
  │                          │
  │                          │ 5. Final event
  │←─────────────────────────┤    data: {type: "done", status: "resolved"}
  │                          │    close stream
```

## Infrastructure Context

The agent operates in the following environment:

### IIIS LiteLLM Router
- **URL**: `https://router.ai.iiis.co:9443`
- **Deployment**: K8s namespace `weixu`, Deployment `litellm`, 2 replicas
- **Image**: `harbor.ai.iiis.co:9443/xuw/litellm:patched`
- **Key points**:
  - Claude models **must** use `/anthropic/v1/messages` (native format, ~2.8s)
  - DO NOT use `/v1/chat/completions` for Claude (OpenAI format, ~5.6s, 2-5x overhead)
  - Dual code paths: `/app/litellm/` and `/usr/lib/python3.13/site-packages/litellm/`
  - Probes have `timeoutSeconds=1` (can timeout under load)
  - Master key stored in K8s Secret `litellm-secrets`

### AWS Japan Proxy (p0.ai.iiis.co)
- **IP**: 13.208.212.186 (ap-northeast-3, Osaka)
- **Services**:
  - Anthropic proxy: port 9443, `api-proxy.service` (local 8082)
  - Codex/GPT proxy: port 9444, `codex-proxy.service` (local 8089)
- **Certificates**: Let's Encrypt via K8s cert-manager (DNS-01 Cloudflare)
  - Manual sync required: K8s Secret `p0-ai-iiis-co-tls` → `/etc/letsencrypt/live/`
- **Latency**: Japan→Anthropic ~22ms, China→Japan ~130ms

### Kubernetes Cluster
- **Context**: `weixu-k8s.iiis`
- **Scale**: 56 nodes (n02-n57), 434+ GPUs
- **Registry**: `harbor.ai.iiis.co:9443/xuw/`
- **Network**: InfiniBand 200Gb HDR (3x ConnectX HCA per node)

## Security Considerations

1. **Authentication**:
   - All user endpoints require valid Keycloak JWT
   - Admin endpoints check `role=admin` in token claims
   - Session tokens are ephemeral (in-memory only)

2. **Tool Permissions**:
   - Namespace allowlist prevents arbitrary K8s access
   - Service name validation with regex
   - No shell injection (all commands parameterized)

3. **Email**:
   - User email from JWT claims (verified by Keycloak)
   - SMTP credentials in environment variables (not in code)

4. **SSL/TLS**:
   - Application serves HTTPS with Let's Encrypt certs
   - Certificate paths hardcoded (`/etc/letsencrypt/live/p0.ai.iiis.co/`)

5. **Rate Limiting** (not yet implemented):
   - TODO: Rate limit ticket creation per user
   - TODO: Rate limit duplicate detection API calls

## Scalability Notes

### Current Limitations

1. **Single worker**: One asyncio task processes tickets sequentially
   - Pros: Simple, no concurrency issues
   - Cons: Head-of-line blocking (slow ticket delays all subsequent)

2. **In-memory SSE queues**: `_ticket_streams` dict in process memory
   - Not shared across multiple app instances
   - Lost on server restart

3. **SQLite**: Single-file database
   - Sufficient for current load (<100 tickets/day)
   - WAL mode enables concurrent reads

### Scaling Options

**Horizontal scaling** (if needed):
1. Replace SQLite with PostgreSQL
2. Use Redis for SSE pub/sub across instances
3. Deploy multiple FastAPI workers behind load balancer
4. Separate agent workers as independent services (pull from Redis queue)

**Vertical scaling**:
- Current bottleneck: Agent API latency (~3-10s per iteration)
- Agent can handle ~6-20 tickets/hour (depending on complexity)

## Deployment Architecture

```
┌──────────────────────────────────────────────┐
│    AWS EC2 (p0.ai.iiis.co:9445)             │
│                                              │
│  ┌────────────────────────────────────────┐ │
│  │  systemd: oncall-agent.service         │ │
│  │  ExecStart: /path/to/venv/bin/python   │ │
│  │             /path/to/app.py            │ │
│  │  WorkingDirectory: /home/ec2-user/...  │ │
│  └────────────────────────────────────────┘ │
│                                              │
│  ┌────────────────────────────────────────┐ │
│  │  systemd: autossh-k8s-tunnel.service   │ │
│  │  ExecStart: autossh -M 0 -N -L \       │ │
│  │    6443:localhost:6443 jump_host       │ │
│  │  Restart: always                        │ │
│  └────────────────────────────────────────┘ │
│                                              │
│  ┌────────────────────────────────────────┐ │
│  │  systemd: api-proxy.service            │ │
│  │  Node.js proxy for Anthropic API       │ │
│  └────────────────────────────────────────┘ │
│                                              │
│  ┌────────────────────────────────────────┐ │
│  │  systemd: codex-proxy.service          │ │
│  │  Node.js proxy for Codex/GPT API       │ │
│  └────────────────────────────────────────┘ │
└──────────────────────────────────────────────┘
```

## Monitoring & Observability

### Logs

- **Application**: Python logging module → systemd journal
- **Agent diagnostics**: All tool calls logged to `ticket_events` table
- **systemd**: `journalctl -u oncall-agent -f`

### Metrics (TODO)

- Ticket creation rate
- Resolution time distribution
- Agent tool usage statistics
- Escalation rate by category

### Alerts (TODO)

- Critical: oncall-agent service down
- Warning: Escalation rate >50% in last hour
- Info: Certificate expiring in <7 days

## Future Enhancements

1. **Multi-cluster support**: Add tools for xshixun K8s cluster
2. **Proactive monitoring**: Agent periodically checks infrastructure health
3. **User feedback**: "Was this resolution helpful?" rating system
4. **Advanced duplicate detection**: Vector embeddings for semantic search
5. **Tool suggestions**: Agent can request new tools when encountering unknown issues
6. **Rollback capabilities**: Undo recent repair actions if they made things worse
7. **Integration with alerting systems**: Auto-create tickets from Prometheus alerts

## References

- FastAPI documentation: https://fastapi.tiangolo.com/
- Anthropic tool use guide: https://docs.anthropic.com/en/docs/build-with-claude/tool-use
- Keycloak PKCE flow: https://www.keycloak.org/docs/latest/securing_apps/#_javascript_adapter
- Server-Sent Events spec: https://html.spec.whatwg.org/multipage/server-sent-events.html
