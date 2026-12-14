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


def generate_text(prompt: str, image: Any = None, timeout: int = 25) -> Optional[str]:
    """Return the model's text reply, or None if no key is set or the call fails."""
    if not llm_available():
        return None
    import time
    parts = [prompt, image] if image is not None else prompt
    for attempt in range(2):  # one retry: free-tier calls occasionally time out or hit a brief rate limit
        try:
            response = _model().generate_content(parts, request_options={"timeout": timeout})
            text = (response.text or "").strip()
            if text:
                return text
        except Exception as e:
            print(f"[LLM] Gemini call failed ({settings.GEMINI_MODEL}, attempt {attempt + 1}): {e}")
        if attempt == 0:
            time.sleep(1.5)
    return None


def generate_json(prompt: str, image: Any = None, timeout: int = 25) -> Optional[Any]:
    """Call Gemini and parse a JSON reply (tolerates ```json fences)."""
    text = generate_text(prompt, image=image, timeout=timeout)
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        # Last resort: grab the outermost JSON object/array in the reply
        m = re.search(r"(\{.*\}|\[.*\])", text, flags=re.DOTALL)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                pass
        print(f"[LLM] Could not parse JSON from Gemini reply: {text[:200]}")
        return None
