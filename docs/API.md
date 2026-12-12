# API Reference

Base URL (local): `http://127.0.0.1:8000`
Interactive OpenAPI docs: `http://127.0.0.1:8000/docs`

All `/api/*` endpoints return JSON. Validation failures return HTTP `422 Unprocessable Entity` or `400 Bad Request`.

---

## 1. Health Check

### `GET /health`
Returns service liveness and version metadata.

**Response (`200 OK`)**
```json
{
  "status": "healthy",
  "service": "End-to-End AI Tutor Platform",
  "version": "1.0.0"
}
```

---

## 2. Documents & RAG Vault (`/api/documents`)

### `POST /api/documents/upload`
Uploads a study file (`.pdf`, `.md`, `.markdown`, `.txt`, `.docx`, `.doc`, max 20 MB), extracts text, chunks it with overlap, and indexes it in ChromaDB.

**Request (`multipart/form-data`)**
- `file`: Binary document file (e.g., `lecture_notes.pdf`)

**Response (`200 OK`)**
```json
{
  "success": true,
  "document": {
    "id": "doc_a1b2c3d4",
    "filename": "lecture_notes.pdf",
    "filepath": "data/uploads/lecture_notes.pdf",
    "file_type": "pdf",
    "size_bytes": 184320,
    "uploaded_at": "2026-12-12T12:00:00Z",
    "num_chunks": 14,
    "topics_covered": ["Backpropagation", "Activation Functions"]
  },
  "message": "Successfully ingested and indexed lecture_notes.pdf (14 chunks)."
}
```

**Error (`400 Bad Request` - Unsupported File)**
```json
{
  "detail": "Unsupported file type '.exe'. Allowed: .doc, .docx, .markdown, .md, .pdf, .txt"
}
```

### `GET /api/documents/list`
Lists all active documents currently stored in the Knowledge Vault.

**Response (`200 OK`)**
```json
[
  {
    "id": "doc_1234abcd",
    "filename": "deep_learning_neural_networks.md",
    "filepath": "data/sample_materials/deep_learning_neural_networks.md",
    "file_type": "md",
    "size_bytes": 4238,
    "uploaded_at": "2026-12-12T12:00:00Z",
    "num_chunks": 4,
    "topics_covered": ["Neural Network Architecture", "Backpropagation & Gradients"]
  }
]
```

### `GET /api/documents/{doc_id}/chunks`
Returns all ordered text chunks for a document.

**Response (`200 OK`)**
```json
[
  {
    "id": "doc_1234abcd_chunk_000",
    "doc_id": "doc_1234abcd",
    "doc_name": "deep_learning_neural_networks.md",
    "chunk_index": 0,
    "content": "Artificial Neural Networks learn by adjusting weights via gradient descent...",
    "metadata": {
      "doc_id": "doc_1234abcd",
      "doc_name": "deep_learning_neural_networks.md",
      "chunk_index": 0,
      "word_count": 320
    }
  }
]
```

### `DELETE /api/documents/{doc_id}`
Permanently deletes a document, its stored chunks, its ChromaDB vectors, and its uploaded file.

**Response (`200 OK`)**
```json
{
  "success": true,
  "message": "Document 'lecture_notes.pdf' permanently deleted.",
  "doc_id": "doc_a1b2c3d4"
}
```

### `POST /api/documents/load-sample`
Reloads built-in sample notes from `data/sample_materials/` (skipping any previously deleted by the user).

**Response (`200 OK`)**
Returns a JSON array of `DocumentInfo` objects (same schema as `GET /api/documents/list`).

---

## 3. Quiz Generation (`/api/quiz`)

### `POST /api/quiz/generate`
Generates an adaptive quiz (MCQs, short answers, and handwritten derivation prompts) from retrieved document chunks.

**Request (`application/json`)**
```json
{
  "doc_ids": ["doc_1234abcd"],
  "topics": ["Backpropagation & Gradients"],
  "num_questions": 5,
  "difficulty": "medium",
  "include_handwritten": true
}
```
Constraints: `num_questions` between `1` and `30`; `difficulty` in `["easy", "medium", "hard"]`.

**Response (`200 OK`)**
```json
{
  "id": "quiz_9f8e7d6c",
  "title": "Quiz — Deep Learning Neural Networks",
  "created_at": "2026-12-12T12:05:00Z",
  "doc_ids": ["doc_1234abcd"],
  "topics": ["Backpropagation & Gradients"],
  "time_limit_minutes": 15,
  "questions": [
    {
      "id": "q_11aa22",
      "question_type": "mcq",
      "topic": "Backpropagation & Gradients",
      "difficulty": "medium",
      "question_text": "Which activation function suffers most from vanishing gradients for large |z|?",
      "options": [
        { "key": "A", "text": "ReLU" },
        { "key": "B", "text": "Sigmoid" },
        { "key": "C", "text": "Leaky ReLU" },
        { "key": "D", "text": "Identity" }
      ],
      "correct_option": "B",
      "expected_answer": "B: Sigmoid",
      "explanation": "Sigmoid derivative approaches 0 as |z| grows.",
      "rubric": null,
      "source_chunks": []
    }
  ]
}
```

