# Leo+ — End-to-End AI Tutor Platform

An end-to-end multimodal AI tutoring web application that ingests a student's own study notes, generates grounded multi-format quizzes, grades typed and handwritten answers, predicts weak topics using an MLflow-tracked classifier, and builds a personalized remediation plan.

- **Repository:** https://github.com/Udipto-Mondal/AI-Tutor-Platform
- **Live Application (Vercel):** https://ai-tutor-platform-peach.vercel.app
- **Backend API (Render):** https://ai-tutor-backend-zaqo.onrender.com
- **API Documentation:** [docs/API.md](docs/API.md) (and interactive Swagger at `/docs` when running the backend)
- **AI Usage Disclosure:** [ai_usage.md](ai_usage.md)

> **Deployment Note:** The Vercel frontend proxies `/api/*` and `/static/*` requests to the Render FastAPI backend (`https://ai-tutor-backend-zaqo.onrender.com`). Note that Render's free instance spins down after inactivity, so the first API request after idle time may take ~50 seconds to wake up.

---

## 1. Problem Statement & Target Users

### The Problem
Students already collect large amounts of course material (lecture slides, PDFs, Markdown notes), yet turning those notes into effective self-testing and knowing what to revise next remains slow and fragmented:
- Creating flashcards or practice questions manually takes significant time.
- General-purpose chatbots often drift outside the student's syllabus, invent answers without citations, and do not track historical weaknesses across attempts.
- Standard quiz platforms only accept multiple-choice or typed text, ignoring handwritten mathematical derivations and notebook photos.

### Target Users
- University and high-school STEM students (especially Computer Science and Engineering courses) studying from PDFs, lecture notes, and handwritten derivations.
- Self-learners who want source-grounded quizzes and targeted revision schedules rather than generic study tips.

### Functional Requirements
1. **Document Ingestion & Retrieval (RAG):** Users can upload `.pdf`, `.md`, `.txt`, and `.docx` files; the backend validates, chunks, indexes them in ChromaDB, and supports inspection and permanent deletion.
2. **Adaptive Quiz Generation:** Users can generate customizable quizzes (multiple choice, short answer, and handwritten derivation prompts) grounded in selected documents or topics.
3. **Multimodal Answer Grading:** Users can submit typed answers, draw derivations on an HTML5 canvas, or upload notebook photos; the backend runs image preprocessing, PyTorch CNN feature analysis, optional Gemini Vision OCR, and rubric-based partial-credit grading.
4. **Weak-Topic Prediction & Experiment Tracking:** Every graded attempt updates topic mastery and feeds an MLflow-tracked `HistGradientBoostingClassifier` (benchmarked against `LogisticRegression` and `RandomForest`) to estimate remediation risk.
5. **Study Plan & Socratic Tutor:** Flagged weak topics are converted into a multi-day study schedule with flashcards and a Socratic chat tutor ("Leo") that gives progressive hints with source citations.

### Potential & Impact
By unifying note retrieval, handwritten derivation grading, and classical ML knowledge tracing in one workflow, students spend revision time specifically on concepts they are statistically likely to miss. The modular FastAPI + React + Docker architecture makes it straightforward to deploy on any VPS or cloud PaaS (Render, Railway, Fly.io) and later swap in multilingual dense embeddings or a trained IAM/EMNIST OCR backbone without rewriting the frontend.

---

## 2. System Architecture

```mermaid
flowchart LR
    User["Student (Desktop / Mobile Browser)"] --> Frontend["React + Vite + Tailwind UI (Nginx)"]
    Frontend -->|"/api/* REST Proxy"| Backend["FastAPI Backend (Validation + Logging)"]

    subgraph Core_Services ["Backend Subsystems"]
        RAG["RAG Pipeline (PyPDF / Docx + ChromaDB)"]
        Quiz["Quiz Agent (Gemini API / Context Heuristic)"]
        Vision["Vision Grader (OpenCV + PyTorch CNN + Rubric)"]
        ML["Weak-Topic Model (HistGradientBoosting + MLflow)"]
    end

    Backend --> RAG
    Backend --> Quiz
    Backend --> Vision
    Backend --> ML
    RAG --> Quiz
    Vision --> ML
    ML --> Storage["JSON Store + SQLite MLflow DB"]
```

