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
  return parts;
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
