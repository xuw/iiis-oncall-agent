from fastapi import FastAPI, HTTPException, Depends, BackgroundTasks, Header, Request, Query
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import asyncio
import logging
import json
from datetime import datetime, timedelta

from config import settings
import database as db
from models import (
    TicketCreate, TicketResponse, EventResponse,
    TicketDetailResponse, AdminStats, TicketStatus
)
from agent import agent, subscribe, unsubscribe
from ssh_manager import ssh_manager
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import httpx
import jwt
import anthropic

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger(__name__)

# Global task queue
ticket_queue = asyncio.Queue()
worker_task = None

# --- #11: In-memory rate limiting store {email: [timestamps]} ---
_rate_limit_store: dict[str, list[float]] = {}


async def agent_worker():
    """Background worker that processes tickets from queue"""
    logger.info("Agent worker started")
    
    while True:
        try:
            ticket_id = await ticket_queue.get()
            logger.info(f"Worker processing ticket {ticket_id}")
            
            try:
                # #10: Wrap with timeout
                await asyncio.wait_for(
                    agent.handle_ticket(ticket_id),
                    timeout=settings.ticket_timeout
                )
                
                # Send result email
                ticket = await db.get_ticket(ticket_id)
                if ticket:
                    await send_result_email(ticket)
            
            except asyncio.TimeoutError:
                # #10: On timeout, escalate the ticket
                logger.warning(f"Ticket {ticket_id} timed out after {settings.ticket_timeout}s")
                try:
                    await db.update_ticket_status(
                        ticket_id, "escalated",
                        f"Agent 处理超时 ({settings.ticket_timeout}s)，需要人工介入"
                    )
                    ticket = await db.get_ticket(ticket_id)
                    if ticket:
                        await send_result_email(ticket)
                except Exception as e:
                    logger.exception(f"Failed to escalate timed-out ticket {ticket_id}")

            except Exception as e:
                # #9: On exception, escalate the ticket with error message
                logger.exception(f"Error processing ticket {ticket_id}")
                try:
                    await db.update_ticket_status(
                        ticket_id, "escalated",
                        f"Agent 执行异常: {str(e)}"
                    )
                    ticket = await db.get_ticket(ticket_id)
                    if ticket:
                        await send_result_email(ticket)
                except Exception as inner_e:
                    logger.exception(f"Failed to escalate errored ticket {ticket_id}")
            
            finally:
                ticket_queue.task_done()
        
        except asyncio.CancelledError:
            logger.info("Agent worker cancelled")
            break
        except Exception as e:
            logger.exception("Worker error")
            await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events"""
    # Startup
    logger.info("Initializing oncall-agent...")
    await db.init_db()
    await db.ensure_duplicate_of_column()
    
    # Start SSH connection
    try:
        await ssh_manager.connect_jump()
    except Exception as e:
        logger.error(f"Failed to connect SSH: {e}")
    
    # Start worker
    global worker_task
    worker_task = asyncio.create_task(agent_worker())
    
    # Load pending tickets (open + investigating) - #15
    pending = await db.get_tickets(status="open")
    investigating = await db.get_tickets(status="investigating")  # #15
    all_pending = pending + investigating
    for ticket in all_pending:
        await ticket_queue.put(ticket["id"])
    logger.info(f"Loaded {len(all_pending)} pending/investigating tickets")
    
    yield
    
    # Shutdown
    logger.info("Shutting down...")
    if worker_task:
        worker_task.cancel()
        try:
            await worker_task
        except asyncio.CancelledError:
            pass
    
    await ssh_manager.close()


app = FastAPI(
    title="IIIS OnCall Agent",
    version="1.0.0",
    lifespan=lifespan
)

# #2: CORS - restrict to configured origins instead of "*"
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def root():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/static/index.html")

@app.get("/admin")
@app.get("/admin.html")
async def admin_page():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/static/admin.html")


# ============================================================================
# Email Functions
# ============================================================================

async def _send_email_sync(to: str, subject: str, body: str):
    """Synchronous SMTP email send (called via asyncio.to_thread)"""
    msg = MIMEMultipart("alternative")
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    
    text_part = MIMEText(body, "plain", "utf-8")
    msg.attach(text_part)
    
    # Send (use SMTP_SSL for port 465, SMTP+starttls for 587)
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port) as server:
            server.login(settings.smtp_user, settings.smtp_pass)
            server.sendmail(settings.smtp_from, [to], msg.as_string())
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port) as server:
            server.starttls()
            server.login(settings.smtp_user, settings.smtp_pass)
            server.sendmail(settings.smtp_from, [to], msg.as_string())


async def send_email(to: str, subject: str, body: str):
    """Send email via SMTP - #13: wrapped in asyncio.to_thread to not block event loop"""
    try:
        await asyncio.to_thread(_send_email_sync, to, subject, body)
        logger.info(f"Email sent to {to}: {subject}")
    except Exception as e:
        logger.error(f"Failed to send email to {to}: {e}")


