"""
Socratic Interactive AI Tutor Agent.
Guides students using step-by-step scaffolding, progressive hints, and grounded RAG citations.
"""

import os
import re
from typing import List, Optional
from app.models.schemas import SocraticTutorRequest, SocraticTutorResponse
from app.services.rag.vector_store import vector_store
from app.core.config import settings
from app.services.llm import generate_text, llm_available

def _resolve_doc_ids(request: SocraticTutorRequest, allowed: Optional[List[str]] = None) -> Optional[List[str]]:
    """Use the doc ids the UI sent; otherwise match the topic against document filenames."""
    from app.db.storage import storage
    if request.doc_ids:
        known = [d for d in request.doc_ids if storage.get_document(d) and (allowed is None or d in allowed)]
        if known:
            return known
    topic = (request.current_topic or "").strip().lower()
    if topic:
        for d in storage.get_all_documents():
            if allowed is not None and d.id not in allowed:
                continue
            stem = re.sub(r"\.(pdf|md|txt|docx?)$", "", d.filename, flags=re.IGNORECASE).replace("_", " ").lower()
            if stem and (stem in topic or topic in stem):
                return [d.id]
    return None


def _browser_chunks(request: SocraticTutorRequest, passages: List[str]):
    """Passages the student's browser sent for a document the server does not (fully) hold.
    Never fall back to searching other people's documents."""
    from app.models.schemas import DocumentChunk
    name = request.doc_name or request.current_topic or "Your notes"
    return [DocumentChunk(id=f"browser_{i}", doc_id="browser", doc_name=name, chunk_index=i,
                          content=p[:3000]) for i, p in enumerate(passages)]


_GENERIC_WORDS = set("""say says said know learn give tell show info information about this that these those file note notes document doc pdf
book chapter chapters text summary summarize summarise overview main key objective objectives point points idea ideas
explain describe what whats which who does the and for with from please can could you your me my its it all whole
content contents topic topics cover covers covered core finding findings principle principles quick brief short
বই নোট সারাংশ সংক্ষেপে বলো বলুন কী কি এই এটা সম্পর্কে""".split())


def _about_whole_document(request: SocraticTutorRequest) -> bool:
    """True when the question asks about the document as a whole rather than something specific in it."""
    from app.services.rag.vector_store import terms
    name_terms = set(terms(re.sub(r"\.(pdf|md|txt|docx?)$", "", (request.doc_name or "") + " " + (request.current_topic or ""),
                                flags=re.IGNORECASE).replace("_", " ")))
    generic = set(terms(" ".join(_GENERIC_WORDS))) | _GENERIC_WORDS
    specific = [t for t in terms(request.message) if t not in generic and t not in name_terms]
    return not specific


def _spread(chunks, k: int):
    """k chunks spread across the document (its start first), for questions about the whole document."""
    if len(chunks) <= k:
        return list(chunks)
    step = (len(chunks) - 1) / (k - 1) if k > 1 else 0
    return [chunks[round(i * step)] for i in range(k)]


