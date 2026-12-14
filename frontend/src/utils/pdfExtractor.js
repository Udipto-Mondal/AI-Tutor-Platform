/**
 * Client-Side Document & PDF Text Extractor
 * Extracts authentic text, detects language, extracts chapter titles/headings,
 * and chunks content for real RAG and quiz generation in the browser.
 */

import * as pdfjsLib from 'pdfjs-dist';

// Configure worker for Vite and production deployments
if (typeof window !== 'undefined') {
  try {
    pdfjsLib.GlobalWorkerOptions.workerSrc = new URL(
      'pdfjs-dist/build/pdf.worker.min.mjs',
      import.meta.url
    ).toString();
  } catch {
    pdfjsLib.GlobalWorkerOptions.workerSrc = `https://unpkg.com/pdfjs-dist@${pdfjsLib.version || '4.0.0'}/build/pdf.worker.min.mjs`;
  }
}

/**
 * Extract full text and structure from an uploaded File (PDF, TXT, MD)
 * @param {File} file 
 * @returns {Promise<{ fullText: string, topics: string[], chapters: Array<{title: string, text: string}>, isBangla: boolean, numPages: number }>}
 */
/**
 * Cleans and sanitizes raw PDF/Document text:
 * Strips unicode replacement character (\uFFFD), unprintable chars,
 * fixes broken ligatures and common OCR/PDF font mapping artifacts.
 */
export function sanitizeExtractedText(str) {
  if (!str) return '';
  return str
    // Strip unicode replacement characters (\uFFFD -> '')
    .replace(/\uFFFD+/g, ' ')
    // Normalize zero-width, non-breaking spaces, and control chars
    .replace(/[\u00A0\u2000-\u200B\u202F\u205F\uFEFF]/g, ' ')
    .replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g, '')
    // Fix common unicode ligatures
    .replace(/\uFB00/g, 'ff')
    .replace(/\uFB01/g, 'fi')
    .replace(/\uFB02/g, 'fl')
    .replace(/\uFB03/g, 'ffi')
    .replace(/\uFB04/g, 'ffl')
    .replace(/\uFB05/g, 'ft')
    .replace(/\uFB06/g, 'st')
    // Fix common OCR / textbook decoding anomalies
    .replace(/\bQ!JESTIONS\b/gi, 'QUESTIONS')
    .replace(/\bQ!UESTIONS\b/gi, 'QUESTIONS')
    .replace(/\bAPP LE\b/gi, 'APPLE')
    .replace(/\bMcDOWELL\b/gi, 'McDowell')
    .replace(/the\s+[\uFFFD\.\·]+\s*CODING/gi, 'the CODING')
    // Fix hyphenated line wraps (e.g. "com-\nplexity" -> "complexity")
    .replace(/([a-zA-Z]{3,})-\s*\n\s*([a-zA-Z]{3,})/g, '$1$2')
    // Collapse redundant spaces and blank lines
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

/**
 * Extract full text and structure from an uploaded File (PDF, TXT, MD)
 * @param {File} file 
 * @returns {Promise<{ fullText: string, topics: string[], chapters: Array<{title: string, text: string}>, isBangla: boolean, numPages: number, pages?: Array<{pageNumber: number, text: string}> }>}
 */
