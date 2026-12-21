"""Settings (env prefix IFARM_). See .env.example."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IFARM_", env_file=".env", extra="ignore")

    # --- iFarm clients: bearer JWT (HS256), the same tokens the earlier iFarm API issued ---
    auth_jwt_secret_key: str
    auth_jwt_algorithm: str = "HS256"
    auth_jwt_issuer: str = "ati-api-ifarm"
    auth_jwt_audience: str = "ifarm-search"

    # --- Farmer Registry Partner API ---
    partner_api_url: str = "http://partner-api:8000"
    # The partner as registered in Partner Management, and the key it signs with.
    sender_id: str = "ifarm-partner"
    signing_kid: str
    signing_private_key_pem: str  # PEM; may be on one line with literal \n
    intake_data_model: str = "IFARM_TO_FARMER_INTAKE"
    receiver_id: str = "farmer-registry"
    registry_timeout_seconds: float = 120.0

    # --- Master Data (locations), client-credentials token ---
    master_data_url: str = "http://master-data-api:8000"
    master_data_token_url: str | None = None
    master_data_client_id: str | None = None
    master_data_client_secret: str | None = None
    geo_cache_seconds: int = 3600

    # --- this service's ledger of submissions ---
    database_url: str = "postgresql+asyncpg://ifarm:ifarm@ifarm-postgres:5432/ifarm"
    retry_interval_seconds: int = 60
    pull_page_size: int = 100


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
