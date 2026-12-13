"""FastAPI dependency providers for authentication, RBAC, and tenant context."""

from apps.api.dependencies.auth import AuthContext, get_current_context, require_role

__all__ = ["AuthContext", "get_current_context", "require_role"]
