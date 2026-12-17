import React, { useState, useRef, useEffect } from 'react';
import {
  MessageSquare,
  X,
  Send,
  BookOpen,
  ChevronDown,
  Loader2,
  Bot,
  Sparkles
} from 'lucide-react';
import { getStoredDocuments } from '../utils/documentStorage';
import { getDocumentText } from '../utils/textStore';
import { cleanDocumentTitle } from '../utils/pdfExtractor';

const INITIAL_MSG = {
  role: 'assistant',
  content:
    "Hello! I'm Leo, your Socratic AI Tutor. Ask me anything about your study material — I'll guide you step by step through inquiry and progressive hints rather than just giving you the answer.",
  citations: ['Knowledge Vault'],
};

function renderInlineMarkdown(text) {
  if (!text) return null;
  // Parse **bold**, *italic*, and `code` cleanly without external dependencies
  const tokens = String(text).split(/(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`]+`)/g);
  return tokens.map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={idx} className="font-semibold text-white">{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
      return <em key={idx} className="italic text-slate-200">{part.slice(1, -1)}</em>;
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return (
        <code key={idx} className="px-1 py-0.5 rounded bg-blue-950/80 text-cyan-300 font-mono text-[11.5px]">
          {part.slice(1, -1)}
        </code>
      );
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

function isGreetingMessage(str) {
  const cleaned = (str || '').trim().toLowerCase().replace(/[^\w\s\u0980-\u09FF]/g, '');
  return (
    /^(?:hi|hello|hey|greetings|hola|good\s*(?:morning|afternoon|evening)|assalamu\s*alaikum|salam|sup|yo|হাই|হ্যালো|হে|সালাম|নমস্কার|কেমন\s*আছো|কেমন\s*আছেন)\b/i.test(cleaned) ||
    cleaned.length <= 3
  );
}

function generateLocalSocraticReply(userMsg, docContext, docTitle) {
  const isBangla = /[\u0980-\u09FF]/.test(userMsg);
  let matchedExcerpt = '';
  if (docContext) {
    const sentences = docContext.split(/(?<=[.?!।\n])\s+/).filter(s => s.length > 15);
    const words = userMsg.toLowerCase().split(/\s+/).filter(w => w.length > 2);
    const best = sentences.find(s => words.some(w => s.toLowerCase().includes(w)));
    matchedExcerpt = best ? best.slice(0, 240) : sentences[0]?.slice(0, 240) || '';
  }

  if (isBangla) {
    return {
      reply: `চমৎকার প্রশ্ন! আসুন আপনার "${docTitle}" স্টাডি নোটের আলোকে বিষয়টি ধাপে ধাপে বিশ্লেষণ করি।\n\n${matchedExcerpt ? `> *"${matchedExcerpt}..."*\n\n` : ''}মূল ধারণাটি বুঝতে হলে প্রথমে দেখতে হবে এই বিষয়ে আপনার নোটে কী প্রধান কারণ বা প্রমাণ উপস্থাপন করা হয়েছে।`,
      hints_provided: [
        `নোটের "${docTitle}" অংশের সংশ্লিষ্ট মূল সংজ্ঞা ও তথ্যগুলো মনোযোগ দিয়ে লক্ষ্য করুন।`,
        `কার্যকারণ সম্পর্ক বা প্রধান ফলাফলগুলোর মধ্যে ধারাবাহিকতা বোঝার চেষ্টা করুন।`
      ],
      citations: [docTitle],
      follow_up_question: `আপনি কি এই প্রসঙ্গের প্রধান শিক্ষা বা সিদ্ধান্তটি সংক্ষেপে বলতে পারেন?`
    };
  }

  return {
    reply: `Great question! Let's explore this step-by-step using your "${docTitle}" material.\n\n${matchedExcerpt ? `> *"${matchedExcerpt}..."*\n\n` : ''}To unpack this conceptually, think about the primary principle or observation described in your reading.`,
    hints_provided: [
      `Review the definitions and evidence outlined in "${docTitle}".`,
      `Consider how intermediate steps lead up to the overall conclusion.`
    ],
    citations: [docTitle],
    follow_up_question: `How would you connect this principle to your own reasoning?`
  };
}

/* Split the document into ~1200-character passages and return the 4 that share the most words with the question. */
function pickPassages(text, question, k = 4) {
  if (!text) return [];
  const words = (question.toLowerCase().match(/[a-z0-9\u0980-\u09ff]{3,}/g) || [])
    .filter((w) => !['the', 'and', 'what', 'how', 'why', 'this', 'that', 'about', 'tell', 'with', 'from', 'does'].includes(w));
  const passages = [];
  for (let i = 0; i < text.length && passages.length < 4000; i += 1000) passages.push(text.slice(i, i + 1200));
  if (words.length === 0) return passages.slice(0, k);
  const scored = passages.map((p, idx) => {
    const low = p.toLowerCase();
    return { p, idx, score: words.reduce((acc, w) => acc + (low.includes(w) ? 1 : 0), 0) };
  });
  const best = scored.filter((x) => x.score > 0).sort((a, b) => b.score - a.score).slice(0, k);
  // Nothing matched (e.g. "summarize this book"): use the opening passages
  return (best.length ? best : scored.slice(0, k)).map((x) => x.p);
}

export default function SocraticTutorDrawer({ isOpen, onClose }) {
  const [messages, setMessages] = useState([INITIAL_MSG]);
  const [input, setInput]       = useState('');
  const [loading, setLoading]   = useState(false);

  const bottomRef = useRef(null);
  const inputRef  = useRef(null);

  // All AI calls go through the backend, which holds the Gemini key as a Render secret.
  // Remove any key an earlier version of this panel saved in the browser.
  useEffect(() => {
    try { localStorage.removeItem('gemini_api_key'); } catch { /* ignore */ }
  }, []);

  /* Dynamic quick prompts based on the student's actual active document */
  const docs = getStoredDocuments();
  const [selectedDocId, setSelectedDocId] = useState(null);
  const primaryDoc = docs.find((d) => d.id === selectedDocId) || docs[0] || null;
  const docTitle = primaryDoc ? cleanDocumentTitle(primaryDoc.filename) : 'Knowledge Vault';
  const isCoding = /\b(?:leetcode|dsa|data[\s_-]?structures?|algorithms?[\s_-]?design|cracking[\s_-]?the[\s_-]?coding)\b/i.test(primaryDoc?.filename || '');

  let dynamicPrompts = [
    `Summarize the key objectives of ${docTitle}`,
    'What are the core findings and principles?',
    'Give me a step-by-step hint on this topic',
    'Can you test my understanding with a question?'
  ];

  if (/blockchain/i.test(docTitle)) {
    dynamicPrompts = [
      'What are the primary evaluation criteria for Blockchain projects?',
      'How does consensus mechanism impact scalability?',
      'Explain smart contract security & architecture',
      'What are the key requirements for the Olympiad submission?'
    ];
  } else if (/dengue/i.test(docTitle)) {
    dynamicPrompts = [
      'What are the primary clinical stages of Dengue?',
      'How does mosquito vector transmission occur?',
      'Explain the warning signs and diagnostic criteria',
      'What are the recommended prevention protocols?'
    ];
  } else if (isCoding) {
    dynamicPrompts = [
      `Summarize the key ideas of ${docTitle}`,
      'How should I approach a new interview problem?',
      'Explain Big-O time complexity with an example',
      'Give me a practice question on arrays and strings'
    ];
  }

  /* auto-scroll */
  useEffect(() => {
    if (isOpen) bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isOpen]);

  /* focus input when opened */
  useEffect(() => {
    if (isOpen) setTimeout(() => inputRef.current?.focus(), 100);
  }, [isOpen]);



  const send = async (text = input) => {
    const msg = text.trim();
    if (!msg) return;
    setMessages((p) => [...p, { role: 'user', content: msg }]);
    setInput('');
    setLoading(true);

    // Natural greeting intent handling
    if (isGreetingMessage(msg)) {
      const isBangla = /[\u0980-\u09FF]/.test(msg);
      const greetingReply = isBangla
        ? `হ্যালো! আমি লিও, আপনার এআই স্টাডি পার্টনার। আপনার "${docTitle}" নোটটি খোলা আছে—কোনো বিষয় বুঝতে চাইলে বা অনুশীলন করতে চাইলে সরাসরি প্রশ্ন করুন।`
        : `Hey! I'm Leo, your AI study partner. I can see "${docTitle}" is loaded—ask me anything about it or pick a quick prompt above to get started.`;

      setMessages((p) => [
        ...p,
        {
          role: 'assistant',
          content: greetingReply,
          hints: [],
          citations: [],
          follow_up: null
        }
      ]);
      setLoading(false);
      return;
    }

    // If the question names another document in the library, answer from that one.
    let targetDoc = primaryDoc;
    const msgLower = msg.toLowerCase();
    const named = docs.find((d) => d.id !== primaryDoc?.id &&
      cleanDocumentTitle(d.filename).toLowerCase().length > 3 &&
      msgLower.includes(cleanDocumentTitle(d.filename).toLowerCase()));
    if (named) {
      targetDoc = named;
      setSelectedDocId(named.id);
    }
    const targetTitle = targetDoc ? cleanDocumentTitle(targetDoc.filename) : docTitle;

    // Retrieve the document's text from this browser (IndexedDB)
    let docContext = '';
    if (targetDoc) {
      try {
        const rec = await getDocumentText(targetDoc.id);
        docContext = rec?.fullText || '';
      } catch {
        // ignore
      }
    }

    // 2. Try backend endpoint if running
    try {
      const res = await fetch('/api/tutor/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          student_id: 'default_student',
          message: msg,
          current_topic: targetTitle,
          doc_ids: targetDoc ? [targetDoc.id] : null,
          doc_name: targetDoc ? targetDoc.filename : null,
          // Passages from this browser, used when the server doesn't hold the document
          context_chunks: pickPassages(docContext, msg),
          chat_history: messages.map((m) => ({ role: m.role, content: m.content })),
        }),
      });

      if (res.ok) {
        const data = await res.json();
        setMessages((p) => [
          ...p,
          {
            role: 'assistant',
            content: data.reply,
            hints: data.hints_provided || [],
            citations: data.citations || [targetTitle],
            follow_up: data.follow_up_question,
          },
        ]);
        setLoading(false);
        return;
      }
    } catch {
      // backend offline
    }

    // 3. Grounded local Socratic synthesizer (never shows connection error)
    const localReply = generateLocalSocraticReply(msg, docContext, targetTitle);
    setMessages((p) => [
      ...p,
      {
        role: 'assistant',
        content: localReply.reply,
        hints: localReply.hints_provided,
        citations: localReply.citations,
        follow_up: localReply.follow_up_question,
      },
    ]);
    setLoading(false);
  };

  if (!isOpen) return null;

  return (
    <div
      className="chat-drawer animate-slide-in-right"
      role="dialog"
      aria-label="Leo AI Tutor"
    >
      {/* ── Header (Fixed, strictly non-overlapping) ── */}
      <div
        className="flex items-center justify-between px-4 py-3.5 shrink-0 relative z-10"
        style={{
          borderBottom: '1px solid rgba(59, 130, 246, 0.25)',
          background: '#09122a',
        }}
      >
        <div className="flex items-center gap-3">
          <div
            className="h-8 w-8 rounded-xl flex items-center justify-center shrink-0"
            style={{
              background: 'linear-gradient(135deg,#2563eb,#0284c7)',
              boxShadow: '0 2px 10px rgba(37,99,235,0.30)',
            }}
          >
            <Bot className="h-4 w-4 text-white" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <p className="text-sm font-semibold text-white leading-tight">Leo — AI Tutor</p>
              <span className="text-[10px] px-2 py-0.5 rounded-full bg-blue-950/80 text-blue-300 border border-blue-500/30 font-mono font-semibold flex items-center gap-1">
                <Sparkles className="h-2.5 w-2.5 text-cyan-300" />
                <span>Gemini</span>
              </span>
            </div>
            {docs.length > 1 ? (
              <select
                value={primaryDoc?.id || ''}
                onChange={(e) => {
                  const next = docs.find((d) => d.id === e.target.value);
                  setSelectedDocId(e.target.value);
                  if (next) {
                    // Say which notes Leo now uses, so an earlier greeting naming another document isn't misleading
                    setMessages((p) => [...p, {
                      role: 'assistant',
                      content: `Switched to "${cleanDocumentTitle(next.filename)}". I'll answer from these notes now.`,
                      hints: [], citations: [], follow_up: null,
                    }]);
                  }
                }}
                className="text-[11px] text-slate-300 bg-[#0c1838] border border-blue-500/30 rounded px-1 py-0.5 max-w-[210px] truncate"
                title="Document Leo answers from"
                aria-label="Document Leo answers from"
              >
                {docs.map((d) => (
                  <option key={d.id} value={d.id}>{cleanDocumentTitle(d.filename)}</option>
                ))}
              </select>
            ) : (
              <p className="text-[11px] text-slate-400 truncate max-w-[210px]" title={docTitle}>
                Grounded in {docTitle}
              </p>
            )}
          </div>
        </div>

        <div className="flex items-center gap-1">
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg transition-colors text-slate-400 hover:text-white hover:bg-blue-950/50"
            aria-label="Close tutor"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* ── Quick Prompts (Fixed bar, horizontal scroll, no overlap) ── */}
      <div
        className="flex gap-2 px-3 py-2.5 overflow-x-auto shrink-0 relative z-10"
        style={{ borderBottom: '1px solid rgba(59, 130, 246, 0.20)', background: '#070e20' }}
      >
        {dynamicPrompts.map((q, i) => (
          <button
            key={i}
            onClick={() => send(q)}
            className="shrink-0 text-[11px] px-2.5 py-1.5 rounded-lg font-medium whitespace-nowrap transition-colors hover:bg-blue-900/40 truncate max-w-xs"
            style={{
              background: 'rgba(37,99,235,0.15)',
              border: '1px solid rgba(59,130,246,0.30)',
              color: '#93c5fd',
            }}
          >
            {q}
          </button>
        ))}
      </div>

      {/* ── Messages (Strictly scrolling viewport with min-h-0) ── */}
      <div className="flex-1 min-h-0 overflow-y-auto px-4 py-4 space-y-4 bg-[#060c1c]">
        {messages.map((m, i) => (
          <div
            key={i}
            className={`flex flex-col gap-1 ${m.role === 'user' ? 'items-end' : 'items-start'}`}
          >
            <div
              className="max-w-[88%] px-3.5 py-2.5 rounded-2xl text-sm leading-relaxed"
              style={
                m.role === 'user'
                  ? {
                      background: 'linear-gradient(135deg,#2563eb,#1d4ed8)',
                      color: '#fff',
                      borderBottomRightRadius: '4px',
                      boxShadow: '0 2px 10px rgba(37,99,235,0.25)',
                    }
                  : {
                      background: '#0c1838',
                      border: '1px solid rgba(59, 130, 246, 0.25)',
                      color: '#f1f5f9',
                      borderBottomLeftRadius: '4px',
                      boxShadow: '0 2px 8px rgba(0, 0, 0, 0.30)',
                    }
              }
            >
              <p className="whitespace-pre-wrap text-[13px]">{renderInlineMarkdown(m.content)}</p>

              {/* Hints */}
              {m.hints?.length > 0 && (
                <div
                  className="mt-2.5 pt-2.5 space-y-1"
                  style={{ borderTop: '1px solid rgba(59, 130, 246, 0.20)' }}
                >
                  <p className="text-[11px] font-semibold text-blue-400">
                    Guided hints:
                  </p>
                  {m.hints.map((h, hi) => (
                    <p key={hi} className="text-[12px] text-slate-300">
                      {hi + 1}. {h}
                    </p>
                  ))}
                </div>
              )}

              {/* Citations */}
              {m.citations?.length > 0 && (
                <div
                  className="flex items-center gap-1.5 mt-2 pt-2"
                  style={{ borderTop: '1px solid rgba(59, 130, 246, 0.20)' }}
                >
                  <BookOpen className="h-3 w-3 shrink-0 text-blue-400" />
                  <span className="text-[10.5px] text-slate-400">
                    {m.citations.join(', ')}
                  </span>
                </div>
              )}

              {/* Follow-up suggestion */}
              {m.follow_up && (
                <button
                  onClick={() => send(m.follow_up)}
                  className="mt-2 flex items-center gap-1.5 text-[11px] font-medium transition-opacity hover:opacity-80 text-cyan-400 hover:text-cyan-300"
                >
                  <ChevronDown className="h-3 w-3" />
                  {m.follow_up}
                </button>
              )}
            </div>
          </div>
        ))}

        {loading && (
          <div className="flex items-center gap-2 text-[12px] text-blue-400">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            <span>Leo is formulating Socratic guidance...</span>
          </div>
        )}

        <div ref={bottomRef} />
      </div>

      {/* ── Input Bar (Fixed at bottom) ── */}
      <div
        className="px-4 py-3 bg-[#09122a] shrink-0 relative z-10"
        style={{ borderTop: '1px solid rgba(59, 130, 246, 0.25)' }}
      >
        <form
          onSubmit={(e) => { e.preventDefault(); send(); }}
          className="flex items-center gap-2"
        >
          <input
            ref={inputRef}
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={`Ask Leo about ${docTitle}...`}
            className="flex-1 min-w-0 px-3.5 py-2.5 text-sm rounded-xl outline-none transition-colors border border-blue-500/30 text-white bg-[#060c1c] focus:bg-[#0c1838] focus:border-blue-400 placeholder-slate-500"
            style={{
              caretColor: '#60a5fa',
            }}
          />
          <button
            type="submit"
            disabled={!input.trim() || loading}
            className="h-10 w-10 rounded-xl flex items-center justify-center shrink-0 transition-all disabled:opacity-35"
            style={{
              background: 'linear-gradient(135deg,#2563eb,#1d4ed8)',
              boxShadow: '0 2px 10px rgba(37,99,235,0.30)',
            }}
          >
            <Send className="h-4 w-4 text-white" />
          </button>
        </form>
      </div>
    </div>
  );
}
