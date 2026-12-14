"""
Who is calling.

Each browser gets its own anonymous id (created on first visit and kept in
localStorage) and sends it as the X-User-Id header. Documents, quizzes,
Mastery and study plans are kept per id, so visitors no longer see or delete
each other's work. Documents with no owner are shared samples: everyone can
read them, and only a request carrying the ADMIN_TOKEN can delete them.
"""

import hmac
import os
import re
from typing import List, Optional

from fastapi import Request

DEFAULT_USER = "default_student"
_USER_RE = re.compile(r"^u_[A-Za-z0-9_-]{8,64}$")


def current_user(request: Optional[Request]) -> str:
    if request is None:
        return DEFAULT_USER
    uid = (request.headers.get("X-User-Id") or "").strip()
    return uid if _USER_RE.match(uid) else DEFAULT_USER


def is_admin(request: Optional[Request]) -> bool:
    token = os.getenv("ADMIN_TOKEN", "")
    sent = (request.headers.get("X-Admin-Token") or "") if request is not None else ""
    return bool(token) and hmac.compare_digest(token, sent)


def can_read(doc, user: str) -> bool:
    owner = getattr(doc, "owner_id", None)
    return owner is None or owner == user


def can_delete(doc, user: str, admin: bool) -> bool:
    owner = getattr(doc, "owner_id", None)
    if admin:
        return True
    return owner is not None and owner == user


def visible_doc_ids(user: str) -> List[str]:
    from app.db.storage import storage
    return [d.id for d in storage.get_all_documents() if can_read(d, user)]