async def send_confirmation_email(ticket: dict):
    """Send confirmation email when ticket is created"""
    subject = f"[IIIS OnCall] Ticket #{ticket['id']} 已收到"
    body = f"""您好,

您的报障工单已收到，我们正在自动诊断。

工单编号: #{ticket['id']}
标题: {ticket['title']}
类别: {ticket['category']}
提交时间: {ticket['created_at']}

我们会尽快处理并将结果通过邮件通知您。

---
IIIS OnCall Agent
"""
    await send_email(ticket["user_email"], subject, body)


async def send_result_email(ticket: dict):
    """Send result email when ticket is resolved/escalated"""
    status_text = {
        "resolved": "已解决 ✓",
        "escalated": "需要人工介入",
    }.get(ticket["status"], ticket["status"])
    
    subject = f"[IIIS OnCall] Ticket #{ticket['id']} {status_text}"
    
    result_text = ticket.get("result", "无详细信息")
    
    body = f"""您好,

您的报障工单已处理完毕。

工单编号: #{ticket['id']}
标题: {ticket['title']}
状态: {status_text}
处理时间: {ticket.get('resolved_at', ticket['updated_at'])}

处理结果:
{result_text}

如有疑问，请联系管理员: {settings.admin_email}

---
IIIS OnCall Agent
"""
    
    await send_email(ticket["user_email"], subject, body)
    
    # Also notify admin if escalated
    if ticket["status"] == "escalated":
        admin_subject = f"[OnCall Escalation] Ticket #{ticket['id']} 需要人工处理"
        admin_body = f"""Ticket #{ticket['id']} 已升级，需要人工介入。

标题: {ticket['title']}
类别: {ticket['category']}
用户: {ticket['user_email']}

Agent 诊断结果:
{result_text}

请访问管理后台查看完整日志。
"""
        await send_email(settings.admin_email, admin_subject, admin_body)


# ============================================================================
# Auth: Keycloak SSO (JWT verification)
# ============================================================================

KEYCLOAK_ISSUER = settings.keycloak_issuer
KEYCLOAK_JWKS_URL = f"{KEYCLOAK_ISSUER}/protocol/openid-connect/certs"
_jwks_cache = None
_jwks_cache_time = 0

# Session expiry duration
SESSION_EXPIRY_HOURS = 24


async def _get_jwks():
    """Fetch and cache Keycloak JWKS public keys"""
    global _jwks_cache, _jwks_cache_time
    import time
    now = time.time()
    if _jwks_cache and (now - _jwks_cache_time) < 3600:  # Cache 1 hour
        return _jwks_cache
    try:
        # verify=False: Keycloak uses a self-signed or internal cert on 9443.
        # This is an internal service call within our infrastructure; TLS is
        # used for transport encryption but the cert is not publicly trusted.
        async with httpx.AsyncClient(verify=False, timeout=10) as client:
            resp = await client.get(KEYCLOAK_JWKS_URL)
            _jwks_cache = resp.json()
            _jwks_cache_time = now
            logger.info(f"Refreshed JWKS: {len(_jwks_cache.get('keys', []))} keys")
            return _jwks_cache
    except Exception as e:
        logger.error(f"Failed to fetch JWKS: {e}")
        if _jwks_cache:
            return _jwks_cache
        raise HTTPException(status_code=503, detail="Cannot fetch SSO keys")


async def verify_jwt_token(token: str) -> dict:
    """Verify a Keycloak JWT token and return claims"""
    jwks = await _get_jwks()
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")

    for key_data in jwks.get("keys", []):
        if key_data.get("kid") == kid:
            public_key = jwt.algorithms.RSAAlgorithm.from_jwk(key_data)
            try:
                # #8: Verify audience against our client ID
                payload = jwt.decode(
                    token, public_key, algorithms=["RS256"],
                    audience=settings.keycloak_client_id,
                    issuer=KEYCLOAK_ISSUER
                )
                return payload
            except jwt.ExpiredSignatureError:
                raise HTTPException(status_code=401, detail="Token expired")
            except jwt.InvalidAudienceError:
                raise HTTPException(status_code=401, detail="Invalid token audience")
            except jwt.InvalidTokenError as e:
                raise HTTPException(status_code=401, detail=f"Invalid token: {e}")

    raise HTTPException(status_code=401, detail="No matching key for token")