---

## 3. Tech Stack

| Layer | Technologies |
|---|---|
| Frontend | React 18, Vite 5, Tailwind CSS, Lucide React, `pdfjs-dist`, HTML5 Canvas |
| Backend API | FastAPI `0.141.1`, Uvicorn `0.52.4`, Pydantic `2.13.4`, Python `3.12.10` |
| RAG & Document Parsing | Okapi BM25 ranking (stemmed, Bengali-aware), section-aware chunking, ChromaDB `1.5.9` index, `pypdf`, `python-docx` |
| Computer Vision | PyTorch `2.13.0` (`HandwritingMathCNN`), OpenCV `5.0.0.93`, Pillow `12.3.0`, Gemini Vision (optional) |
| ML & Experiment Tracking | Scikit-Learn `1.9.0`, MLflow `3.15.1`, Pandas, NumPy, Joblib |
| Containers & CI | Docker, Docker Compose, Nginx `1.27-alpine`, GitHub Actions |

---

## 4. Quickstart & Running the Application

### Option A: One-Command Docker Deployment (Recommended)
Make sure Docker and Docker Compose are installed, then run from the repository root:

```bash
# Optional: set GEMINI_API_KEY in .env if you want live Gemini LLM/Vision calls
cp .env.example .env

# Build and start both backend and frontend
docker compose up --build
```

Once healthy:
- **Web App:** `http://localhost:3000` (Nginx serves React and proxies `/api/*` and `/static/*` to the backend)
- **Backend API:** `http://localhost:8000`
- **Swagger UI:** `http://localhost:8000/docs`
- **Health Check:** `http://localhost:8000/health`

If `data/models/production_weak_topic_model.joblib` is not present inside the container on first boot, the FastAPI lifespan hook automatically runs `mlops/train_knowledge_model.py` so the ML model is ready without manual steps.

### Option B: Local Development Setup

#### 1. Backend
```bash
git clone https://github.com/Udipto-Mondal/AI-Tutor-Platform.git
cd AI-Tutor-Platform

python -m venv venv
# Windows:
.\venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

pip install -r backend/requirements.txt
cp .env.example .env

# Optional: retrain ML models and log runs to MLflow
python mlops/train_knowledge_model.py

# Start FastAPI
uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload
```

#### 2. Frontend
```bash
cd frontend
npm ci
npm run dev
```
Open `http://localhost:5173`. Vite proxies `/api` and `/static` requests to `http://127.0.0.1:8000`.

---

### Keeping data across restarts (Render free tier)

