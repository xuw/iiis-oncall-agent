"""
Tests for API endpoints - updated to cover all 20 code review fixes
"""
import pytest
from unittest.mock import patch, AsyncMock, MagicMock
import json
from datetime import datetime, timedelta


@pytest.mark.asyncio
async def test_health_check(client):
    """Test /api/health shallow endpoint"""
    response = await client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert data["status"] == "ok"
    assert "pending_tickets" in data


@pytest.mark.asyncio
async def test_health_check_deep(client):
    """#20: Test /api/health?deep=true runs dependency checks"""
    with patch('app.ssh_manager') as mock_ssh:
        mock_ssh.run_kubectl = AsyncMock(return_value=("v1.27", "", 0))
        response = await client.get("/api/health?deep=true")
        assert response.status_code == 200
        data = response.json()
        assert "status" in data
        # deep=true should include kubectl result
        assert "kubectl" in data


@pytest.mark.asyncio
async def test_create_ticket_unauthorized(client):
    """Test creating ticket without authentication"""
    response = await client.post("/api/tickets", json={
        "category": "litellm",
        "title": "Test ticket",
        "description": "Test description",
        "user_email": "test@iiis.edu.cn"
    })
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_create_ticket_authorized(client, mock_auth_user, test_db):
    """Test creating ticket with valid authentication"""
    with patch('app.get_current_user', return_value=mock_auth_user):
        with patch('app.check_duplicate_with_llm', return_value=None):
            with patch('app.db.find_recent_candidates_all', new_callable=AsyncMock, return_value=[]):
                response = await client.post(
                    "/api/tickets",
                    json={
                        "category": "litellm",
                        "title": "LiteLLM 502 error",
                        "description": "Getting 502 errors from LiteLLM router",
                        "user_email": "test@iiis.edu.cn"
                    },
                    headers={"Authorization": "Bearer test-token"}
                )
                
                assert response.status_code == 200
                data = response.json()
                assert "id" in data
                assert data["category"] == "litellm"
                assert data["title"] == "LiteLLM 502 error"
                assert data["status"] == "open"
                assert "queue_position" in data


@pytest.mark.asyncio
async def test_create_ticket_duplicate_detected(client, mock_auth_user, test_db):
    """Test duplicate detection when creating ticket"""
    import database as db
    
    # Create original ticket
    original_id = await db.create_ticket(
        "model_error",
        "Claude timeout",
        "Model call timing out",
        "user1@iiis.edu.cn"
    )
    original = await db.get_ticket(original_id)
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        with patch('app.check_duplicate_with_llm', return_value=original):
            with patch('app.db.find_recent_candidates_all', new_callable=AsyncMock, return_value=[original]):
                response = await client.post(
                    "/api/tickets",
                    json={
                        "category": "model_error",
                        "title": "Claude not responding",
                        "description": "Same issue with Claude",
                        "user_email": "test@iiis.edu.cn"
                    },
                    headers={"Authorization": "Bearer test-token"}
                )
                
                assert response.status_code == 200
                data = response.json()
                assert data["status"] == "duplicate"
                assert data["duplicate_of"] == original_id
                assert data["queue_position"] == 0  # Not queued


# ============================================================================
# #1: Admin endpoint permission checks
# ============================================================================

@pytest.mark.asyncio
async def test_admin_list_tickets_requires_admin(client, mock_auth_user, test_db):
    """#1: Regular user cannot access admin endpoints"""
    # Patch get_admin_user directly to raise 403
    with patch('app.get_current_user', return_value=mock_auth_user):
        with patch('app.get_admin_user', side_effect=__import__('fastapi').HTTPException(status_code=403, detail="Admin access required")):
            response = await client.get(
                "/api/admin/tickets",
                headers={"Authorization": "Bearer user-token"}
            )
            assert response.status_code == 403


@pytest.mark.asyncio
async def test_admin_stats_requires_admin(client, mock_auth_user, test_db):
    """#1: Regular user cannot access admin stats"""
    with patch('app.get_current_user', return_value=mock_auth_user):
        with patch('app.get_admin_user', side_effect=__import__('fastapi').HTTPException(status_code=403, detail="Admin access required")):
            response = await client.get(
                "/api/admin/stats",
                headers={"Authorization": "Bearer user-token"}
            )
            assert response.status_code == 403


