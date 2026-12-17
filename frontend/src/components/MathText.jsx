import React, { useMemo } from 'react';
import katex from 'katex';

/**
 * MathText
 * Renders text that may contain LaTeX maths: $...$ / \( ... \) inline and
 * $$...$$ / \[ ... \] as display maths, typeset with KaTeX. Everything else is
 * shown as plain text (line breaks kept). Bad LaTeX falls back to its source
 * instead of breaking the page.
 */

const MATH_RE = /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$)/g;

function renderMath(src, display) {
  try {
    return katex.renderToString(src, { displayMode: display, throwOnError: false, strict: 'ignore', output: 'html' });
  } catch {
    return null;
  }
}

// LaTeX written without $ delimiters (Gemini often does this in MCQ options and feedback),
// e.g. "\\frac{dL}{dw} = \\delta \\cdot a". A run of maths-like words that contains at least one
// \\command is typeset; ordinary prose around it stays text.
const CMD_RE = /\\[a-zA-Z]+/;
const TRAIL_PUNCT_RE = /[.,;:!?]+$/;

function isMathToken(tok) {
  const core = tok.replace(TRAIL_PUNCT_RE, '');
  if (!core) return false;
  if (CMD_RE.test(core)) return true;
  if (/[{}^_]/.test(core)) return true;
  if (/^[=+\-*/<>≤≥≈×·()[\]|0-9.,']+$/.test(core)) return true;
  return /^[a-zA-Z]$/.test(core);
}

export function splitBareLatex(str) {
  if (!CMD_RE.test(str)) return [{ type: 'text', value: str }];
  const tokens = str.split(/(\s+)/);
  const parts = [];
  let text = '';
  let i = 0;
  while (i < tokens.length) {
    const tok = tokens[i];
    if (tok && !/^\s+$/.test(tok) && isMathToken(tok)) {
      // grow the run over maths tokens and the spaces between them; punctuation ends it
      let j = i;
      let end = i;
      while (j < tokens.length) {
        const t = tokens[j];
        if (!t || /^\s+$/.test(t)) { j += 1; continue; }
        if (!isMathToken(t)) break;
        end = j;
        if (TRAIL_PUNCT_RE.test(t)) break;
        j += 1;
      }
      const run = tokens.slice(i, end + 1).join('');
      const runTokens = tokens.slice(i, end + 1).filter(t => t && !/^\s+$/.test(t));
      if (runTokens.some(t => CMD_RE.test(t))) {
        const trail = (run.match(TRAIL_PUNCT_RE) || [''])[0];
        const body = trail ? run.slice(0, -trail.length) : run;
        if (text) { parts.push({ type: 'text', value: text }); text = ''; }
        parts.push({ type: 'math', value: body.trim(), display: false });
        text = trail;
        i = end + 1;
        continue;
      }
    }
    text += tok;
    i += 1;
  }
  if (text) parts.push({ type: 'text', value: text });
  return parts;
}

export function splitMath(text) {
  const parts = [];
  let last = 0;
  const str = String(text ?? '');
  for (const m of str.matchAll(MATH_RE)) {
    if (m.index > last) parts.push({ type: 'text', value: str.slice(last, m.index) });
    const raw = m[0];
    let display = false;
    let body;
    if (raw.startsWith('$$')) { display = true; body = raw.slice(2, -2); }
    else if (raw.startsWith('\\[')) { display = true; body = raw.slice(2, -2); }
    else if (raw.startsWith('\\(')) { body = raw.slice(2, -2); }
    else { body = raw.slice(1, -1); }
    // "$5 and $10" is money, not maths: a $...$ pair must not start or end with a space
    if (!display && raw.startsWith('$') && /^\s|\s$/.test(body)) {
      parts.push({ type: 'text', value: raw });
    } else {
      parts.push({ type: 'math', value: body.trim(), display });
    }
    last = m.index + raw.length;
  }
  if (last < str.length) parts.push({ type: 'text', value: str.slice(last) });
  // typeset undelimited LaTeX inside the plain-text parts
  return parts.flatMap(p => (p.type === 'text' ? splitBareLatex(p.value) : [p]));
}

export default function MathText({ text, className = '' }) {
  const parts = useMemo(() => splitMath(text), [text]);
  return (
    <span className={`whitespace-pre-wrap break-words ${className}`}>
      {parts.map((p, i) => {
        if (p.type === 'text') return <React.Fragment key={i}>{p.value}</React.Fragment>;
        const html = renderMath(p.value, p.display);
        if (!html) return <code key={i}>{p.value}</code>;
        return p.display
          ? <span key={i} className="block my-2 overflow-x-auto max-w-full" dangerouslySetInnerHTML={{ __html: html }} />
          : <span key={i} className="inline-block max-w-full overflow-x-auto align-middle" dangerouslySetInnerHTML={{ __html: html }} />;
      })}
    </span>
  );
}
