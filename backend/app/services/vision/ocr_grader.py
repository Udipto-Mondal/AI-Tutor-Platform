"""
Handwritten Answer OCR & Grading Engine.

Pipeline:
  1. Measure how much ink is on the page. A blank page scores 0.
  2. Read the handwriting with Gemini vision (server-side key), or use the
     student's own typed transcription/correction if they supplied one.
  3. Mark the transcription against the question's reference answer.

If neither a vision model nor a typed transcription is available, the answer is
returned as "needs review" with score 0. The grader never invents a transcription.
"""

import re
from typing import Any, Dict, List, Optional

import numpy as np
from PIL import ImageOps

from app.models.schemas import QuizQuestion, QuestionGradeResult, QuestionType, RubricItem
from app.services.vision.preprocessor import decode_base64_image
from app.services.llm import generate_json, llm_available
from app.services.text_grading import grade_text_answer

BLANK_INK_RATIO = 0.003  # below 0.3% of pixels differing from the background = blank page


def measure_ink(image_base64: str) -> Dict[str, Any]:
    """Fraction of pixels that differ clearly from the page background (works for dark canvas or white paper)."""
    try:
        img = decode_base64_image(image_base64)
    except Exception:
        return {"ok": False, "ink_ratio": 0.0}
    gray = np.asarray(ImageOps.grayscale(img), dtype=np.int16)
    background = int(np.median(gray))
    ink = np.abs(gray - background) > 60
    return {"ok": True, "ink_ratio": float(ink.mean()), "width": img.width, "height": img.height}


def extract_handwriting_with_gemini_vision(image_base64: str, question_context: str) -> Optional[Dict[str, Any]]:
    if not llm_available():
        return None
    try:
        pil_img = decode_base64_image(image_base64)
    except Exception:
        return None
    data = generate_json(f"""Transcribe the handwriting in this image exactly as written, including any maths.
The student was answering: "{question_context[:600]}"
Do not correct mistakes and do not add anything that is not written. If there is no legible writing, use an empty string.
Reply ONLY with JSON: {{"transcription": "<verbatim text>", "legible": true|false}}""", image=pil_img)
    return data if isinstance(data, dict) else None


def _rubric_breakdown(rubric: List[RubricItem], ratio: float, missing: List[str]) -> List[Dict[str, Any]]:
    out = []
    for item in rubric:
        earned = round(item.points * ratio, 2)
        passed = earned >= item.points * 0.6
        out.append({
            "criterion": item.criterion,
            "max_points": item.points,
            "earned_points": earned,
            "passed": bool(passed),
            "feedback": "Covered." if passed else (
                "Not fully covered" + (f": check {', '.join(missing[:3])}." if missing else ".")),
        })
    return out


def grade_handwritten_submission(
    image_base64: str,
    question: QuizQuestion,
    fallback_text: Optional[str] = None
) -> QuestionGradeResult:
    rubric = question.rubric or [
        RubricItem(criterion="Conceptual Correctness", points=0.5, description="Core concepts present"),
        RubricItem(criterion="Mathematical/Logical Accuracy", points=0.5, description="Accurate execution"),
    ]
    typed = (fallback_text or "").strip()
    ink = measure_ink(image_base64)
    is_blank = ink["ink_ratio"] < BLANK_INK_RATIO

    def result(score: float, extracted: str, feedback: str, misconceptions: List[str],
               missing: List[str], remedial: Optional[str]) -> QuestionGradeResult:
        return QuestionGradeResult(
            question_id=question.id,
            question_type=question.question_type,
            topic=question.topic,
            is_correct=bool(score >= 0.65),
            score=round(score, 2),
            max_score=1.0,
            extracted_text=extracted,
            feedback=feedback,
            rubric_breakdown=_rubric_breakdown(rubric, score, missing),
            misconceptions_detected=misconceptions,
            remedial_tip=remedial,
        )

    # 1. Work out what the student wrote. A typed correction from the student always wins.
    source = None
    transcription = ""
    if typed:
        transcription, source = typed, "student transcription"
    elif not ink["ok"]:
        return result(0.0, "", "The image could not be opened. Please upload a PNG or JPG photo of your answer.",
                      ["Unreadable image"], [], None)
    elif is_blank:
        return result(0.0, "", "No handwriting was found on the page, so this answer scores 0.",
                      ["Blank answer"], [], f"Expected: {question.expected_answer[:300]}")
    else:
        vision = extract_handwriting_with_gemini_vision(image_base64, question.question_text)
        if vision is not None:
            transcription = str(vision.get("transcription", "")).strip()
            source = "AI handwriting reader"
            if not transcription:
                return result(0.0, "", "The handwriting reader could not find legible writing. "
                              "Type what you wrote in the correction box and grade again.",
                              ["Illegible answer"], [], None)
        else:
            return result(0.0, "", "Handwriting recognition is not configured on this server, so the answer "
                          "could not be read. Type what you wrote in the correction box to have it marked.",
                          ["Needs manual review"], [], None)

    # 2. Mark the transcription against the reference answer.
    marked = grade_text_answer(question.question_text, transcription, question.expected_answer, question.source_text)
    score = marked["score"]
    feedback = f"Read by {source}. {marked['feedback']}"
    if source == "AI handwriting reader":
        feedback += " If the transcription is wrong, correct it and grade again."
    return result(
        score, transcription, feedback,
        [] if score >= 0.65 else [f"Missing: {m}" for m in marked["missing"][:3]],
        marked["missing"],
        None if score >= 0.65 else f"Compare with: {question.expected_answer[:300]}",
    )


def grade_mcq_or_short_answer(
    question: QuizQuestion,
    selected_option: Optional[str],
    text_answer: Optional[str]
) -> QuestionGradeResult:
    if question.question_type == QuestionType.MCQ:
        user_opt = (selected_option or "").strip().upper()
        correct_opt = (question.correct_option or "").strip().upper()
        is_correct = bool(user_opt) and user_opt == correct_opt
        score = 1.0 if is_correct else 0.0
        if not user_opt:
            feedback = f"No option selected. The correct answer is {question.correct_option}. {question.explanation}"
        elif is_correct:
            feedback = "Correct! " + question.explanation
        else:
            feedback = f"Incorrect. Correct answer is {question.correct_option}. {question.explanation}"
        return QuestionGradeResult(
            question_id=question.id,
            question_type=question.question_type,
            topic=question.topic,
            is_correct=is_correct,
            score=score,
            max_score=1.0,
            extracted_text=f"Selected Option: {user_opt or '-'}",
            feedback=feedback,
            misconceptions_detected=[] if is_correct else [f"Misidentified core concept in {question.topic}"],
            remedial_tip=None if is_correct else question.explanation,
        )

    # Short answer (and handwritten questions answered by typing)
    ans = (text_answer or "").strip()
    marked = grade_text_answer(question.question_text, ans, question.expected_answer, question.source_text)
    score = marked["score"]
    is_correct = bool(score >= 0.65)
    return QuestionGradeResult(
        question_id=question.id,
        question_type=question.question_type,
        topic=question.topic,
        is_correct=is_correct,
        score=score,
        max_score=1.0,
        extracted_text=ans,
        feedback=marked["feedback"],
        rubric_breakdown=_rubric_breakdown(question.rubric, score, marked["missing"]) if question.rubric else None,
        misconceptions_detected=[] if is_correct else [f"Missing: {m}" for m in marked["missing"][:3]],
        remedial_tip=None if is_correct else f"Compare with: {question.expected_answer[:300]}",
    )
