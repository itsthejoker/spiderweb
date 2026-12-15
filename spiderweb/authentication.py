from sqlalchemy.orm import joinedload

from spiderweb.models import AnonymousUser, User
from spiderweb.request import Request
from spiderweb.utils import generate_key


def _revoke_current_session(request: Request) -> None:
    """Delete the server-side session row for the request's current session key.

    Called before the session key is rotated on login/logout so that a
    retained pre-rotation cookie can no longer authenticate. The session
    model lives in the middleware module, so it is imported lazily to avoid
    an import cycle.
    """
    session_id = getattr(request, "_session", {}).get("id")
    if not session_id:
        return
    from spiderweb.middleware.sessions import Session

    db = request.server.get_db_session()
    try:
        db.query(Session).filter(Session.session_key == session_id).delete(
            synchronize_session=False
        )
        db.commit()
    finally:
        db.close()


def authenticate(
    request: Request, username: str = "", password: str = "", **kwargs
) -> User | None:
    if not username or not password:
        return None

    db = request.server.get_db_session()
    try:
        user = (
            db.query(User)
            .options(joinedload(User.permissions))
            .filter(User.username == username)
            .first()
        )
        if user and user.check_password(password) and user.is_active:
            return user
        return None
    finally:
        db.close()


def login(request: Request, user: User) -> None:
    if not user.is_active:
        return

    if not hasattr(request, "SESSION"):
        request.SESSION = {}

    # Rotate the session key on login to prevent session fixation: a session
    # ID known before authentication must not become authenticated. The old
    # session row is revoked server-side so the pre-login cookie is dead too.
    if hasattr(request, "_session"):
        _revoke_current_session(request)
        request._session["new_session"] = True
        request._session["id"] = generate_key()

    request.SESSION["_auth_user_id"] = str(user.id)
    if hasattr(request, "user"):
        request.user = user


def logout(request: Request) -> None:
    request.SESSION = {}
    if hasattr(request, "_session"):
        # Revoke the authenticated session server-side before rotating the
        # cookie; otherwise a retained old cookie keeps authenticating.
        _revoke_current_session(request)
        request._session["new_session"] = True
        request._session["id"] = generate_key()

    if hasattr(request, "user"):
        request.user = AnonymousUser()