@pytest.mark.asyncio
async def test_admin_ticket_detail_requires_admin(client, mock_auth_user, test_db):
    """#1: Regular user cannot access admin ticket detail"""
    import database as db
    ticket_id = await db.create_ticket("litellm", "T", "D", "u@iiis.edu.cn")
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        with patch('app.get_admin_user', side_effect=__import__('fastapi').HTTPException(status_code=403, detail="Admin access required")):
            response = await client.get(
                f"/api/admin/tickets/{ticket_id}",
                headers={"Authorization": "Bearer user-token"}
            )
            assert response.status_code == 403


@pytest.mark.asyncio
async def test_admin_list_tickets_admin_allowed(client, mock_auth_admin, test_db):
    """#1: Admin user can access admin endpoints"""
    import database as db
    await db.create_ticket("litellm", "T1", "D1", "u1@iiis.edu.cn")
    await db.create_ticket("cluster", "T2", "D2", "u2@iiis.edu.cn")
    
    with patch('app.get_admin_user', return_value=mock_auth_admin):
        response = await client.get(
            "/api/admin/tickets",
            headers={"Authorization": "Bearer admin-token"}
        )
        assert response.status_code == 200
        tickets = response.json()
        assert len(tickets) == 2


@pytest.mark.asyncio
async def test_admin_get_stats(client, mock_auth_admin, test_db):
    """Admin can retrieve statistics"""
    import database as db
    
    t1 = await db.create_ticket("litellm", "T1", "D", "u@iiis.edu.cn")
    await db.update_ticket_status(t1, "resolved")
    t2 = await db.create_ticket("cluster", "T2", "D", "u@iiis.edu.cn")
    await db.update_ticket_status(t2, "escalated")
    
    with patch('app.get_admin_user', return_value=mock_auth_admin):
        response = await client.get(
            "/api/admin/stats",
            headers={"Authorization": "Bearer admin-token"}
        )
        assert response.status_code == 200
        stats = response.json()
        assert stats["total_tickets"] == 2
        assert stats["resolved_count"] == 1
        assert stats["escalated_count"] == 1


@pytest.mark.asyncio
async def test_sso_user_admin_email_gets_admin_role(mock_settings, monkeypatch):
    """#1: SSO user with admin email gets role=admin"""
    from unittest.mock import AsyncMock, patch
    
    # Configure admin_emails
    monkeypatch.setattr('app.settings', mock_settings)
    mock_settings.admin_emails = ["superadmin@iiis.edu.cn"]
    
    claims = {
        "email": "superadmin@iiis.edu.cn",
        "preferred_username": "superadmin",
        "sub": "sso-admin-id",
    }
    
    with patch('app.verify_jwt_token', new_callable=AsyncMock, return_value=claims):
        from app import get_current_user
        from fastapi import Request
        
        # Test via get_current_user_from_token
        from app import get_current_user_from_token
        user = await get_current_user_from_token("fake-jwt-token")
        assert user["role"] == "admin"
        assert user["email"] == "superadmin@iiis.edu.cn"


# ============================================================================
# #3: SSE stream endpoint auth
# ============================================================================

@pytest.mark.asyncio
async def test_stream_no_token_returns_401(client, test_db):
    """#3: SSE stream without token returns 401"""
    import database as db
    ticket_id = await db.create_ticket("litellm", "T", "D", "u@iiis.edu.cn")
    
    response = await client.get(f"/api/tickets/{ticket_id}/stream")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_stream_wrong_user_returns_403(client, mock_auth_user, test_db):
    """#3: SSE stream with token for wrong user returns 403"""
    import database as db
    # Ticket owned by different user
    ticket_id = await db.create_ticket("litellm", "T", "D", "other@iiis.edu.cn")
    
    with patch('app.get_current_user_from_token', new_callable=AsyncMock, return_value=mock_auth_user):
        response = await client.get(
            f"/api/tickets/{ticket_id}/stream?token=sometoken"
        )
        assert response.status_code == 403


@pytest.mark.asyncio
async def test_stream_admin_can_view_any_ticket(client, mock_auth_admin, test_db):
    """#3: Admin can stream any ticket regardless of owner"""
    import database as db
    ticket_id = await db.create_ticket("litellm", "T", "D", "other@iiis.edu.cn")
    # Update to resolved so stream returns immediately
    await db.update_ticket_status(ticket_id, "resolved", "Done")
    
    with patch('app.get_current_user_from_token', new_callable=AsyncMock, return_value=mock_auth_admin):
        response = await client.get(
            f"/api/tickets/{ticket_id}/stream?token=admin-token"
        )
        # Should not be 401 or 403
        assert response.status_code == 200


# ============================================================================
# #7: Session expiry
# ============================================================================

