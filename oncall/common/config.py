from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings shared by all services. Read from environment variables (or .env)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    log_level: str = "INFO"
    metrics_port: int = 9100  # /metrics port for workers without HTTP

    # Infrastructure
    nats_url: str = "nats://localhost:4222"
    database_url: str = "postgresql://oncall:oncall@localhost:5432/oncall"
    redis_url: str = "redis://localhost:6379/0"

    # Platform services
    llm_gateway_url: str = "http://localhost:8082"
    tool_gateway_url: str = "http://localhost:8083"
    knowledge_url: str = "http://localhost:8084"
    demo_app_url: str = "http://localhost:8090"
    public_web_url: str = "http://localhost:8080"

    # LLM (Claude). With an empty key the LLM gateway reports disabled and agents run in heuristic mode.
    anthropic_api_key: str = ""
    llm_model: str = "claude-opus-5-5"
    llm_effort: str = "medium"  # low | medium | high | xhigh | max
    llm_max_tokens: int = 8000
    llm_daily_token_budget: int = 2_000_000
    llm_cache_ttl_seconds: int = 3600

    # Observability sources
    prometheus_url: str = "http://localhost:9090"
    loki_url: str = "http://localhost:3100"
    github_token: str = ""
    github_repo: str = ""  # owner/repo

    # Notifications
    slack_webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Knowledge service
    runbooks_dir: str = "knowledge/runbooks"

    # Orchestrator
    agent_timeout_seconds: int = 180
    agent_concurrency: int = 4


settings = Settings()
