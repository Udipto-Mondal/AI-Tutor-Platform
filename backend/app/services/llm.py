"""
Shared server-side Gemini helper.

The API key lives only on the backend (GEMINI_API_KEY env var / Render secret),
never in the Vite bundle. Every caller degrades gracefully when no key is set.
"""

import json
import re
from typing import Any, Optional

from app.core.config import settings


def llm_available() -> bool:
    return bool(settings.GEMINI_API_KEY)


def _model():
    import google.generativeai as genai
    genai.configure(api_key=settings.GEMINI_API_KEY)
    return genai.GenerativeModel(settings.GEMINI_MODEL)


def generate_text(prompt: str, image: Any = None, timeout: int = 25, attempts: int = 2) -> Optional[str]:
    """Return the model's text reply, or None if no key is set or every attempt fails."""
    if not llm_available():
        return None
    import time
    parts = [prompt, image] if image is not None else prompt
    for attempt in range(attempts):  # free-tier calls occasionally time out or hit a brief rate limit
        try:
            response = _model().generate_content(parts, request_options={"timeout": timeout})
            text = (response.text or "").strip()
            if text:
                return text
        except Exception as e:
            print(f"[LLM] Gemini call failed ({settings.GEMINI_MODEL}, attempt {attempt + 1}): {e}")
            if "429" in str(e) or "quota" in str(e).lower():
                time.sleep(4 * (attempt + 1))   # rate limited: back off longer
                continue
        if attempt < attempts - 1:
            time.sleep(1.5 * (attempt + 1))
    return None


# LaTeX commands whose first letter collides with a JSON escape (\f, \b, \n, \r, \t):
# Gemini often writes "\frac" with one backslash, which JSON reads as a form feed + "rac".
_LATEX_COLLIDING = r"(?:frac|beta|bar|binom|bmatrix|boldsymbol|bigl|bigr|big|neq|nabla|nu|ne|not|newline|rho|right|rangle|rceil|rfloor|rm|theta|times|tau|text|textbf|tilde|top|to|triangle|tfrac)"


def parse_json_lenient(text: str) -> Optional[Any]:
    """Parse JSON from a model reply: strips ```json fences, keeps LaTeX backslashes,
    tolerates raw line breaks inside strings, and falls back to the outermost {...}/[...]."""
    if not text:
        return None
    text = re.sub(r"^\s*```(?:json)?\s*", "", text.strip())
    text = re.sub(r"\s*```\s*$", "", text)
    fixed = re.sub(r"(?<!\\)\\(?=" + _LATEX_COLLIDING + r"(?![a-z]))", r"\\\\", text)
    fixed = re.sub(r'(?<!\\)\\(?![\\"/bfnrtu])', r"\\\\", fixed)   # any other lone backslash
    candidates = [fixed]
    m = re.search(r"(\{.*\}|\[.*\])", fixed, flags=re.DOTALL)
    if m:
        candidates.append(m.group(1))
    for c in candidates:
        try:
            return json.loads(c, strict=False)
        except Exception:
            continue
    return None


def generate_json(prompt: str, image: Any = None, timeout: int = 25, attempts: int = 2) -> Optional[Any]:
    """Call Gemini and parse a JSON reply. A reply that is not valid JSON counts as a failed attempt."""
    for _ in range(max(1, attempts)):
        text = generate_text(prompt, image=image, timeout=timeout, attempts=1 if attempts > 1 else 2)
        if not text:
            continue
        data = parse_json_lenient(text)
        if data is not None:
            return data
        print(f"[LLM] Could not parse JSON from Gemini reply: {text[:200]}")
    return None