### `GET /api/quiz/generate`
Query-parameter shortcut for quiz generation (`num_questions`, `difficulty`, `include_handwritten`, `doc_id`).

**Example Request:** `GET /api/quiz/generate?num_questions=5&difficulty=medium&include_handwritten=true`

**Response (`200 OK`):** Same `Quiz` object as `POST /api/quiz/generate`.

### `GET /api/quiz/{quiz_id}`
Retrieves a previously generated quiz by ID.

**Response (`200 OK`):** `Quiz` object (or `404 Not Found`).

---

## 4. Multimodal Grading & Vision (`/api/grading`)

### `POST /api/grading/submit`
Grades all answers in a quiz submission (MCQs, short text answers, and base64 handwritten canvas/photo answers), runs the Knowledge Tracing model to update weak-topic probabilities, and saves the report.

**Request (`application/json`)**
```json
{
  "quiz_id": "quiz_demo_01",
  "student_id": "default_student",
  "answers": [
    {
      "question_id": "q_01",
      "selected_option": null,
      "text_answer": "dL/dw = (dL/dz) * (dz/dw) = delta * a",
      "handwritten_image_base64": "data:image/png;base64,iVBORw0KGgo...",
      "response_time_seconds": 42.0
    },
    {
      "question_id": "q_02",
      "selected_option": "B",
      "text_answer": null,
      "handwritten_image_base64": null,
      "response_time_seconds": 12.0
    }
  ]
}
```

**Response (`200 OK`)**
```json
{
  "submission_id": "sub_4a5b6c7d",
  "quiz_id": "quiz_demo_01",
  "student_id": "default_student",
  "graded_at": "2026-12-12T12:10:00Z",
  "overall_score": 1.85,
  "max_score": 4.0,
  "percentage": 46.2,
  "total_time_seconds": 54.0,
  "question_results": [
    {
      "question_id": "q_01",
      "question_type": "handwritten_derivation",
      "topic": "Backpropagation & Gradients",
      "is_correct": true,
      "score": 0.85,
      "max_score": 1.0,
      "extracted_text": "dL/dw = (dL/dz) * (dz/dw) = delta * a",
      "feedback": "Excellent work! Your handwritten derivation clearly demonstrates Backpropagation & Gradients principles.",
      "rubric_breakdown": [
        {
          "criterion": "Application of Chain Rule",
          "max_points": 0.35,
          "earned_points": 0.32,
          "passed": true,
          "feedback": "Demonstrated proficiency on Application of Chain Rule."
        }
      ],
      "misconceptions_detected": [],
      "remedial_tip": null
    }
  ],
  "weak_topics_flagged": ["Convolutional Neural Networks"],
  "summary_feedback": "Scored 1.9/4 (46.2%). Focus revision on flagged concepts: Convolutional Neural Networks."
}
```

### `POST /api/grading/grade-handwritten-direct`
Standalone endpoint for grading a single handwritten canvas drawing or notebook photo against a prompt and expected formula.

**Request (`application/json`)**
```json
{
  "image_base64": "data:image/png;base64,iVBORw0KGgo...",
  "question_text": "Derive the gradient of loss with respect to weights using the chain rule.",
  "topic": "Backpropagation & Gradients",
  "expected_answer": "dL/dw_ij = (dL/dz_j) * (dz_j/dw_ij) = delta_j * a_i^(l-1)",
  "fallback_text": "dL/dw = delta * a"
}
```

**Response (`200 OK`)**
Returns a single `QuestionGradeResult` object.

---

## 5. Learning Analytics & Knowledge Tracing (`/api/analytics`)

### `GET /api/analytics/mastery/{student_id}`
Returns topic-by-topic mastery scores, attempt counts, and weak-topic risk predictions from the ML model.

**Response (`200 OK`)**
```json
{
  "student_id": "default_student",
  "overall_proficiency": 0.68,
  "topic_breakdown": [
    {
      "topic": "Backpropagation & Gradients",
      "mastery_score": 0.42,
      "attempts_count": 4,
      "correct_count": 1,
      "predicted_weak_risk": 0.58,
      "status": "Needs Remediation",
      "last_reviewed": "2026-12-12T12:10:00Z"
    }
  ],
  "weak_topics": ["Backpropagation & Gradients"],
  "recommended_focus": "Backpropagation & Gradients",
  "learning_velocity": 1.25
}
```