export async function extractDocumentContent(file) {
  const ext = (file.name.split('.').pop() || '').toLowerCase();

  if (ext === 'txt' || ext === 'md' || ext === 'markdown') {
    const rawText = await file.text();
    const sanitized = sanitizeExtractedText(rawText);
    return processExtractedText(sanitized, file.name, 1, [{ pageNumber: 1, text: sanitized }]);
  }

  if (ext === 'pdf') {
    try {
      const buffer = await file.arrayBuffer();
      const loadingTask = pdfjsLib.getDocument({
        data: new Uint8Array(buffer),
        useWorkerFetch: false,
        isEvalSupported: false,
        useSystemFonts: true
      });

      const pdf = await loadingTask.promise;
      const numPages = pdf.numPages;
      const pagesData = [];

      // Extract up to 60 pages to maintain speedy browser performance
      const maxPages = Math.min(numPages, 60);
      for (let i = 1; i <= maxPages; i++) {
        try {
          const page = await pdf.getPage(i);
          const content = await page.getTextContent();
          // Keep the PDF's own line breaks so headings such as "3 Method" stay on
          // their own line (joining everything with spaces hid every heading).
          let pageRaw = '';
          let lastY = null;
          for (const item of content.items) {
            const y = Array.isArray(item.transform) ? item.transform[5] : null;
            if (lastY !== null && y !== null && Math.abs(y - lastY) > 2 && !pageRaw.endsWith('\n')) {
              pageRaw += '\n';
            }
            pageRaw += item.str || '';
            pageRaw += item.hasEOL ? '\n' : ' ';
            lastY = y;
          }
          const cleanedPage = sanitizeExtractedText(pageRaw);
          if (cleanedPage && cleanedPage.length > 5) {
            pagesData.push({ pageNumber: i, text: cleanedPage });
          }
        } catch (pageErr) {
          console.warn(`Error reading page ${i}:`, pageErr);
        }
      }

      const fullText = pagesData.map(p => p.text).join('\n\n');
      return processExtractedText(fullText, file.name, numPages, pagesData);
    } catch (pdfErr) {
      console.error('PDF extraction failed, falling back to text stream:', pdfErr);
      // Fallback: try raw text decode in case it contains readable streams
      try {
        const raw = await file.text();
        // A real PDF's raw bytes are compressed streams, never readable notes:
        // indexing them produced thousands of garbage "chunks". Only plain-text
        // files mislabelled as .pdf get this fallback.
        if (raw.startsWith('%PDF')) throw pdfErr;
        const readable = sanitizeExtractedText(raw.replace(/[^\x20-\x7E\u0980-\u09FF\n\r\t]/g, ' '));
        if (readable.length > 200) {
          return processExtractedText(readable, file.name, 1, [{ pageNumber: 1, text: readable }]);
        }
      } catch {
        // ignore
      }
      throw pdfErr;
    }
  }

  // Fallback for other files
  const fallbackText = await file.text().catch(() => '');
  const sanitizedFallback = sanitizeExtractedText(fallbackText);
  return processExtractedText(sanitizedFallback, file.name, 1, [{ pageNumber: 1, text: sanitizedFallback }]);
}

/**
 * Process text, extract topics/chapters, and detect language
 */
function processExtractedText(fullText, filename, numPages, pagesData = []) {
  const isBangla = /[\u0980-\u09FF]/.test(fullText);

  // Extract chapters / sections
  const chapters = extractChapters(fullText, isBangla);
  
  // Extract topic list
  let topics = [];
  if (chapters.length > 0) {
    topics = chapters.map(c => c.title).filter(t => isStudyTopic(t));
  } else {
    topics = generateFallbackTopics(fullText, filename, isBangla);
  }

  // Ensure unique, clean topics
  const uniqueTopics = Array.from(new Set(topics.filter(t => t && t.trim().length > 2))).slice(0, 10);

  // If still empty, supply default
  if (uniqueTopics.length === 0) {
    uniqueTopics.push(isBangla ? 'মূল বিষয়বস্তু ও বিশ্লেষণ' : 'Core Overview & Analysis');
  }

  return {
    fullText,
    topics: uniqueTopics,
    chapters,
    isBangla,
    numPages,
    pages: pagesData
  };
}

/**
 * Extracts chapter titles and sections from text
 */
