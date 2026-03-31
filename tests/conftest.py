"""
Pytest fixtures for IIIS OnCall Agent tests
"""
import pytest
import asyncio
import tempfile
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import aiosqlite

# Test database setup
@pytest.fixture
async def test_db():
    """Create a temporary test database"""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.db', delete=False) as f:
        db_path = f.name
    
    # Set up test database
    os.environ['DB_PATH'] = db_path
    
    import database as db
    await db.init_db()
    
    yield db_path
    
    # Cleanup
    os.unlink(db_path)


@pytest.fixture
def mock_settings(monkeypatch):
    """Mock settings for testing"""
    from config import Settings
    
    test_settings = Settings(
        anthropic_api_key="sk-ant-test-key",
        anthropic_base_url="https://test.api",
        litellm_master_key="sk-test-key",
        litellm_proxy_url="https://test.litellm",
        auth_password="test-password",
        keycloak_issuer="https://test.sso",
        keycloak_client_id="test-client",
        admin_emails=["admin@iiis.edu.cn"],
        ssh_key_path="/tmp/test-key",
        ssh_jump_host="test@jump",
        ssh_jump_port=22,
        smtp_host="smtp.test",
        smtp_port=587,
        smtp_user="test@test",
        smtp_pass="test",
        smtp_from="test@test",
        admin_email="admin@test",
        max_iterations=10,
        tool_timeout=5,
        ticket_timeout=30,
        max_tickets_per_minute=5,
        db_path=os.environ.get('DB_PATH', 'test.db')
    )
    
    monkeypatch.setattr('config.settings', test_settings)
    monkeypatch.setattr('app.settings', test_settings)
    monkeypatch.setattr('agent.settings', test_settings)
    
    return test_settings


@pytest.fixture
def mock_auth_user():
    """Mock authenticated user"""
    return {
        "role": "user",
        "email": "test@iiis.edu.cn",
        "name": "Test User",
        "sub": "test-user-id"
    }


@pytest.fixture
def mock_auth_admin():
    """Mock authenticated admin"""
    return {
        "role": "admin",
        "email": "admin@iiis.edu.cn",
        "name": "Admin User",
        "sub": "admin-user-id"
    }


@pytest.fixture
def mock_anthropic_client(monkeypatch):
    """Mock Anthropic API client"""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.stop_reason = "end_turn"
    mock_response.content = [
        MagicMock(text="诊断完成，问题已解决。\n[RESOLVED]", type="text")
    ]
    mock_client.messages.create.return_value = mock_response
    
    def mock_anthropic_init(*args, **kwargs):
        return mock_client
    
    monkeypatch.setattr('anthropic.Anthropic', mock_anthropic_init)
    
    return mock_client


@pytest.fixture
def mock_execute_tool(monkeypatch):
    """Mock tool execution"""
    async def mock_tool(*args, **kwargs):
        return {"status": "ok", "result": "test result"}
    
    monkeypatch.setattr('tools.execute_tool', mock_tool)
    return mock_tool


@pytest.fixture
def mock_send_email(monkeypatch):
    """Mock email sending"""
    async def mock_email(*args, **kwargs):
        pass
    
    monkeypatch.setattr('app.send_email', mock_email)
    monkeypatch.setattr('app.send_confirmation_email', mock_email)
    monkeypatch.setattr('app.send_result_email', mock_email)
    
    return mock_email


@pytest.fixture
async def client(test_db, mock_settings, mock_send_email):
    """Create test client for FastAPI app"""
    from httpx import AsyncClient, ASGITransport
    from app import app
    
    # Disable lifespan events for testing
    app.router.lifespan_context = None
    
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test"
    ) as ac:
        yield ac


@pytest.fixture
def event_loop():
    """Create event loop for async tests"""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()
