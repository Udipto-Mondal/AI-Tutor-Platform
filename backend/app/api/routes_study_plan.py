"""
Personalized Adaptive Study Plan API Routes.
"""

from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, Request
from app.models.schemas import PersonalizedStudyPlan
from app.services.ml.study_plan import build_personalized_study_plan
from app.db.storage import storage
from app.core.user import current_user, visible_doc_ids, DEFAULT_USER
from app.core.logging_config import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/study-plan", tags=["Adaptive Study Plan"])


class ToggleTaskRequest(BaseModel):
    student_id: str
    task_id: str
    completed: bool


def _who(request: Request, student_id: str) -> str:
    user = current_user(request)
    return user if user != DEFAULT_USER else (student_id or DEFAULT_USER)


# Plain def: building flashcards may call Gemini, which must not block the event loop.
@router.post("/generate", response_model=PersonalizedStudyPlan)
def generate_study_plan(request: Request, student_id: str = DEFAULT_USER):
    who = _who(request, student_id)
    profile = storage.get_student_mastery(who)
    plan = build_personalized_study_plan(profile, doc_ids=visible_doc_ids(current_user(request)))
    storage.save_study_plan(plan)
    return plan


@router.get("/{student_id}", response_model=PersonalizedStudyPlan)
def get_study_plan(request: Request, student_id: str = DEFAULT_USER):
    who = _who(request, student_id)
    plan = storage.get_study_plan(who)
    profile = storage.get_student_mastery(who)
    stale = plan and sorted(plan.weak_topics) != sorted(profile.weak_topics) and profile.weak_topics
    if not plan or stale:
        plan = build_personalized_study_plan(profile, doc_ids=visible_doc_ids(current_user(request)))
        storage.save_study_plan(plan)
    return plan


@router.post("/task/toggle")
async def toggle_task_completion(req: ToggleTaskRequest, request: Request):
    who = _who(request, req.student_id)
    plan = storage.get_study_plan(who)
    if not plan:
        raise HTTPException(status_code=404, detail="Study plan not found")
    for task in plan.daily_schedule:
        if task.id == req.task_id:
            task.completed = req.completed
            storage.save_study_plan(plan)
            return {"success": True, "task_id": req.task_id, "completed": req.completed}
    raise HTTPException(status_code=404, detail="Task not found in plan")
