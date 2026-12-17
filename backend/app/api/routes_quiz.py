"""
Quiz Generation & Management API Routes.
"""

from fastapi import APIRouter, HTTPException, Query, Request
from app.core.user import current_user, visible_doc_ids
from app.models.schemas import Quiz, QuizGenerationRequest
from app.services.rag.quiz_agent import create_quiz
from app.db.storage import storage
from app.core.logging_config import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/quiz", tags=["Quiz Generation Agent"])

@router.post("/generate", response_model=Quiz)
# Plain def (not async): FastAPI runs it in a worker thread, so a slow Gemini call
# cannot freeze the server and fail the host's health check.
def generate_quiz(request: QuizGenerationRequest, http: Request):
    """Generate an adaptive multi-format quiz grounded in indexed study notes."""
    try:
        user = current_user(http)
        quiz = create_quiz(request, allowed_doc_ids=visible_doc_ids(user), student_id=user)
        storage.save_quiz(quiz)
        logger.info("Generated quiz '%s' (%d questions, difficulty=%s)", quiz.id, len(quiz.questions), request.difficulty.value)
        return quiz
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.exception("Failed to generate quiz")
        raise HTTPException(status_code=500, detail=f"Failed to generate quiz: {str(e)}")

@router.get("/generate", response_model=Quiz)
def generate_quiz_get(
    num_questions: int = Query(default=5, ge=1, le=30),
    difficulty: str = "medium",
    include_handwritten: bool = True,
    doc_id: str = None
):
    from app.models.schemas import DifficultyLevel
    try:
        diff_enum = DifficultyLevel(difficulty.lower()) if difficulty.lower() in [d.value for d in DifficultyLevel] else DifficultyLevel.MEDIUM
    except Exception:
        diff_enum = DifficultyLevel.MEDIUM
        
    req = QuizGenerationRequest(
        doc_ids=[doc_id] if doc_id else None,
        num_questions=num_questions,
        difficulty=diff_enum,
        include_handwritten=include_handwritten
    )
    quiz = create_quiz(req)
    storage.save_quiz(quiz)
    return quiz

@router.get("/{quiz_id}", response_model=Quiz)
async def get_quiz(quiz_id: str):
    quiz = storage.get_quiz(quiz_id)
    if not quiz:
        raise HTTPException(status_code=404, detail="Quiz not found")
    return quiz