Render's free web service has no persistent disk, so every deploy or restart used to wipe uploads,
quizzes, mastery and study plans. Set `DATABASE_URL` on the backend to any Postgres database
(a free [Neon](https://neon.tech) database works) and the backend mirrors its JSON store there and
restores it on boot (`backend/app/db/remote_store.py`). Without `DATABASE_URL` nothing changes.

## 5. API Documentation

Every endpoint with concrete request/response JSON payloads and validation error examples is documented in [docs/API.md](docs/API.md).

Summary of API groups:
- `GET /health` — Service health check
- `/api/documents/*` — Upload (`.pdf`, `.md`, `.txt`, `.docx`, max 20 MB), list, inspect chunks, delete, reload sample notes
- `/api/quiz/*` — Generate and retrieve adaptive quizzes (`num_questions` 1–30, `easy` / `medium` / `hard`)
- `/api/grading/*` — Grade full quiz submissions (`/submit`) or standalone handwritten drawings (`/grade-handwritten-direct`)
- `/api/analytics/*` — Student mastery breakdown, radar telemetry, and weak-topic summaries
- `/api/study-plan/*` — Generate, fetch, and toggle completion on personalized remediation tasks
- `/api/tutor/chat` — Grounded Socratic AI tutor turn with citations
- `/api/mlops/experiments` — MLflow model comparison metrics and plot artifacts

---

## 6. Model Evaluation, Baseline Comparison & Failure Cases

Run the evaluation suite locally:
```bash
python mlops/evaluate_system.py
```
Outputs are saved to `data/models/evaluation_report.json`.

### Weak-Topic Prediction (3,600 held-out test records)
`Logistic_Regression` serves as the simple linear baseline against tree-based ensembles tracked in MLflow (`mlops/train_knowledge_model.py`):

| Model | Role | Accuracy | Precision | Recall | F1-Score | ROC-AUC |
|---|---|---|---|---|---|---|
| `Logistic_Regression` | Simple Baseline | 0.8633 | 0.8887 | 0.9281 | 0.9080 | 0.9304 |
| `Random_Forest` | Tree Ensemble | 0.8828 | 0.9081 | 0.9331 | 0.9204 | 0.9511 |
| `Hist_Gradient_Boosting` | Selected Production Model | **0.8939** | **0.9260** | 0.9281 | **0.9270** | **0.9597** |

### Leakage check
The synthetic label (`needs_remediation`) is partly defined from the current answer, so the model was retrained without `is_correct`: ROC-AUC stays at `0.9592` (F1 `0.9273`), so the score does not come from that one feature. The data itself is synthetic (`mlops/generate_student_data.py`), not ASSISTments, so these numbers show the pipeline works, not real-student accuracy.

### RAG Retrieval & Vision Evaluation (re-run Dec 2026, BM25 + section-aware chunks)
- **RAG Top-5 Hit Rate:** `16 / 16` queries (`100%`), **Top-1:** `93.75%`, across three documents (8, 4 and 21 chunks), each query asked against its own document as in the app. Average query latency under `0.1 ms`. Goal in the proposal: 85% top-5.
- **Paraphrase queries** (no shared words with the notes): `1 / 2` found. Lexical search cannot match meaning; see failure case 3.
- **Handwriting:** a blank page scores `0` (ink check). Reading is done by Gemini's vision model on the live site; the PyTorch CNN in `cnn_grader.py` is an untrained prototype and is not used to read answers.

### Observed Failure Cases
1. **Weak-Topic Classifier False Negative:** On `Regularization & Dropout` (`difficulty=2.0`, `historical_accuracy=0.50`, `days_since_last_review=5`), the model predicted `risk=0.4666` (`< 0.50`) because the single latest attempt was correct (`is_correct=1`), missing the underlying remediation need.
2. **Weak-Topic Classifier False Positive:** On `Asymptotic Complexity (Big-O)` (`difficulty=2.0`, `is_correct=1`), the model predicted `risk=0.6206` (`>= 0.50`) driven by higher response latency (`106.9s`), over-flagging a topic whose ground-truth label was `0`.
3. **RAG Lexical Mismatch:** Querying `"binary search time complexity O(log n)"` across combined collections ranked a Chain Rule / Backpropagation chunk ahead of the expected snippet in Top-5 because the local 128-dimensional hashed bag-of-words embedder lacks dense semantic synonym matching. *Fixed (Dec 2026):* ranking now uses BM25 over section-aware chunks, and this query returns the data-structures notes first; true synonym matching would still need dense embeddings.
4. **Handwriting without the vision API:** `HandwritingMathCNN` has untrained prototype weights (no IAM/EMNIST training), so it cannot read handwriting. Blank pages are now rejected by an ink-ratio check (score `0`); without `GEMINI_API_KEY` the student types what they wrote and that text is marked.
5. **RAG paraphrase miss:** `"why deep nets forget early layer updates during training"` does not retrieve the vanishing-gradient passage because it shares no words with it.

---

## 7. System Requirements Estimate & Load Test Results

### Estimated Hardware Requirements
- **Minimum CPU / RAM (Local or Cloud Container):** 2 vCPU, 2 GB RAM (backend peak memory ~500–700 MB when loading PyTorch, ChromaDB, and Scikit-Learn; frontend Nginx container < 50 MB RAM).
- **Disk:** ~1.5–2.0 GB for Python ML/CV dependencies (`torch`, `opencv-python-headless`, `chromadb`, `mlflow`) and local vector/model storage.
- **GPU:** Not required; PyTorch `HandwritingMathCNN` and Scikit-Learn `HistGradientBoosting` run inference on CPU.

### Load Test Results
Executed `mlops/load_test.py` against a live local Uvicorn server (`http://127.0.0.1:8000`) across 6 mixed endpoints (`GET /health`, `/api/documents/list`, `/api/analytics/mastery/default_student`, `/api/study-plan/default_student`, `/api/mlops/experiments`, and `POST /api/quiz/generate`):

| Metric | Measured Result |
|---|---|
| Total Requests | 120 |
| Concurrency | 12 workers |
| Wall Time | 14.054 s |
| Throughput | 8.54 req/s |
| HTTP 200 Responses | 120 / 120 (0.0% error rate) |
| Latency (min / avg) | 110.87 ms / 1317.67 ms |
| Latency (p50 / p95 / p99) | 1002.12 ms / 4996.14 ms / 5063.11 ms |

Run it yourself against a running backend:
```bash
python mlops/load_test.py --url http://127.0.0.1:8000 --requests 120 --concurrency 12
```

---

## 8. Testing & CI/CD

- **Backend Unit & API Integration Tests:**
  ```bash
  pytest backend/tests -v
  ```
  Covers document ingestion/chunking, ChromaDB indexing, adaptive quiz generation, vision preprocessing & CNN evaluation, knowledge tracing, study plan creation, FastAPI endpoint round-trips, and Pydantic/upload validation (`9/9` tests passing).
- **Frontend Production Build:**
  ```bash
  cd frontend && npm run build
  ```
- **CI Pipeline:** `.github/workflows/ci.yml` runs `pytest backend/tests -v`, `npm ci && npm run build`, and `docker compose config -q` on every push and pull request to `main`.

---

## 9. Project Structure

```text
AI-Tutor-Platform/
├── .github/workflows/ci.yml      # GitHub Actions CI pipeline
├── backend/
│   ├── app/
│   │   ├── api/                  # FastAPI route modules (documents, quiz, grading, analytics, study_plan, tutor, mlops)
│   │   ├── core/                 # Settings and structured logging configuration
│   │   ├── db/                   # Persistent JSON storage layer
│   │   ├── models/               # Pydantic v2 schemas with input validation
│   │   ├── services/             # RAG, Vision/CNN, Knowledge Tracing, Study Plan, Socratic Tutor
│   │   └── main.py               # FastAPI entrypoint & request logging middleware
│   ├── tests/test_core.py        # Unit & API integration tests
│   └── requirements.txt          # Pinned Python dependencies
├── data/
│   ├── ml_data/                  # Train/test interaction datasets
│   ├── models/                   # Trained joblib model, confusion matrices, ROC curves, evaluation/load reports
│   └── sample_materials/         # Built-in Markdown study notes
├── docs/API.md                   # Complete REST API documentation with JSON examples
├── frontend/
│   ├── src/components/           # React UI views and canvas components
│   ├── src/utils/                # Client PDF extractor, storage, fallback quiz generator
│   ├── nginx.conf                # Nginx SPA + /api reverse proxy for Docker
│   ├── package.json
│   └── vercel.json               # Vercel rewrite rules
├── mlops/
│   ├── generate_student_data.py  # Synthetic IRT student interaction generator
│   ├── train_knowledge_model.py  # MLflow training & model comparison pipeline
│   ├── evaluate_system.py        # Metrics, baseline comparison & failure-case audit
│   └── load_test.py              # Async HTTP concurrent load test
├── ai_usage.md                   # AI tool usage disclosure
├── docker-compose.yml            # Single-command full-stack orchestration
├── Dockerfile.backend
├── Dockerfile.frontend
├── render.yaml                   # Render deployment blueprint for backend
└── README.md
```

---

## Author
- **Udipto Mondal** — [GitHub: @Udipto-Mondal](https://github.com/Udipto-Mondal)