### `GET /api/analytics/mastery-radar`
Alias taking optional query parameter `?student_id=default_student`, returning the same `StudentMasteryReport`.

### `GET /api/analytics/weak-topics`
Returns a lightweight summary of flagged weak topics (`?student_id=default_student`).

**Response (`200 OK`)**
```json
{
  "student_id": "default_student",
  "weak_topics": ["Backpropagation & Gradients"],
  "recommended_focus": "Backpropagation & Gradients",
  "proficiency": 0.68
}
```

---

## 6. Adaptive Study Plan (`/api/study-plan`)

### `POST /api/study-plan/generate?student_id=default_student`
Generates and persists a multi-day remediation schedule and active-recall flashcards based on current weak topics.

**Response (`200 OK`)**
```json
{
  "plan_id": "plan_8c9d0e1f",
  "student_id": "default_student",
  "generated_at": "2026-12-12T12:12:00Z",
  "weak_topics": ["Backpropagation & Gradients"],
  "daily_schedule": [
    {
      "id": "task_1a2b3c",
      "day_number": 1,
      "topic": "Backpropagation & Gradients",
      "task_type": "concept_review",
      "title": "Master Core Concept: Backpropagation & Gradients",
      "description": "Read course notes on Backpropagation & Gradients. Pay special attention to definitions, assumptions, and derivation steps.",
      "duration_minutes": 25,
      "completed": false
    }
  ],
  "recommended_flashcards": [
    {
      "id": "fc_4d5e6f",
      "topic": "Backpropagation & Gradients",
      "front_prompt": "What is the Chain Rule formula used to compute dL/dw_ij?",
      "back_solution": "dL/dw_ij = (dL/dz_j) * (dz_j/dw_ij) = delta_j * a_i^(l-1)",
      "difficulty": "Medium"
    }
  ],
  "encouragement_note": "You are making steady progress! Focusing 20-30 minutes daily on Backpropagation & Gradients will bring your mastery above 85%."
}
```

### `GET /api/study-plan/{student_id}`
Fetches the student's current study plan (auto-generates one if none exists).

### `POST /api/study-plan/task/toggle`
Marks a study task completed or incomplete.

**Request (`application/json`)**
```json
{
  "student_id": "default_student",
  "task_id": "task_1a2b3c",
  "completed": true
}
```

**Response (`200 OK`)**
```json
{
  "success": true,
  "task_id": "task_1a2b3c",
  "completed": true
}
```

---

## 7. Socratic AI Tutor (`/api/tutor`)

### `POST /api/tutor/chat`
Handles a conversational turn with Leo, retrieving relevant RAG chunks and returning guided hints and citations.

**Request (`application/json`)**
```json
{
  "student_id": "default_student",
  "message": "Why does sigmoid cause vanishing gradients?",
  "current_topic": "Activation Functions",
  "chat_history": []
}
```

**Response (`200 OK`)**
```json
{
  "reply": "Great question! Let's break down this concept step-by-step using your uploaded notes...",
  "hints_provided": [
    "Hint 1: Check the introductory sections from your uploaded material.",
    "Hint 2: Focus on the main characters, definitions, or equations."
  ],
  "citations": [
    "deep_learning_neural_networks.md (Chunk #1)"
  ],
  "follow_up_question": "What do you think happens when you multiply numbers <= 0.25 across 10 layers?"
}
```

---

## 8. MLOps & Experiment Tracking (`/api/mlops`)

### `GET /api/mlops/experiments`
Returns MLflow experiment comparison metrics (Accuracy, Precision, Recall, F1, ROC-AUC) and available plot artifacts.

**Response (`200 OK`)**
```json
{
  "status": "active",
  "experiment_name": "AI_Tutor_Weak_Topic_Knowledge_Tracing",
  "tracking_uri": "mlruns",
  "best_model": "Hist_Gradient_Boosting",
  "best_f1": 0.9270435446906035,
  "runs": [
    {
      "model_name": "Logistic_Regression",
      "accuracy": 0.8633,
      "precision": 0.8887,
      "recall": 0.9281,
      "f1_score": 0.9080,
      "roc_auc": 0.9304
    },
    {
      "model_name": "Hist_Gradient_Boosting",
      "accuracy": 0.8939,
      "precision": 0.9260,
      "recall": 0.9281,
      "f1_score": 0.9270,
      "roc_auc": 0.9597
    }
  ],
  "artifacts_available": [
    "Random_Forest_confusion_matrix.png",
    "Hist_Gradient_Boosting_confusion_matrix.png",
    "Random_Forest_roc_curve.png"
  ]
}
```
