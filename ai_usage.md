# AI usage

## Tools used
- Antigravity coding assistant (Gemini-based IDE agent) for scaffolding boilerplate, refactoring UI styling, and running project audits.
- Google Gemini API (`gemini-2.5-flash` / `gemini-1.5-flash`) inside the application runtime (optional, with local heuristic fallbacks) for quiz synthesis, handwriting OCR, and Socratic tutoring.

## What I used them for
- Initial boilerplate generation for FastAPI route modules, Pydantic schemas, and React + Tailwind UI components (`KnowledgeVault`, `QuizStudio`, `HandwritingCanvas`, `MasteryRadar`, `StudyPlanView`, `MLOpsHub`, `SocraticTutorDrawer`).
- Designing the synthetic student trajectory generator (`mlops/generate_student_data.py`) and MLflow experiment logging script (`mlops/train_knowledge_model.py`).
- Auditing the repository against the capstone rubric, adding structured logging, input validation bounds, Nginx reverse-proxy configuration for Docker, CI/CD workflow configuration, and documentation formatting.

## What I changed or wrote myself
- Defined the problem scope, system architecture, and stage-by-stage development plan in the Leo+ project proposal.
- Curated sample CS/Deep Learning study materials (`data/sample_materials/`) and tested document ingestion with real English and Bengali PDFs (`WhitePaper.pdf`, `নিষাদ.pdf`).
- Debugged and adjusted quiz timing, Bengali/English PDF text extraction, document deletion persistence so deleted sample files do not reappear, and API endpoint wiring between `QuizStudio.jsx` and `routes_grading.py`.
- Fixed `DataStorage` file path initialization in `backend/app/db/storage.py` so quiz submissions and ML-updated student mastery persist cleanly across restarts.
- Pinned dependency versions in `backend/requirements.txt` and configured `.gitignore` so local `.env` secrets are never tracked.

## How I checked the output
- Ran the automated backend unit and API integration test suite (`pytest backend/tests -v`) covering ingestion, ChromaDB indexing, quiz generation, vision preprocessing/CNN evaluation, knowledge tracing, study plan creation, and FastAPI endpoint validation.
- Executed `mlops/train_knowledge_model.py` and `mlops/evaluate_system.py` to compare `Hist_Gradient_Boosting` and `Random_Forest` against the `Logistic_Regression` baseline on held-out test data and inspect concrete failure cases.
- Ran `npm run build` in `frontend/` to confirm the React production bundle compiles cleanly without errors.
- Executed `mlops/load_test.py` against a live local Uvicorn server to measure concurrent request throughput, latency percentiles, and error rate.
