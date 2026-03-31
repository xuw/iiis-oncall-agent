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
    keycloak_client_id: str = "litellm"
    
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
    
    # Database
    db_path: str = "oncall.db"


settings = Settings()