# Legacy session store: {token: {role, email, name, created_at, expires_at}}
sessions = {}


async def get_current_user(authorization: str = Header(default=None)):
    """Authenticate via Keycloak JWT or legacy session token"""
    if not authorization:
        raise HTTPException(status_code=401, detail="No authorization header")

    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid auth format")

    token = authorization[7:]

    # Try legacy session first
    if token in sessions:
        session = sessions[token]
        # #7: Check session expiry
        expires_at = session.get("expires_at")
        if expires_at and datetime.now() > expires_at:
            del sessions[token]
            raise HTTPException(status_code=401, detail="Session expired")
        return session

    # Try Keycloak JWT
    try:
        claims = await verify_jwt_token(token)
        email = claims.get("email", "")
        # SSO users get role="admin" if their email is in admin_emails
        role = "admin" if email in settings.admin_emails else "user"
        return {
            "role": role,
            "email": email,
            "name": claims.get("preferred_username", claims.get("name", "")),
            "sub": claims.get("sub", ""),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Auth failed: {e}")


async def get_current_user_from_token(token: str) -> dict:
    """Authenticate from raw token string (used by SSE query param auth)"""
    # Try legacy session first
    if token in sessions:
        session = sessions[token]
        expires_at = session.get("expires_at")
        if expires_at and datetime.now() > expires_at:
            del sessions[token]
            raise HTTPException(status_code=401, detail="Session expired")
        return session

    # Try Keycloak JWT
    try:
        claims = await verify_jwt_token(token)
        email = claims.get("email", "")
        role = "admin" if email in settings.admin_emails else "user"
        return {
            "role": role,
            "email": email,
            "name": claims.get("preferred_username", claims.get("name", "")),
            "sub": claims.get("sub", ""),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Auth failed: {e}")


async def get_admin_user(user=Depends(get_current_user)):
    """#1: Dependency that requires admin role"""
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# ============================================================================
# API Endpoints
# ============================================================================

@app.get("/api/health")
async def health_check(deep: bool = Query(default=False)):
    """Health check endpoint. Use ?deep=true to check dependencies. (#20)"""
    result = {
        "status": "ok",
        "pending_tickets": ticket_queue.qsize(),
    }

    if deep:
        # Check SSH/kubectl connectivity
        try:
            stdout, stderr, code = await asyncio.wait_for(
                ssh_manager.run_kubectl("version --client"),
                timeout=5
            )
            result["kubectl"] = "ok" if code == 0 else f"error: {stderr[:200]}"
        except asyncio.TimeoutError:
            result["kubectl"] = "timeout"
        except Exception as e:
            result["kubectl"] = f"error: {str(e)}"

        # Check Anthropic API reachability
        try:
            async with httpx.AsyncClient(
                timeout=5.0,
                # verify=False: Internal proxy p0.ai.iiis.co uses Let's Encrypt certs
                # signed by cert-manager; skip verify only if self-signed scenario arises.
                verify=True
            ) as client:
                resp = await client.get(f"{settings.anthropic_base_url}/health",
                                        headers={"x-api-key": settings.anthropic_api_key})
                result["anthropic"] = "ok" if resp.status_code < 500 else f"error: {resp.status_code}"
        except Exception as e:
            result["anthropic"] = f"error: {str(e)}"

    return result


async def check_duplicate_with_llm(new_title: str, new_desc: str, candidates: list[dict]) -> dict | None:
    """Use Claude to determine if a new ticket is a duplicate of any candidate.
    #17: Uses AsyncAnthropic for non-blocking operation.
    #19: Uses settings.agent_model instead of hardcoded model name.
    """
    if not candidates:
        return None
    
    candidate_text = "\n".join([
        f"- Ticket #{c['id']} (category={c['category']}, status={c['status']}): {c['title']} — {c['description'][:200]}"
        for c in candidates
    ])
    
    prompt = f"""判断以下新工单是否与已有工单描述的是同一个问题。

新工单:
标题: {new_title}
描述: {new_desc}

最近10分钟内的工单（包含不同类别）:
{candidate_text}

如果新工单和某个已有工单描述的是同一个问题（即使措辞不同），回复该工单的ID数字。
如果不是重复的，回复 0。
只回复一个数字，不要其他内容。"""

    try:
        # #17: Use AsyncAnthropic
        client = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key,
            base_url=settings.anthropic_base_url,
        )
        # #19: Use settings.agent_model
        resp = await client.messages.create(
            model=settings.agent_model,
            max_tokens=20,
            messages=[{"role": "user", "content": prompt}],
        )
        answer = resp.content[0].text.strip()
        ticket_id = int(answer)
        if ticket_id > 0:
            for c in candidates:
                if c["id"] == ticket_id:
                    return c
        return None
    except Exception as e:
        logger.warning(f"LLM duplicate check failed: {e}")
        return None


def _check_rate_limit(email: str) -> bool:
    """#11: Check per-user rate limit. Returns True if allowed, False if rate limited."""
    import time
    now = time.time()
    window = 60.0  # 1 minute window
    
    # Clean up old timestamps
    timestamps = _rate_limit_store.get(email, [])
    timestamps = [t for t in timestamps if now - t < window]
    
    if len(timestamps) >= settings.max_tickets_per_minute:
        _rate_limit_store[email] = timestamps
        return False
    
    timestamps.append(now)
    _rate_limit_store[email] = timestamps
    return True


@app.post("/api/tickets")
async def create_ticket(ticket: TicketCreate, background_tasks: BackgroundTasks, user=Depends(get_current_user)):
    """Create a new ticket (requires SSO login). Checks for duplicates first."""
    try:
        # #11: Rate limiting per user
        user_email = user.get("email", ticket.user_email)
        if not _check_rate_limit(user_email):
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded: max {settings.max_tickets_per_minute} tickets per minute"
            )

        # #12: Check for similar recent tickets in ALL categories (not just same category)
        candidates = await db.find_recent_candidates_all(minutes=10)
        similar = await check_duplicate_with_llm(ticket.title, ticket.description, candidates) if candidates else None
        
        # Create the ticket first
        ticket_id = await db.create_ticket(
            ticket.category.value,
            ticket.title,
            ticket.description,
            ticket.user_email
        )
        created = await db.get_ticket(ticket_id)
        
        if similar:
            # Mark as duplicate
            await db.mark_duplicate(ticket_id, similar["id"])
            created = await db.get_ticket(ticket_id)
            logger.info(f"Ticket {ticket_id} marked as duplicate of #{similar['id']}")
            return {
                **TicketResponse(**created).model_dump(),
                "duplicate_of": similar["id"],
                "duplicate_original_status": similar["status"],
                "duplicate_original_result": similar.get("result"),
                "queue_position": 0,
                "queue_total": 0,
            }
        
        # Send confirmation email in background
        background_tasks.add_task(send_confirmation_email, created)
        
        # Add to queue
        await ticket_queue.put(ticket_id)
        queue_info = await db.get_queue_position(ticket_id)
        
        logger.info(f"Ticket {ticket_id} created, queue position {queue_info['position']}/{queue_info['total_in_queue']}")
        
        return {
            **TicketResponse(**created).model_dump(),
            "queue_position": queue_info["position"],
            "queue_total": queue_info["total_in_queue"],
        }
    
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to create ticket")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/tickets/{ticket_id}/stream")
async def stream_ticket(
    ticket_id: int,
    request: Request,
    token: str = Query(default=None),  # #3: Accept token as query param for SSE
):
    """SSE stream of agent diagnostic events for a ticket.
    #3: Auth via ?token=xxx query param (SSE doesn't support Authorization header easily).
    """
    # #3: Authenticate and authorize
    if not token:
        raise HTTPException(status_code=401, detail="Token required as ?token=xxx query param")
    
    user = await get_current_user_from_token(token)
    
    ticket = await db.get_ticket(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    
    # #3: Check user owns the ticket or is admin
    if user.get("role") != "admin" and ticket.get("user_email") != user.get("email"):
        raise HTTPException(status_code=403, detail="Access denied")

    q = subscribe(ticket_id)

    async def event_generator():
        try:
            # Send existing events first
            events = await db.get_events(ticket_id)
            for e in events:
                yield f"data: {json.dumps({'type': 'history', 'data': {'actor': e['actor'], 'event_type': e['type'], 'content': e['content'], 'created_at': str(e['created_at'])}}, ensure_ascii=False)}\n\n"

            # If already done, send done event
            t = await db.get_ticket(ticket_id)
            if t and t["status"] in ("resolved", "escalated"):
                yield f"data: {json.dumps({'type': 'done', 'data': {'status': t['status'], 'result': t.get('result', '')}}, ensure_ascii=False)}\n\n"
                return

            # Stream live events
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=30)
                    yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                    if msg.get("type") == "done":
                        break
                except asyncio.TimeoutError:
                    yield f": keepalive\n\n"
        finally:
            unsubscribe(ticket_id, q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


# Legacy password login (kept as fallback)
from pydantic import BaseModel as _BaseModel

class LoginRequest(_BaseModel):
    password: str

@app.post("/api/login")
async def login(req: LoginRequest):
    """Admin login (simple password-based fallback)"""
    if req.password == settings.auth_password:
        import secrets
        session_id = secrets.token_urlsafe(32)
        # #7: Add expires_at to session
        sessions[session_id] = {
            "role": "admin",
            "created_at": datetime.now(),
            "expires_at": datetime.now() + timedelta(hours=SESSION_EXPIRY_HOURS),
            "name": "admin",
            "email": settings.admin_email,
        }
        return {"session_id": session_id}
    else:
        raise HTTPException(status_code=401, detail="Invalid password")


@app.get("/api/sso/config")
async def sso_config():
    """Return SSO configuration for frontend PKCE flow"""
    return {
        "issuer": KEYCLOAK_ISSUER,
        "authorization_endpoint": f"{KEYCLOAK_ISSUER}/protocol/openid-connect/auth",
        "token_endpoint": f"{KEYCLOAK_ISSUER}/protocol/openid-connect/token",
        "client_id": settings.keycloak_client_id,
        # #18: Use settings.public_url instead of hardcoded value
        "redirect_uri": f"{settings.public_url}/static/callback.html",
        "scope": "openid email profile"
    }



@app.get("/api/tickets/{ticket_id}/queue")
async def get_ticket_queue_position(ticket_id: int, _user=Depends(get_current_user)):
    """Get queue position for a ticket"""
    ticket = await db.get_ticket(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    queue_info = await db.get_queue_position(ticket_id)
    return queue_info


@app.get("/api/my/tickets")
async def get_my_tickets(
    limit: int = 50,
    offset: int = 0,
    user=Depends(get_current_user)
):
    """Get current user's ticket history"""
    email = user.get("email", "")
    if not email:
        raise HTTPException(status_code=400, detail="No email in user profile")
    tickets = await db.get_user_tickets(email, limit, offset)
    return [TicketResponse(**t) for t in tickets]


@app.get("/api/my/tickets/{ticket_id}")
async def get_my_ticket_detail(ticket_id: int, user=Depends(get_current_user)):
    """Get ticket detail - user can view their own tickets"""
    ticket = await db.get_ticket(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    
    email = user.get("email", "")
    role = user.get("role", "user")
    
    # Allow if admin or ticket owner
    if role != "admin" and ticket["user_email"] != email:
        raise HTTPException(status_code=403, detail="Access denied")
    
    events = await db.get_events(ticket_id)
    return TicketDetailResponse(
        ticket=TicketResponse(**ticket),
        events=[EventResponse(**e) for e in events]
    )


@app.get("/api/admin/tickets", response_model=list[TicketResponse])
async def list_tickets(
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
    _user=Depends(get_admin_user)  # #1: require admin role
):
    """List tickets (admin only)"""
    tickets = await db.get_tickets(status, limit, offset)
    return [TicketResponse(**t) for t in tickets]


@app.get("/api/admin/tickets/{ticket_id}", response_model=TicketDetailResponse)
async def get_ticket_detail(ticket_id: int, _user=Depends(get_admin_user)):  # #1
    """Get ticket with full event history (admin only)"""
    ticket = await db.get_ticket(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    
    events = await db.get_events(ticket_id)
    
    return TicketDetailResponse(
        ticket=TicketResponse(**ticket),
        events=[EventResponse(**e) for e in events]
    )


@app.get("/api/admin/stats", response_model=AdminStats)
async def get_stats(_user=Depends(get_admin_user)):  # #1
    """Get statistics (admin only)"""
    stats = await db.get_stats()
    return AdminStats(**stats)


# ============================================================================
# Main
# ============================================================================

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app:app",
        host="0.0.0.0",
        port=9445,
        ssl_keyfile="/etc/letsencrypt/live/p0.ai.iiis.co/privkey.pem",
        ssl_certfile="/etc/letsencrypt/live/p0.ai.iiis.co/fullchain.pem",
        log_level="info"
    )