function extractChapters(text, isBangla) {
  const lines = text.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
  const chapters = [];

  // A heading is a whole short line: "3 Method", "2.1 Related Work", "IV. RESULTS",
  // "Chapter 2: Arrays", "# Title", "১. ভূমিকা", "অধ্যায় ২".
  const markdownHeaderRegex = /^#{1,3}\s+(.+)$/;
  const numberedRegex = /^(?:[১-৯][০-৯]*|\d{1,2}(?:\.\d{1,2}){0,2})\.?\s*[\.\:\-]?\s+(\S.{2,70})$/;
  const romanRegex = /^[IVX]{1,4}\.\s+(\S.{2,60})$/;
  const keywordRegex = isBangla
    ? /^(?:অধ্যায়\s*[১-৯০-৯0-9]+|দৃশ্য\s*[১-৯০-৯0-9]+)\s*[\:\-\.]?\s*(.*)$/
    : /^(?:Chapter|Section|Part)\s+[\dIVX]+\s*[\:\-\.]?\s*(.*)$/i;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.length > 90) continue;
    let title = null;
    let m = line.match(markdownHeaderRegex);
    if (m) title = m[1];
    else if (/^(?:Abstract|References|Bibliography|Acknowledge?ments?|Appendix(?:\s+[A-Z\d].{0,50})?)$/i.test(line)) title = line;
    else if ((m = line.match(keywordRegex))) title = line;
    else if ((m = line.match(numberedRegex)) || (m = line.match(romanRegex))) title = line;
    if (!title) continue;
    const cleanTitle = cleanHeading(title);
    if (isMeaningfulHeading(cleanTitle)) {
      chapters.push({ title: cleanTitle, lineIndex: i });
    }
  }

  // Deduplicate (tables of contents repeat headings) and attach each section's text
  const uniqueChapters = [];
  const seen = new Set();
  for (let i = 0; i < chapters.length; i++) {
    const ch = chapters[i];
    const key = ch.title.toLowerCase().replace(/[^a-z\u0980-\u09ff]/g, '');
    if (seen.has(key)) continue;
    seen.add(key);
    const nextLineIdx = chapters[i + 1] ? chapters[i + 1].lineIndex : lines.length;
    const sliceText = lines.slice(ch.lineIndex, nextLineIdx).join('\n');
    if (sliceText.split(/\s+/).length < 25) continue; // a heading with no body (e.g. a contents line)
    uniqueChapters.push({ title: ch.title, text: sliceText.slice(0, 20000) });
  }

  return uniqueChapters.slice(0, 25);
}

/** Sections worth quizzing on (not the reference list or acknowledgements). */
export function isStudyTopic(t) {
  return isMeaningfulHeading(t) && !/^(?:references|bibliography|acknowledge?ments?)$/i.test(String(t).trim());
}

/**
 * True for a real section title, false for junk such as "0.964 0" (a table row),
 * figure labels, page numbers or long sentences.
 */
export function isMeaningfulHeading(raw) {
  if (!raw) return false;
  const t = String(raw)
    .replace(/^#+\s*/, '')
    .replace(/^(?:chapter|section|part)\s+[\dIVX]+\s*[\:\-\.]?\s*/i, '')
    .replace(/^(?:অধ্যায়|দৃশ্য)\s*[১-৯০-৯0-9]+\s*[\:\-\.]?\s*/, '')
    // Strip "3.1", "3.1.", "১.", "IV." numbering. Roman numerals need a dot so
    // words like "Vision" keep their first letter.
    .replace(/^(?:(?:[১-৯][০-৯]*|\d{1,2}(?:\.\d{1,2}){0,2})\.?\s*[\:\-]?\s*|[IVX]{1,4}\.\s+)/, '')
    .trim();
  if (t.length < 3 || t.length > 70) return false;
  const chars = t.replace(/\s+/g, '');
  const letters = (chars.match(/[A-Za-z\u0980-\u09FF]/g) || []).length;
  if (letters / chars.length < 0.7) return false;
  if (!/[A-Za-z]{3,}|[\u0980-\u09FF]{2,}/.test(t)) return false;
  if (!/^[A-Z\u0980-\u09FF]/.test(t)) return false;
  if (t.split(/\s+/).length > 9) return false;
  if (/[.,;]$/.test(t) || /\.{2,}|=|https?:|www\./i.test(t)) return false;
  if (/^(?:fig(?:ure)?|table|eq(?:uation)?|page)\b/i.test(t)) return false;
  return true;
}

export function cleanDocumentTitle(filename) {
  if (!filename) return 'Study Material';
  let clean = filename
    .replace(/\.[^/.]+$/, '') // remove extension (.pdf, .md, etc.)
    .replace(/\[[^\]]*\]/g, '') // remove brackets like [EnglishOnlineClub.com]
    .replace(/\([^)]*\)/g, '') // remove parens like (6th Edition)
    .replace(/[-_]+/g, ' ')
    .replace(/\b(?:189|programming questions(?:\s+(?:and|&)\s+solutions)?|edition|pdf|ebook|download|www\.[^\s]+)\b/gi, '')
    .replace(/\s+/g, ' ')
    .trim();

  // Strip dangling trailing prepositions & conjunctions
  let prev = '';
  while (prev !== clean) {
    prev = clean;
    clean = clean.replace(/[\s\-_–—,:;]+(?:and|or|for|with|by|to|of|in|at|&)\s*$/i, '').trim();
    clean = clean.replace(/[\s\-_–—,:;]+$/i, '').trim();
  }

  if (!clean || clean.length < 2) {
    clean = filename.replace(/\.[^/.]+$/, '').trim();
  }
  return clean;
}

