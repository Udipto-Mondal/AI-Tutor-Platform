"""
Multi-Modal Grading & Handwritten Answer Evaluation API Routes.
"""

import uuid
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone
from pydantic import BaseModel, Field
from fastapi import APIRouter, HTTPException, Request
from app.core.user import current_user, DEFAULT_USER

from app.models.schemas import (
    QuizSubmissionRequest, QuizGradeReport, QuestionGradeResult, QuestionType, UserQuestionAnswer
)
from app.services.vision.ocr_grader import grade_handwritten_submission, grade_mcq_or_short_answer
from app.services.ml.knowledge_tracing import knowledge_tracer
from app.db.storage import storage
from app.services.evidence import evidence_for
from app.core.logging_config import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/grading", tags=["Grading & Vision Evaluation"])

class DirectHandwrittenGradeRequest(BaseModel):
    image_base64: str = Field(..., min_length=20)
    question_text: str = Field(..., min_length=3, max_length=2000)
    topic: str = Field(default="Backpropagation & Gradients", min_length=1, max_length=256)
    expected_answer: str = Field(default="dL/dw_ij = (dL/dz_j) * (dz_j/dw_ij) = delta_j * a_i^(l-1)", max_length=2000)
    fallback_text: Optional[str] = Field(default=None, max_length=4000)

@router.post("/submit", response_model=QuizGradeReport)
def submit_and_grade_quiz(submission: QuizSubmissionRequest, request: Request):
    user = current_user(request)
    if user != DEFAULT_USER:
        submission.student_id = user          # each browser has its own Mastery history
    quiz = storage.get_quiz(submission.quiz_id)
    if not quiz:
        storage._seed_default_quiz_if_needed()
        quiz = storage.get_quiz(submission.quiz_id)
        
    if not quiz and submission.questions:
        from app.models.schemas import Quiz, QuizQuestion
        parsed = []
        for raw in submission.questions:
            try:
                parsed.append(QuizQuestion(**{"explanation": "", "expected_answer": "", "difficulty": "medium", **raw}))
            except Exception as e:
                logger.warning("Skipping unparseable question from browser: %s", e)
        if parsed:
            quiz = Quiz(id=submission.quiz_id, title="Quiz", created_at=datetime.now(timezone.utc),
                        doc_ids=[d for d in (submission.doc_ids or []) if storage.get_document(d)],
                        topics=list({q.topic for q in parsed}), questions=parsed)
    if not quiz:
        raise HTTPException(status_code=404, detail=f"Quiz {submission.quiz_id} not found")
        
    question_map = {q.id: q for q in quiz.questions}
    results: List[QuestionGradeResult] = []
    total_earned = 0.0
    max_possible = float(len(quiz.questions))
    total_time = 0.0
    weak_topics = []
    
    for ans in submission.answers:
        q = question_map.get(ans.question_id)
        if not q:
            continue
            
        total_time += ans.response_time_seconds
        
        if q.question_type == QuestionType.HANDWRITTEN_DERIVATION:
            if ans.handwritten_image_base64:
                res = grade_handwritten_submission(
                    image_base64=ans.handwritten_image_base64,
                    question=q,
                    fallback_text=ans.text_answer
                )
            else:
                res = grade_mcq_or_short_answer(q, ans.selected_option, ans.text_answer)
        else:
            res = grade_mcq_or_short_answer(q, ans.selected_option, ans.text_answer)
            
        ev = evidence_for(q, storage)
        res.source_passage, res.source_doc, res.source_section = ev["passage"], ev["doc_name"], ev["section"]
        results.append(res)
        total_earned += res.score
        if not res.is_correct or res.score < 0.6:
            weak_topics.append(q.topic)
            
    pct = round((total_earned / max_possible * 100.0) if max_possible > 0 else 0.0, 1)
    
    report = QuizGradeReport(
        submission_id=f"sub_{uuid.uuid4().hex[:8]}",
        quiz_id=submission.quiz_id,
        student_id=submission.student_id,
        graded_at=datetime.now(timezone.utc),
        overall_score=round(total_earned, 2),
        max_score=max_possible,
        percentage=pct,
        total_time_seconds=round(total_time, 1),
        question_results=results,
        weak_topics_flagged=list(set(weak_topics)),
        summary_feedback=f"Scored {total_earned:.1f}/{max_possible:.0f} ({pct}%). " + 
                         (f"Strong performance across concepts!" if pct >= 80 else f"Focus revision on flagged concepts: {', '.join(set(weak_topics))}.")
    )
    
    # Save submission report and update knowledge tracking model
    storage.save_submission(report)
    current_profile = storage.get_student_mastery(submission.student_id)
    updated_profile = knowledge_tracer.evaluate_submission_and_update_profile(report, current_profile,
                                                                            doc_ids=quiz.doc_ids)
    storage.save_student_mastery(updated_profile)
    logger.info(
        "Graded quiz '%s' for student '%s': %.2f/%.2f (%.1f%%), weak_topics=%s",
        submission.quiz_id,
        submission.student_id,
        report.overall_score,
        report.max_score,
        report.percentage,
        report.weak_topics_flagged,
    )
    
    return report

@router.post("/grade-handwritten-direct", response_model=QuestionGradeResult)
def grade_handwritten_direct(req: DirectHandwrittenGradeRequest):
    """Direct testing endpoint for handwriting canvas / photo upload."""
    from app.models.schemas import QuizQuestion, RubricItem, DifficultyLevel
    dummy_q = QuizQuestion(
        id=f"q_{uuid.uuid4().hex[:6]}",
        question_type=QuestionType.HANDWRITTEN_DERIVATION,
        topic=req.topic,
        difficulty=DifficultyLevel.MEDIUM,
        question_text=req.question_text,
        expected_answer=req.expected_answer,
        explanation="Step-by-step derivation check.",
        rubric=[
            RubricItem(criterion="Mathematical Formulation", points=0.4, description="Correct equations"),
            RubricItem(criterion="Step Accuracy", points=0.3, description="Correct substitutions"),
            RubricItem(criterion="Final Expression", points=0.3, description="Correct conclusion")
        ]
    )
    return grade_handwritten_submission(req.image_base64, dummy_q, req.fallback_text)
