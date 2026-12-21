"""iFarm clients: bearer JWT (HS256), as issued for the earlier iFarm API (iss ati-api-ifarm, aud ifarm-search)."""
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt

from .config import Settings, get_settings

bearer = HTTPBearer(auto_error=False, scheme_name="ifarmBearerAuth")


def require_ifarm_token(credentials: HTTPAuthorizationCredentials | None = Security(bearer),
                        settings: Settings = Depends(get_settings)) -> dict:
    if not credentials:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing Authorization header",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        return jwt.decode(credentials.credentials, settings.auth_jwt_secret_key,
                          algorithms=[settings.auth_jwt_algorithm], audience=settings.auth_jwt_audience,
                          issuer=settings.auth_jwt_issuer)
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired iFarm token",
                            headers={"WWW-Authenticate": "Bearer"})
