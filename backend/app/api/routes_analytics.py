"""
Learning Analytics & Student Knowledge Tracing API Routes.

The student is the caller's browser id (X-User-Id header); the student_id in the
path is only used by old clients that send no header.
"""

from fastapi import APIRouter, Request, HTTPException
from app.models.schemas import StudentMasteryReport
from app.db.storage import storage
from app.core.user import current_user, DEFAULT_USER

router = APIRouter(prefix="/analytics", tags=["Learning Analytics & Knowledge Tracing"])


def _who(request: Request, student_id: str) -> str:
    user = current_user(request)
    return user if user != DEFAULT_USER else (student_id or DEFAULT_USER)


@router.get("/mastery/{student_id}", response_model=StudentMasteryReport)
async def get_student_mastery_report(request: Request, student_id: str = DEFAULT_USER):
    return storage.get_student_mastery(_who(request, student_id))


@router.get("/mastery-radar", response_model=StudentMasteryReport)
async def get_mastery_radar(request: Request, student_id: str = DEFAULT_USER):
    return storage.get_student_mastery(_who(request, student_id))


@router.post("/mastery/restore", response_model=StudentMasteryReport)
async def restore_mastery(report: StudentMasteryReport, request: Request):
    """The free server forgets everything when it restarts. The browser keeps a copy of
    its own Mastery and sends it back here when the server has none for it."""
    user = current_user(request)
    if user == DEFAULT_USER:
        raise HTTPException(status_code=400, detail="X-User-Id header required")
    current = storage.get_student_mastery(user)
    if current.topic_breakdown:
        return current                     # the server's copy wins when it has one
    records = report.topic_breakdown[:100]
    for r in records:
        r.mastery_score = max(0.0, min(1.0, r.mastery_score))
        r.correct_count = max(0, min(r.correct_count, r.attempts_count))
    storage.save_student_mastery(report.model_copy(update={"student_id": user, "topic_breakdown": records}))
    return storage.get_student_mastery(user)


@router.get("/weak-topics")
async def get_weak_topics(request: Request, student_id: str = DEFAULT_USER):
    who = _who(request, student_id)
    report = storage.get_student_mastery(who)
    return {
        "student_id": who,
        "weak_topics": report.weak_topics,
        "recommended_focus": report.recommended_focus,
        "proficiency": report.overall_proficiency
    }