export function cleanTopicString(str) {
  if (!str) return 'Core Concepts';
  let clean = str
    .replace(/^Comprehensive Overview \((.*)\)$/i, '$1')
    .replace(/\[[^\]]*\]/g, '')
    .replace(/\([^)]*\)/g, '')
    .replace(/\b(?:189|programming questions(?:\s+(?:and|&)\s+solutions)?|edition|pdf|ebook|download|www\.[^\s]+)\b/gi, '')
    .replace(/\s+/g, ' ')
    .trim();

  // Strip dangling trailing prepositions & conjunctions
  let prev = '';
  while (prev !== clean) {
    prev = clean;
    clean = clean.replace(/[\s\-_–—,:;]+(?:and|or|for|with|by|to|of|in|at|&)\s*$/i, '').trim();
    clean = clean.replace(/[\s\-_–—,:;]+$/i, '').trim();
  }
  return clean || 'Core Concepts';
}

function cleanHeading(str) {
  return str
    .replace(/\[[^\]]*\]/g, '')
    .replace(/[._\-–—]+$/g, '')
    .replace(/^\d+[\s\t]+www\.[^\s]+/i, '')
    .replace(/\.{2,}/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * Intelligent topic generation without noisy filenames
 */
function generateFallbackTopics(text, filename, isBangla) {
  const sample = (text || '').toLowerCase();
  const cleanTitle = cleanDocumentTitle(filename);

  if (isBangla) {
    return [
      `${cleanTitle}: মূল বিষয়বস্তু ও ভূমিকা`,
      'প্রধান ঘটনাপ্রবাহ ও তথ্য বিশ্লেষণ',
      'উদ্ধৃতি, উপাত্ত ও প্রেক্ষাপট অনুধাবন',
      'সারমর্ম, ফলাফল ও সামগ্রিক মূল্যায়ন'
    ];
  }

  // Detect explicit coding / CS algorithms content (strictly avoid false positives on words like 'graph' or 'complexity')
  const isCoding = (
    /\b(?:data structures?|binary search trees?|dynamic programming|asymptotic complexity|big-?o notation|hash maps?|linked lists?|breadth-first search|depth-first search|sorting algorithms?)\b/i.test(sample) ||
    /\b(?:leetcode|cracking the coding|algorithms? and data structures?)\b/i.test(filename)
  );

  if (isCoding) {
    return [
      'Data Structures & Asymptotic Analysis',
      'Algorithm Design & Edge Cases',
      'Problem Solving & Invariants',
      'System Architecture & Trade-offs'
    ];
  }

  // Detect machine learning / neural networks content
  const isML = (
    /\b(?:neural networks?|gradient descent|loss function|backpropagation chain rule|convolutional neural|activation function)\b/i.test(sample) ||
    /deep[\s_-]?learning|neural[\s_-]?network/i.test(filename)
  );

  if (isML) {
    return [
      'Neural Architectures & Forward Pass',
      'Loss Functions & Optimization',
      'Backpropagation & Gradients',
      'Regularization & Convergence'
    ];
  }

  // General academic, medical, research or corporate document
  return [
    `${cleanTitle}: Overview & Objectives`,
    'Key Findings & Data Analysis',
    'Methodologies, Observations & Evidence',
    'Conclusions, Impact & Recommendations'
  ];
}
