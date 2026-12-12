"""
Socratic Interactive AI Tutor API Routes.
"""

from fastapi import APIRouter
from app.models.schemas import SocraticTutorRequest, SocraticTutorResponse
from app.services.agent.socratic_tutor import run_socratic_tutor
from app.core.logging_config import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/tutor", tags=["Socratic AI Tutor Agent"])

@router.post("/chat", response_model=SocraticTutorResponse)
async def chat_with_tutor(request: SocraticTutorRequest):
    """Handle a Socratic tutor turn grounded in the student's uploaded study notes."""
    logger.info("Tutor chat request for student='%s', topic='%s'", request.student_id, request.current_topic)
    return run_socratic_tutor(request)
