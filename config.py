from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")
    
    # Anthropic API
    anthropic_api_key: str
    anthropic_base_url: str = "https://api.anthropic.com"
    
    # LiteLLM
    litellm_master_key: str = ""
    litellm_proxy_url: str = "https://router.ai.iiis.co:9443"
    
    # Auth
    auth_password: str
    keycloak_issuer: str = "https://sso.iiis.co:9443/realms/iiis"
    keycloak_client_id: str = "oncall"
    # SSO users with these emails get role="admin" (comma-separated or list)
    admin_emails: list[str] = []
    
    # SSH
    ssh_key_path: str = "/home/ec2-user/.ssh/iiis_ai"
    ssh_jump_host: str = "ailab@js.ai.iiis.co"
    ssh_jump_port: int = 9022
    
    # SMTP
    smtp_host: str
    smtp_port: int = 587
    smtp_user: str
    smtp_pass: str
    smtp_from: str
    admin_email: str
    
    # Rate limits
    max_tickets_per_minute: int = 5
    max_agent_runs_per_hour: int = 20
    
    # Agent constraints
    max_iterations: int = 100
    tool_timeout: int = 30
    ticket_timeout: int = 300  # 5 min
    
    # Agent model (#19: configurable instead of hardcoded)
    agent_model: str = "claude-sonnet-4-20250514"
    
    # CORS allowed origins (#2)
    allowed_origins: list[str] = ["https://p0.ai.iiis.co:9445"]
    
    # Public URL used in SSO redirect_uri (#18)
    public_url: str = "https://p0.ai.iiis.co:9445"
    
    # Database
    db_path: str = "oncall.db"


settings = Settings()
