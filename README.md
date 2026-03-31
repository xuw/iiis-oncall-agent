# IIIS OnCall Agent

AI-powered infrastructure incident response system for IIIS (Institute for Interdisciplinary Information Sciences, Tsinghua University).

## Overview

IIIS OnCall Agent is an automated incident response system that handles infrastructure tickets through an AI agent. Users submit tickets via a web interface (with SSO authentication), and the agent automatically diagnoses issues by connecting to Kubernetes clusters, checking services, analyzing logs, and attempting repairs.

### Key Features

- **SSO Authentication**: Keycloak PKCE flow for secure user login
- **Intelligent Queue Management**: Automatic ticket queuing with position tracking
- **Duplicate Detection**: Claude-based semantic analysis to identify duplicate tickets
- **Real-time Diagnostics**: Server-Sent Events (SSE) stream for live agent updates
- **Email Notifications**: Confirmation and result emails for ticket lifecycle
- **Admin Dashboard**: Comprehensive view of all tickets, statistics, and event logs
- **Automated Diagnosis & Repair**: AI agent with 20+ diagnostic and repair tools

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                         User (Browser)                       │
│                   https://p0.ai.iiis.co:9445                │
└────────────────────┬────────────────────────────────────────┘
                     │ HTTPS/SSE
                     │
┌────────────────────▼────────────────────────────────────────┐
│                   FastAPI Application                        │
│  ┌──────────────────────────────────────────────────────┐  │
│  │ Web UI (static/)                                      │  │
│  │  - index.html: Ticket submission                      │  │
│  │  - admin.html: Admin dashboard                        │  │
│  │  - callback.html: OAuth PKCE redirect                 │  │
│  └──────────────────────────────────────────────────────┘  │
│  ┌──────────────────────────────────────────────────────┐  │
│  │ API Layer (app.py)                                    │  │
│  │  - Keycloak JWT verification                          │  │
│  │  - Ticket CRUD + SSE streaming                        │  │
│  │  - Admin endpoints                                    │  │
│  └──────────────────────────────────────────────────────┘  │
│  ┌──────────────────────────────────────────────────────┐  │
│  │ Agent Worker (agent.py)                               │  │
│  │  - asyncio.Queue for ticket processing                │  │
│  │  - Claude Sonnet 4 with tool use                      │  │
│  │  - Max 3 repair attempts per ticket                   │  │
│  └────────────┬─────────────────────────────────────────┘  │
│               │                                              │
│  ┌────────────▼─────────────────────────────────────────┐  │
│  │ Tools (tools.py)                                      │  │
│  │  - check_litellm_health()                             │  │
│  │  - check_k8s_pods()                                   │  │
│  │  - restart_proxy_service()                            │  │
│  │  - test_model_call()                                  │  │
│  │  - 20+ diagnostic/repair functions                    │  │
│  └────────────┬─────────────────────────────────────────┘  │
│               │                                              │
│  ┌────────────▼─────────────────────────────────────────┐  │
│  │ SSH Manager (ssh_manager.py)                          │  │
│  │  - kubectl via local tunnel                           │  │
│  │  - Direct SSH to AWS proxy                            │  │
│  └────────────┬─────────────────────────────────────────┘  │
└───────────────┼──────────────────────────────────────────┘
                │
                │ kubectl (via autossh tunnel)
                │
┌───────────────▼──────────────────────────────────────────┐
│           IIIS Kubernetes Cluster (iiis)                  │
│  - Namespace: weixu                                       │
│  - LiteLLM Router (Deployment: litellm)                   │
│  - Harbor Registry (harbor.ai.iiis.co:9443)               │
└───────────────────────────────────────────────────────────┘

┌───────────────────────────────────────────────────────────┐
│          AWS Japan Proxy (p0.ai.iiis.co)                  │
│  - Anthropic Proxy: port 9443 (api-proxy.service)        │
│  - Codex/GPT Proxy: port 9444 (codex-proxy.service)      │
└───────────────────────────────────────────────────────────┘
```

## Quick Start

### Prerequisites

- Python 3.11+
- Access to IIIS Kubernetes cluster (`~/.kube/config` with context `weixu-k8s.iiis`)
- SSH access to AWS proxy (`p0.ai.iiis.co`)
- Keycloak SSO credentials
- SSL certificates (`/etc/letsencrypt/live/p0.ai.iiis.co/`)

### Installation

1. **Clone the repository**:
   ```bash
   git clone https://github.com/xuw/iiis-oncall-agent.git
   cd iiis-oncall-agent
   ```

2. **Create virtual environment**:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```

3. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment**:
   ```bash
   cp .env.example .env
   # Edit .env with your credentials
   ```

