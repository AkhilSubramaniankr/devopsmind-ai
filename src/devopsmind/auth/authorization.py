from collections.abc import Mapping


class AuthorizationError(PermissionError):
    pass


def require_authenticated(context: Mapping[str, object]) -> str:
    user_id = context.get("user_id")
    if not isinstance(user_id, str) or not user_id:
        raise AuthorizationError("Authentication required")
    return user_id


def require_admin(context: Mapping[str, object]) -> str:
    user_id = require_authenticated(context)
    if context.get("role") != "admin":
        raise AuthorizationError("Administrator access required")
    return user_id