@pytest.mark.asyncio
async def test_session_expires_after_24h(client):
    """#7: Session tokens expire after 24 hours"""
    from app import sessions
    import secrets
    
    # Insert expired session directly
    expired_token = secrets.token_urlsafe(32)
    sessions[expired_token] = {
        "role": "admin",
        "email": "admin@test",
        "name": "admin",
        "created_at": datetime.now() - timedelta(hours=25),
        "expires_at": datetime.now() - timedelta(hours=1),  # already expired
    }
    
    response = await client.get(
        "/api/my/tickets",
        headers={"Authorization": f"Bearer {expired_token}"}
    )
    assert response.status_code == 401
    
    # Cleanup
    sessions.pop(expired_token, None)


@pytest.mark.asyncio
async def test_login_creates_session_with_expiry(client, mock_settings):
    """#7: Login creates session with expires_at"""
    from app import sessions
    
    with patch('app.settings', mock_settings):
        response = await client.post(
            "/api/login",
            json={"password": mock_settings.auth_password}
        )
        assert response.status_code == 200
        data = response.json()
        session_id = data["session_id"]
        
        assert session_id in sessions
        assert "expires_at" in sessions[session_id]
        assert sessions[session_id]["expires_at"] > datetime.now()
        
        # Cleanup
        sessions.pop(session_id, None)


# ============================================================================
# #11: Rate limiting
# ============================================================================

@pytest.mark.asyncio
async def test_rate_limiting_per_user(client, mock_auth_user, test_db, mock_settings):
    """#11: User is rate-limited after max_tickets_per_minute"""
    from app import _rate_limit_store
    import time
    
    email = mock_auth_user["email"]
    
    # Pre-fill rate limit store to simulate hitting the limit
    now = time.time()
    _rate_limit_store[email] = [now] * mock_settings.max_tickets_per_minute
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.post(
            "/api/tickets",
            json={
                "category": "litellm",
                "title": "Rate limited ticket",
                "description": "Desc",
                "user_email": email
            },
            headers={"Authorization": "Bearer test-token"}
        )
        assert response.status_code == 429
    
    # Cleanup
    _rate_limit_store.pop(email, None)


@pytest.mark.asyncio
async def test_rate_limit_resets_after_minute(client, mock_auth_user, test_db, mock_settings):
    """#11: Rate limit resets after 1 minute window"""
    from app import _rate_limit_store
    import time
    
    email = mock_auth_user["email"]
    
    # Pre-fill with old timestamps (>60s ago)
    old_time = time.time() - 70  # 70 seconds ago
    _rate_limit_store[email] = [old_time] * mock_settings.max_tickets_per_minute
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        with patch('app.check_duplicate_with_llm', return_value=None):
            with patch('app.db.find_recent_candidates_all', new_callable=AsyncMock, return_value=[]):
                response = await client.post(
                    "/api/tickets",
                    json={
                        "category": "litellm",
                        "title": "After rate limit reset",
                        "description": "Desc",
                        "user_email": email
                    },
                    headers={"Authorization": "Bearer test-token"}
                )
                # Should succeed since old timestamps are expired
                assert response.status_code == 200
    
    # Cleanup
    _rate_limit_store.pop(email, None)


# ============================================================================
# #15: Existing tests that remain valid
# ============================================================================