5. **Initialize database**:
   ```bash
   python -c "import asyncio; from database import init_db; asyncio.run(init_db())"
   ```

6. **Run locally (development)**:
   ```bash
   python app.py
   # Access: https://localhost:9445
   ```

### Production Deployment

1. **Deploy to server**:
   ```bash
   ./deploy.sh
   ```

2. **Enable systemd service**:
   ```bash
   sudo cp oncall-agent.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable oncall-agent
   sudo systemctl start oncall-agent
   ```

3. **Enable K8s API tunnel**:
   ```bash
   sudo cp autossh-k8s-tunnel.service /etc/systemd/system/
   sudo systemctl enable autossh-k8s-tunnel
   sudo systemctl start autossh-k8s-tunnel
   ```

4. **Verify deployment**:
   ```bash
   ./acceptance_test.sh
   ```

## Configuration

### Environment Variables (`.env`)

```bash
# Anthropic API (for agent Claude model)
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_BASE_URL=https://p0.ai.iiis.co:9443

# LiteLLM Router (for infrastructure queries)
LITELLM_MASTER_KEY=sk-...
LITELLM_PROXY_URL=https://router.ai.iiis.co:9443

# Authentication
AUTH_PASSWORD=your-admin-password
KEYCLOAK_ISSUER=https://sso.iiis.co:9443/realms/iiis
KEYCLOAK_CLIENT_ID=litellm

# SSH Configuration
SSH_KEY_PATH=/home/ec2-user/.ssh/iiis_ai
SSH_JUMP_HOST=ailab@js.ai.iiis.co
SSH_JUMP_PORT=9022

# Email (SMTP)
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USER=oncall@iiis.edu.cn
SMTP_PASS=password
SMTP_FROM=oncall@iiis.edu.cn
ADMIN_EMAIL=admin@iiis.edu.cn

# Agent Constraints
MAX_ITERATIONS=100
MAX_TICKETS_PER_MINUTE=5
MAX_AGENT_RUNS_PER_HOUR=20
TOOL_TIMEOUT=30
TICKET_TIMEOUT=300

# Database
DB_PATH=oncall.db
```

## API Reference

### Authentication

All endpoints require authentication via:
- **Keycloak JWT**: `Authorization: Bearer <jwt_token>`
- **Admin session** (fallback): `Authorization: Bearer <session_id>`

### Endpoints

#### `POST /api/tickets`
Create a new ticket. Performs duplicate detection before queuing.

**Request**:
```json
{
  "category": "litellm|model_error|cluster|deployment|other",
  "title": "LiteLLM 502 gateway error",
  "description": "Detailed problem description",
  "user_email": "user@iiis.edu.cn"
}
```

**Response**:
```json
{
  "id": 123,
  "category": "litellm",
  "title": "LiteLLM 502 gateway error",
  "status": "open",
  "queue_position": 2,
  "queue_total": 5,
  "created_at": "2025-03-31T12:00:00",
  ...
}
```

#### `GET /api/tickets/{ticket_id}/stream`
Server-Sent Events stream for real-time agent diagnostics.

**Events**:
- `history`: Past events when client connects
- `status`: Ticket status changed
- `tool_call`: Agent calling a diagnostic tool
- `tool_result`: Tool execution result
- `thinking`: Agent reasoning output
- `done`: Agent finished (resolved/escalated)

**Example**:
```javascript
const eventSource = new EventSource('/api/tickets/123/stream');
eventSource.onmessage = (e) => {
  const msg = JSON.parse(e.data);
  if (msg.type === 'tool_call') {
    console.log(`Tool: ${msg.data.tool}`);
  }
};
```

#### `GET /api/my/tickets`
Get current user's ticket history.

**Query Params**:
- `limit` (default: 50)
- `offset` (default: 0)

#### `GET /api/my/tickets/{ticket_id}`
Get detailed view of a ticket (owner or admin only).

**Response**:
```json
{
  "ticket": { /* TicketResponse */ },
  "events": [
    {
      "id": 1,
      "actor": "agent",
      "type": "diagnosis",
      "content": "检查 LiteLLM health...",
      "created_at": "2025-03-31T12:01:00"
    }
  ]
}
```

#### `GET /api/admin/tickets` (Admin only)
List all tickets with optional status filter.

**Query Params**:
- `status`: `open|investigating|resolved|escalated|duplicate`
- `limit`, `offset`

#### `GET /api/admin/stats` (Admin only)
Get system statistics.

**Response**:
```json
{
  "total_tickets": 156,
  "resolved_count": 98,
  "escalated_count": 12,
  "avg_resolution_time_minutes": 3.5,
  "categories": {
    "litellm": 45,
    "model_error": 32,
    "cluster": 19
  }
}
```

#### `GET /api/sso/config`
Get SSO configuration for frontend PKCE flow.