def run_socratic_tutor(request: SocraticTutorRequest, allowed_doc_ids: Optional[List[str]] = None) -> SocraticTutorResponse:
    # 1. Retrieve passages from the student's selected document only
    doc_ids = _resolve_doc_ids(request, allowed_doc_ids)
    browser_passages = [p for p in (request.context_chunks or []) if p and p.strip()][:5]
    if doc_ids:
        retrieved_chunks = vector_store.query(request.message, top_k=3, doc_ids=doc_ids)
        if not retrieved_chunks and _about_whole_document(request):
            # A question about the document itself ("give me info about this note", "summarize it")
            # shares no words with its text. Answer from the chosen document rather than saying it
            # is empty. A specific question that the notes don't cover still gets no passages.
            if browser_passages:
                retrieved_chunks = _browser_chunks(request, browser_passages)
            else:
                from app.db.storage import storage
                chunks = [c for d in doc_ids for c in storage.get_document_chunks(d) if c.content.strip()]
                retrieved_chunks = _spread(chunks, 3)
    elif browser_passages:
        retrieved_chunks = _browser_chunks(request, browser_passages)
    elif request.doc_ids:
        # The chosen document is not on the server (the free host wipes uploads when it
        # restarts) and the browser sent no text for it. Say so instead of "not in your notes".
        is_bangla = bool(re.search(r"[\u0980-\u09FF]", request.message))
        name = request.doc_name or request.current_topic or "this document"
        return SocraticTutorResponse(
            reply=(f"এই মুহূর্তে \"{name}\" পড়তে পারছি না: সার্ভার রিস্টার্ট হওয়ায় ফাইলটি হারিয়ে গেছে। "
                   "Knowledge Vault একবার খুলুন, আপনার ব্রাউজার ফাইলটি আবার পাঠাবে, তারপর প্রশ্ন করুন।"
                   if is_bangla else
                   f"I can't read \"{name}\" right now: the server restarted and lost its copy. "
                   "Open the Knowledge Vault once so your browser can send it again, then ask me again."),
            hints_provided=[], citations=[], follow_up_question=None,
        )
    else:
        # No document chosen: search only documents this student may read
        retrieved_chunks = (vector_store.query(request.message, top_k=3, doc_ids=allowed_doc_ids)
                            if allowed_doc_ids != [] else [])
    context_text = "\n\n".join([f"[{c.doc_name}, passage {c.chunk_index}]: {c.content}" for c in retrieved_chunks])
    citations = [f"{c.doc_name} (Chunk #{c.chunk_index})" for c in retrieved_chunks]

    # 2. Gemini (server-side key) answers from those passages
    if llm_available():
        history_text = "\n".join([f"{m.role}: {m.content}" for m in request.chat_history[-4:]])
        prompt = f"""You are 'Leo', an encouraging Socratic tutor.
Answer ONLY from the student's notes below. If the notes do not cover the question, say so plainly.
Guide the student with a short explanation, one hint, and one follow-up question. Reply in the student's language.

Notes:
{context_text or "(no matching passage was found in the selected notes)"}

Recent conversation:
{history_text}

Student: "{request.message}"

Reply ONLY with JSON: {{"reply": "...", "hint": "...", "follow_up_question": "..."}}"""
        raw = generate_text(prompt, timeout=40)
        data = _parse_tutor_reply(raw) if raw else None
        if isinstance(data, dict) and data.get("reply"):
            return SocraticTutorResponse(
                reply=str(data["reply"]),
                hints_provided=[str(data["hint"])] if data.get("hint") else [],
                citations=citations,
                follow_up_question=data.get("follow_up_question"),
            )

    if not retrieved_chunks and not re.match(r"^\W*(?:hi|hello|hey|হাই|হ্যালো)\b", request.message.lower()):
        is_bangla = bool(re.search(r"[\u0980-\u09FF]", request.message))
        return SocraticTutorResponse(
            reply=("আপনার নির্বাচিত নোটে এই প্রশ্নের সাথে মেলে এমন কোনো অংশ পাইনি। প্রশ্নটি নোটের শব্দ ব্যবহার করে আবার লিখে দেখুন।"
                   if is_bangla else
                   "I couldn't find anything about that in your selected notes. Try rephrasing with words from the notes, or pick a different document."),
            hints_provided=[], citations=[], follow_up_question=None,
        )

    # Heuristic Socratic responses based on intent detection
    msg_lower = request.message.lower().strip()
    cleaned_msg = re.sub(r"[^\w\s\u0980-\u09FF]", "", msg_lower).strip()

    if re.match(r"^(?:hi|hello|hey|greetings|hola|salam|sup|yo|হাই|হ্যালো|হে|সালাম|নমস্কার)\b", cleaned_msg) or len(cleaned_msg) <= 3:
        is_bangla = bool(re.search(r"[\u0980-\u09FF]", request.message))
        topic_name = request.current_topic or "your study notes"
        return SocraticTutorResponse(
            reply=(
                f"হ্যালো! আমি লিও। আপনার \"{topic_name}\" নোটটি লোড করা আছে—যেকোনো টপিক নিয়ে প্রশ্ন করলে আমি ধাপে ধাপে সাহায্য করবো।"
                if is_bangla
                else f"Hey! I'm Leo, your AI study partner. \"{topic_name}\" is loaded—ask me any question about it and we'll work through it together."
            ),
            hints_provided=[],
            citations=[],
            follow_up_question=None,
        )

    if any(k in msg_lower for k in ["how", "explain", "what", "কী", "কি", "কীভাবে", "কেমন", "বল", "কার", "বই"]):
        reply = (
            f"Great question! Let's break down this concept step-by-step using your uploaded notes.\n\n"
            f"When we look at this, remember that ideas and structures operate through sequential steps. "
            f"First, consider what the core context represents.\n\n"
            + (f"**[Reference Context Grounding]:**\n\"{retrieved_chunks[0].content[:240]}...\"\n\n" if retrieved_chunks else "")
            + "How would you connect this idea to your question?"
        )
        hints = [
            "Hint 1: Check the introductory sections from your uploaded material.",
            "Hint 2: Focus on the main characters, definitions, or equations."
        ]
        follow_up = "What do you think is the central message or outcome here?"
    elif any(k in msg_lower for k in ["hint", "help", "stuck", "সাহায্য", "বুঝিনি", "হিন্ট"]):
        reply = (
            "Getting stuck on challenging derivations is a normal part of mastery. Let's work through it step-by-step.\n\n"
            + (f"Here is a key reference passage from your indexed document:\n> *\"{retrieved_chunks[0].content[:220]}...\"*\n\n" if retrieved_chunks else "")
            + "Take it step-by-step. What stands out to you in this section?"
        )
        hints = [
            "Look for key relationships and stated facts.",
            "Try summarizing the first main point before moving to the next."
        ]
        follow_up = "Does this hint help clarify the concept?"
    else:
        chunk_quote = f"*\"{retrieved_chunks[0].content[:180]}...\"*" if retrieved_chunks else "your indexed notes"
        reply = (
            f"I see what you mean! You're on the right track exploring {request.current_topic or 'this subject'}.\n\n"
            f"Notice how this connects to the material we indexed: {chunk_quote}\n\n"
            f"How would you express this relationship in your own words?"
        )
        hints = ["Look closely at the context and themes from your reading."]
        follow_up = "Would you like to try a quick practice question on this?"

    return SocraticTutorResponse(
        reply=reply,
        hints_provided=hints,
        citations=citations,
        follow_up_question=follow_up
    )


def _parse_tutor_reply(raw: str) -> dict:
    """Read Gemini's {"reply", "hint", "follow_up_question"} answer.

    Gemini sometimes puts raw line breaks inside the strings or cuts the JSON
    short; showing that text as-is put '{"reply": ...' in the chat. Parse
    leniently, then pull the fields out one by one, and only fall back to the
    plain text when it isn't JSON at all."""
    import json as _json
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    for candidate in (cleaned, m.group(0) if m else None):
        if not candidate:
            continue
        try:
            data = _json.loads(candidate, strict=False)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    fields = {}
    for key in ("reply", "hint", "follow_up_question"):
        fm = re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)' % key, cleaned, flags=re.DOTALL)
        if fm:
            try:
                fields[key] = _json.loads('"' + fm.group(1).replace("\n", "\\n") + '"', strict=False)
            except Exception:
                fields[key] = fm.group(1).replace('\\"', '"').replace("\\n", "\n")
    if fields.get("reply"):
        return fields
    if cleaned.lstrip().startswith("{"):
        return {}
    return {"reply": cleaned}