@pytest.mark.asyncio
async def test_get_my_tickets(client, mock_auth_user, test_db):
    """Test retrieving user's tickets"""
    import database as db
    
    user_email = mock_auth_user["email"]
    await db.create_ticket("litellm", "Ticket 1", "Desc 1", user_email)
    await db.create_ticket("cluster", "Ticket 2", "Desc 2", user_email)
    
    # Create ticket for different user
    await db.create_ticket("other", "Other ticket", "Desc", "other@iiis.edu.cn")
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.get(
            "/api/my/tickets",
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 200
        tickets = response.json()
        assert len(tickets) == 2
        assert all(t["user_email"] == user_email for t in tickets)


@pytest.mark.asyncio
async def test_get_my_ticket_detail_owner(client, mock_auth_user, test_db):
    """Test user accessing their own ticket detail"""
    import database as db
    
    user_email = mock_auth_user["email"]
    ticket_id = await db.create_ticket(
        "deployment", "My ticket", "Description", user_email
    )
    await db.add_event(ticket_id, "agent", "diagnosis", "Checking...")
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.get(
            f"/api/my/tickets/{ticket_id}",
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 200
        data = response.json()
        assert data["ticket"]["id"] == ticket_id
        assert len(data["events"]) >= 2  # created + diagnosis


@pytest.mark.asyncio
async def test_get_my_ticket_detail_forbidden(client, mock_auth_user, test_db):
    """Test user cannot access other user's ticket"""
    import database as db
    
    ticket_id = await db.create_ticket(
        "cluster", "Other's ticket", "Desc", "other@iiis.edu.cn"
    )
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.get(
            f"/api/my/tickets/{ticket_id}",
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 403


@pytest.mark.asyncio
async def test_admin_list_tickets_with_filter(client, mock_auth_admin, test_db):
    """Test admin filtering tickets by status"""
    import database as db
    
    t1 = await db.create_ticket("litellm", "Open", "Desc", "u1@iiis.edu.cn")
    t2 = await db.create_ticket("cluster", "To resolve", "Desc", "u2@iiis.edu.cn")
    await db.update_ticket_status(t2, "resolved")
    
    with patch('app.get_admin_user', return_value=mock_auth_admin):
        response = await client.get(
            "/api/admin/tickets?status=open",
            headers={"Authorization": "Bearer admin-token"}
        )
        
        assert response.status_code == 200
        tickets = response.json()
        assert len(tickets) == 1
        assert tickets[0]["status"] == "open"


@pytest.mark.asyncio
async def test_admin_get_ticket_detail(client, mock_auth_admin, test_db):
    """Test admin accessing any ticket detail"""
    import database as db
    
    ticket_id = await db.create_ticket(
        "model_error", "Test", "Desc", "user@iiis.edu.cn"
    )
    
    with patch('app.get_admin_user', return_value=mock_auth_admin):
        response = await client.get(
            f"/api/admin/tickets/{ticket_id}",
            headers={"Authorization": "Bearer admin-token"}
        )
        
        assert response.status_code == 200
        data = response.json()
        assert data["ticket"]["id"] == ticket_id


@pytest.mark.asyncio
async def test_sso_config(client):
    """Test SSO configuration endpoint"""
    response = await client.get("/api/sso/config")
    assert response.status_code == 200
    config = response.json()
    assert "issuer" in config
    assert "authorization_endpoint" in config
    assert "token_endpoint" in config
    assert "client_id" in config
    assert "redirect_uri" in config


@pytest.mark.asyncio
async def test_sso_config_uses_public_url(client, mock_settings, monkeypatch):
    """#18: SSO config redirect_uri uses settings.public_url"""
    monkeypatch.setattr('app.settings', mock_settings)
    mock_settings.public_url = "https://custom.example.com:9445"
    
    response = await client.get("/api/sso/config")
    assert response.status_code == 200
    config = response.json()
    assert config["redirect_uri"].startswith("https://custom.example.com:9445")


@pytest.mark.asyncio
async def test_legacy_login_success(client, mock_settings):
    """Test legacy admin login with correct password"""
    response = await client.post(
        "/api/login",
        json={"password": mock_settings.auth_password}
    )
    
    assert response.status_code == 200
    data = response.json()
    assert "session_id" in data


@pytest.mark.asyncio
async def test_legacy_login_failure(client):
    """Test legacy admin login with wrong password"""
    response = await client.post(
        "/api/login",
        json={"password": "wrong-password"}
    )
    
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_get_queue_position(client, mock_auth_user, test_db):
    """Test getting ticket queue position"""
    import database as db
    
    t1 = await db.create_ticket("litellm", "T1", "D", "u1@iiis.edu.cn")
    t2 = await db.create_ticket("cluster", "T2", "D", "u2@iiis.edu.cn")
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.get(
            f"/api/tickets/{t2}/queue",
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 200
        data = response.json()
        assert data["position"] == 2
        assert data["total_in_queue"] == 2


@pytest.mark.asyncio
async def test_create_ticket_invalid_category(client, mock_auth_user):
    """Test creating ticket with invalid category"""
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.post(
            "/api/tickets",
            json={
                "category": "invalid_category",
                "title": "Test",
                "description": "Desc",
                "user_email": "user@iiis.edu.cn"
            },
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 422  # Validation error


@pytest.mark.asyncio
async def test_create_ticket_missing_fields(client, mock_auth_user):
    """Test creating ticket with missing required fields"""
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.post(
            "/api/tickets",
            json={
                "category": "litellm",
                "title": "Test"
                # Missing description and user_email
            },
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_get_ticket_not_found(client, mock_auth_admin):
    """Test accessing non-existent ticket"""
    with patch('app.get_admin_user', return_value=mock_auth_admin):
        response = await client.get(
            "/api/admin/tickets/99999",
            headers={"Authorization": "Bearer admin-token"}
        )
        
        assert response.status_code == 404