#### `POST /api/login` (Fallback)
Legacy admin login with password.

## Agent Tools

The agent has access to 20+ tools for diagnosis and repair:

### Diagnostic Tools (Read-only)
- `check_litellm_health`: Health check for LiteLLM router
- `check_litellm_models`: List available models
- `test_model_call`: Test model API call
- `check_proxy_health`: Check AWS proxy services
- `check_proxy_logs`: Retrieve proxy service logs
- `check_proxy_token_status`: Check Codex token pool status
- `check_proxy_cert`: Verify SSL certificate validity
- `check_k8s_pods`: List pods in namespace
- `check_k8s_pod_logs`: Get pod logs
- `describe_k8s_pod`: Detailed pod info
- `check_k8s_nodes`: List cluster nodes
- `check_gpu_status`: GPU allocation info
- `run_kubectl_readonly`: Execute read-only kubectl commands

### Repair Tools (Automated fixes)
- `restart_proxy_service`: Restart AWS proxy service (api-proxy/codex-proxy)
- `restart_litellm`: Rollout restart LiteLLM deployment
- `restart_model_pod`: Restart specific model server pod

**Safety limits**:
- Maximum 3 repair operations per ticket
- Namespace restrictions: `weixu`, `gpu-operator`, `kube-system`
- Service name validation

## Testing

### Run Tests

```bash
# All tests
pytest

# With coverage
pytest --cov=. --cov-report=html

# Specific test file
pytest tests/test_database.py -v
```

### Test Structure

```
tests/
├── conftest.py          # Fixtures (test DB, mock auth)
├── test_database.py     # DB operations
├── test_models.py       # Pydantic model validation
└── test_api.py          # API endpoints (mocked agent)
```

### Pre-deployment Check

```bash
./pre_deploy_check.sh
```

## Development

### Project Structure

```
.
├── app.py                 # FastAPI application
├── agent.py               # AI agent logic
├── tools.py               # Agent tool definitions
├── database.py            # SQLite async operations
├── models.py              # Pydantic models
├── config.py              # Configuration settings
├── ssh_manager.py         # SSH/kubectl wrapper
├── static/                # Frontend HTML/JS
│   ├── index.html         # User ticket form
│   ├── admin.html         # Admin dashboard
│   └── callback.html      # OAuth callback
├── tests/                 # Test suite
├── requirements.txt       # Python dependencies
├── .env.example           # Environment template
├── deploy.sh              # Deployment script
├── oncall-agent.service   # systemd service
└── autossh-k8s-tunnel.service  # K8s API tunnel
```

### Add New Tools

1. Define tool in `tools.py`:
   ```python
   async def my_diagnostic_tool(param: str) -> dict:
       """Tool docstring (shown to agent)"""
       # Implementation
       return {"status": "ok", "result": ...}
   ```

2. Add to `TOOL_DEFINITIONS`:
   ```python
   {
       "name": "my_diagnostic_tool",
       "description": "What this tool does",
       "input_schema": {
           "type": "object",
           "properties": {
               "param": {"type": "string", "description": "..."}
           },
           "required": ["param"]
       }
   }
   ```

3. Register in `execute_tool()` dispatcher

### Extend Agent System Prompt

Edit `SYSTEM_PROMPT` in `agent.py` to add new playbooks or infrastructure context.

## Maintenance

### Logs

```bash
# Service logs
sudo journalctl -u oncall-agent -f

# K8s tunnel logs
sudo journalctl -u autossh-k8s-tunnel -f

# Application logs (if running directly)
tail -f oncall.log
```

### Database

```bash
# Backup
cp oncall.db oncall.db.backup

# Inspect
sqlite3 oncall.db
> SELECT * FROM tickets ORDER BY created_at DESC LIMIT 10;
```

### SSL Certificate Renewal

Certificates are managed by cert-manager in K8s. To update AWS proxy:

```bash
# On AWS server
kubectl get secret p0-ai-iiis-co-tls -n weixu -o jsonpath='{.data.tls\.crt}' | base64 -d > /etc/letsencrypt/live/p0.ai.iiis.co/fullchain.pem
kubectl get secret p0-ai-iiis-co-tls -n weixu -o jsonpath='{.data.tls\.key}' | base64 -d > /etc/letsencrypt/live/p0.ai.iiis.co/privkey.pem
sudo systemctl restart api-proxy codex-proxy oncall-agent
```

## License

MIT License - see [LICENSE](LICENSE) file for details.

## Support

For issues or questions:
- **GitHub Issues**: https://github.com/xuw/iiis-oncall-agent/issues
- **Admin Email**: admin@iiis.edu.cn
- **Internal Docs**: See `DESIGN.md` for architecture details
