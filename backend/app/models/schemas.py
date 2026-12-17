from typing import List, Dict, Optional, Any, Union
from pydantic import BaseModel, Field
from datetime import datetime
from enum import Enum

class QuestionType(str, Enum):
    MCQ = "mcq"
    SHORT_ANSWER = "short_answer"
    HANDWRITTEN_DERIVATION = "handwritten_derivation"

class DifficultyLevel(str, Enum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"

# --- Document & Ingestion Models ---
class DocumentChunk(BaseModel):
    id: str
    doc_id: str
    doc_name: str
    chunk_index: int
    content: str
    metadata: Dict[str, Any] = {}

class DocumentInfo(BaseModel):
    id: str
    filename: str
    filepath: str
    file_type: str
    size_bytes: int
    uploaded_at: datetime
    num_chunks: int
    topics_covered: List[str] = []
    owner_id: Optional[str] = None      # None = shared sample, readable by everyone
    text_source: Optional[str] = None   # "ocr" when the text was read from page images

class IngestionResponse(BaseModel):
    success: bool
    document: DocumentInfo
    message: str
    ocr_started: bool = False   # True when the PDF's text layer is broken and Gemini is reading the pages

# --- Quiz Generation Models ---
class QuestionOption(BaseModel):
    key: str  # A, B, C, D
    text: str

class RubricItem(BaseModel):
    criterion: str
    points: float
    description: str

class QuizQuestion(BaseModel):
    id: str
    question_type: QuestionType
    topic: str
    difficulty: DifficultyLevel
    question_text: str
    options: Optional[List[QuestionOption]] = None  # For MCQ
    correct_option: Optional[str] = None  # For MCQ
    expected_answer: str
    explanation: str
    rubric: Optional[List[RubricItem]] = None  # For Short answer & Handwritten
    source_chunks: List[str] = []
    source_text: Optional[str] = None   # the passage of the notes this question came from (used for marking)

class Quiz(BaseModel):
    id: str
    title: str
    created_at: datetime
    doc_ids: List[str]
    topics: List[str]
    questions: List[QuizQuestion]
    time_limit_minutes: int = 15
    weak_focus: List[str] = []   # the student's weak topics this quiz gives extra attention to

class QuizGenerationRequest(BaseModel):
    doc_ids: Optional[List[str]] = None
    topics: Optional[List[str]] = None
    num_questions: int = Field(default=5, ge=1, le=30, description="Number of questions to generate (1-30)")
    difficulty: DifficultyLevel = DifficultyLevel.MEDIUM
    include_handwritten: bool = True
    # Text of a document that only lives in the browser (too big for the server, or uploaded
    # before a server restart wiped its disk). Used when doc_ids are unknown to the server.
    context_text: Optional[str] = Field(default=None, max_length=60000)
    doc_name: Optional[str] = Field(default=None, max_length=256)

# --- Submission & Grading Models ---
class UserQuestionAnswer(BaseModel):
    question_id: str = Field(..., min_length=1, max_length=128)
    selected_option: Optional[str] = Field(default=None, max_length=16)
    text_answer: Optional[str] = Field(default=None, max_length=8000)
    handwritten_image_base64: Optional[str] = None
    response_time_seconds: float = Field(default=30.0, ge=0.0, le=3600.0)

class QuizSubmissionRequest(BaseModel):
    quiz_id: str = Field(..., min_length=1, max_length=128)
    student_id: str = Field(default="default_student", min_length=1, max_length=128)
    answers: List[UserQuestionAnswer] = Field(..., min_length=1)
    # The quiz itself, sent by the browser so grading still works after a server restart
    # (the free host wipes stored quizzes) or for a quiz the browser generated offline.
    questions: Optional[List[Dict[str, Any]]] = Field(default=None, max_length=30)  # validated one by one
    doc_ids: Optional[List[str]] = Field(default=None, max_length=10)  # the quiz's source documents

class QuestionGradeResult(BaseModel):
    question_id: str
    question_type: QuestionType
    topic: str
    is_correct: bool
    score: float  # 0.0 to 1.0 (or normalized)
    max_score: float = 1.0
    extracted_text: Optional[str] = None  # OCR transcription if handwritten
    feedback: str
    rubric_breakdown: Optional[List[Dict[str, Any]]] = None
    misconceptions_detected: List[str] = []
    remedial_tip: Optional[str] = None
    # Where the answer comes from in the student's notes (shown with the feedback)
    source_passage: Optional[str] = None
    source_doc: Optional[str] = None
    source_section: Optional[str] = None

class QuizGradeReport(BaseModel):
    submission_id: str
    quiz_id: str
    student_id: str
    graded_at: datetime
    overall_score: float
    max_score: float
    percentage: float
    total_time_seconds: float
    question_results: List[QuestionGradeResult]
    weak_topics_flagged: List[str] = []
    summary_feedback: str

# --- Knowledge Tracing & Analytics Models ---
class TopicMasteryRecord(BaseModel):
    topic: str
    mastery_score: float  # 0.0 to 1.0
    attempts_count: int
    correct_count: int
    predicted_weak_risk: float  # probability of failure
    status: str  # "Mastered", "In Progress", "Needs Review"
    last_reviewed: Optional[datetime] = None
    doc_ids: List[str] = []  # documents this topic was quizzed from (keeps flashcards on the right notes)

class StudentMasteryReport(BaseModel):
    student_id: str
    overall_proficiency: float
    topic_breakdown: List[TopicMasteryRecord]
    weak_topics: List[str]
    recommended_focus: str
    learning_velocity: float

# --- Study Plan & Remediation Models ---
class Flashcard(BaseModel):
    id: str
    topic: str
    front_prompt: str
    back_solution: str
    difficulty: str

class StudyTask(BaseModel):
    id: str
    day_number: int
    topic: str
    task_type: str  # "concept_review", "handwritten_practice", "quiz"
    title: str
    description: str
    duration_minutes: int
    completed: bool = False
    reason: Optional[str] = None            # why this topic is in the plan ("You got 3 of your last 4 wrong…")
    source_doc_id: Optional[str] = None     # the part of the student's notes to read
    source_doc: Optional[str] = None
    source_section: Optional[str] = None
    source_passage: Optional[str] = None

class PersonalizedStudyPlan(BaseModel):
    plan_id: str
    student_id: str
    generated_at: datetime
    weak_topics: List[str]
    daily_schedule: List[StudyTask]
    recommended_flashcards: List[Flashcard]
    encouragement_note: str

# --- Socratic Tutor Models ---
class ChatMessage(BaseModel):
    role: str  # "user", "assistant", "system"
    content: str
    timestamp: Optional[datetime] = None

class SocraticTutorRequest(BaseModel):
    student_id: str = Field(default="default_student", min_length=1, max_length=128)
    message: str = Field(..., min_length=1, max_length=4000)
    current_topic: Optional[str] = Field(default=None, max_length=256)
    context_chunks: Optional[List[str]] = None
    doc_ids: Optional[List[str]] = None  # restrict retrieval to these documents (the one open in the UI)
    doc_name: Optional[str] = Field(default=None, max_length=256)
    chat_history: List[ChatMessage] = []

class SocraticTutorResponse(BaseModel):
    reply: str
    hints_provided: List[str] = []
    citations: List[str] = []
    follow_up_question: Optional[str] = None
