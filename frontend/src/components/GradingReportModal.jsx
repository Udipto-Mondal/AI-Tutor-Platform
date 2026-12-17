import React, { useEffect } from 'react';
import { 
  Trophy, 
  Clock, 
  CheckCircle2, 
  XCircle, 
  AlertTriangle, 
  Sparkles, 
  ArrowRight, 
  BookOpen, 
  Target,
  FileCheck,
  Zap,
  X
} from 'lucide-react';
import confetti from 'canvas-confetti';
import MathText from './MathText';

export default function GradingReportModal({ report, onClose, onNavigateToStudyPlan, onNavigateToRadar }) {
  useEffect(() => {
    if (report && report.percentage >= 70) {
      try {
        confetti({
          particleCount: 80,
          spread: 70,
          origin: { y: 0.6 }
        });
      } catch (e) {
        // Confetti fallback
      }
    }
  }, [report]);

  if (!report) return null;

  const isPassing = report.percentage >= 70;

  return (
    <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-md flex items-center justify-center p-4 overflow-y-auto">
      <div className="bg-[#0a1329] w-full max-w-4xl max-h-[90vh] flex flex-col p-6 sm:p-8 space-y-6 border border-blue-500/30 rounded-2xl shadow-2xl my-auto animate-in zoom-in-95 duration-200 text-slate-100">
        
        {/* Header Summary Banner */}
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-slate-800 pb-5">
          <div className="flex items-center gap-4">
            <div className={`p-4 rounded-2xl ${
              isPassing 
                ? 'bg-gradient-to-tr from-emerald-600 to-teal-500 shadow-md shadow-emerald-500/20' 
                : 'bg-gradient-to-tr from-amber-500 to-orange-500 shadow-md shadow-amber-500/20'
            }`}>
              <Trophy className="h-8 w-8 text-white" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-xl sm:text-2xl font-extrabold text-white">
                  Assessment Diagnostic Report
                </h2>
                <span className="text-xs px-2.5 py-0.5 rounded-full bg-blue-950/60 text-blue-300 font-mono border border-blue-800">
                  {report.quiz_id}
                </span>
              </div>
              <p className="text-xs sm:text-sm text-slate-400 mt-0.5">
                {report.summary_feedback}
              </p>
            </div>
          </div>

          <button
            onClick={onClose}
            className="text-slate-400 hover:text-white p-2 rounded-lg hover:bg-blue-950/60 self-start sm:self-center transition-colors"
            aria-label="Close report"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Quick Stats Cards */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div className="p-3.5 rounded-xl bg-[#0c1838] border border-blue-500/20 text-center shadow-sm">
            <span className="text-[11px] text-slate-400 uppercase font-mono font-semibold">Score</span>
            <div className="text-xl sm:text-2xl font-extrabold text-white mt-1">
              <span className="gradient-text-primary">{report.overall_score}</span> / {report.max_score}
            </div>
          </div>

          <div className="p-3.5 rounded-xl bg-[#0c1838] border border-blue-500/20 text-center shadow-sm">
            <span className="text-[11px] text-slate-400 uppercase font-mono font-semibold">Proficiency</span>
            <div className={`text-xl sm:text-2xl font-extrabold mt-1 ${isPassing ? 'text-emerald-400' : 'text-amber-400'}`}>
              {report.percentage}%
            </div>
          </div>

          <div className="p-3.5 rounded-xl bg-[#0c1838] border border-blue-500/20 text-center shadow-sm">
            <span className="text-[11px] text-slate-400 uppercase font-mono font-semibold">Duration</span>
            <div className="text-xl sm:text-2xl font-extrabold text-white mt-1 flex items-center justify-center gap-1">
              <Clock className="h-4 w-4 text-slate-400" />
              <span>{Math.round(report.total_time_seconds)}s</span>
            </div>
          </div>

          <div className="p-3.5 rounded-xl bg-[#0c1838] border border-blue-500/20 text-center shadow-sm">
            <span className="text-[11px] text-slate-400 uppercase font-mono font-semibold">Weak Alerts</span>
            <div className="text-xl sm:text-2xl font-extrabold text-rose-400 mt-1">
              {report.weak_topics_flagged.length}
            </div>
          </div>
        </div>

        {/* Weak Topic Alert Box if present */}
        {report.weak_topics_flagged.length > 0 && (
          <div className="p-4 rounded-xl bg-rose-950/40 border border-rose-900/60 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <AlertTriangle className="h-5 w-5 text-rose-400 shrink-0" />
              <div>
                <h4 className="text-xs font-bold text-rose-300">
                  Knowledge Tracing: Weak Concepts Flagged for Remediation
                </h4>
                <p className="text-xs text-rose-300/90">
                  Focus revision on: <span className="font-bold text-white">{report.weak_topics_flagged.join(', ')}</span>
                </p>
              </div>
            </div>
            <button
              onClick={() => { onClose(); onNavigateToStudyPlan(); }}
              className="btn-primary text-xs py-2 px-3 self-end sm:self-center shrink-0"
            >
              <span>Build Remediation Plan</span>
              <ArrowRight className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* Detailed Question By Question Analysis */}
        <div className="overflow-y-auto space-y-4 pr-1 flex-1 max-h-96">
          <h3 className="text-sm font-bold text-white flex items-center gap-2">
            <FileCheck className="h-4 w-4 text-blue-400" />
            <span>Question-by-Question Diagnostic Breakdown</span>
          </h3>

          {report.question_results.map((q, idx) => (
            <div 
              key={q.question_id || idx}
              className="p-4 rounded-xl bg-[#0c1838] border border-blue-500/20 shadow-xs space-y-3"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-2">
                  <span className="h-6 w-6 rounded-full bg-blue-950/70 text-blue-300 text-xs font-bold flex items-center justify-center font-mono border border-blue-800">
                    #{idx + 1}
                  </span>
                  <span className="text-xs font-bold text-white">
                    {q.topic}
                  </span>
                  <span className="text-[10.5px] px-2 py-0.5 rounded bg-slate-800/80 text-slate-300 font-mono border border-slate-700">
                    {q.question_type}
                  </span>
                </div>

                <div className="flex items-center gap-2">
                  <span className={`text-xs font-mono font-bold ${q.score >= 0.7 ? 'text-emerald-400' : 'text-amber-400'}`}>
                    {(q.score * 100).toFixed(0)}%
                  </span>
                  {q.is_correct ? (
                    <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                  ) : (
                    <XCircle className="h-4 w-4 text-rose-400" />
                  )}
                </div>
              </div>

              {/* OCR transcription for handwritten */}
              {q.extracted_text && (
                <div className="p-2.5 rounded-lg bg-[#060d1d] border border-blue-500/25 text-xs font-mono text-blue-300">
                  <span className="text-[10px] text-slate-400 block mb-0.5 font-semibold">Transcribed Solution / Submission:</span>
                  <MathText text={q.extracted_text} />
                </div>
              )}

              {/* Rubric item points */}
              {q.rubric_breakdown && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-1">
                  {q.rubric_breakdown.map((r, rIdx) => (
                    <div key={rIdx} className="p-2 rounded-lg bg-[#081024] border border-blue-500/15 text-[11px] flex items-center justify-between">
                      <span className="text-slate-300">{r.criterion}</span>
                      <span className={`font-mono font-bold ${r.passed ? 'text-emerald-400' : 'text-amber-400'}`}>
                        {r.earned_points}/{r.max_points} pts
                      </span>
                    </div>
                  ))}
                </div>
              )}

              {/* AI Feedback */}
              <p className="text-xs text-slate-200 bg-blue-950/40 p-2.5 rounded-lg border border-blue-900/50 leading-relaxed">
                 <MathText text={q.feedback} />
              </p>

              {/* Where the answer is in the student's notes */}
              {q.source_passage && (
                <div className="p-2.5 rounded-lg bg-emerald-950/30 border border-emerald-500/25 text-xs">
                  <span className="text-[10px] text-emerald-300 block mb-1 font-semibold">
                    From your notes{q.source_doc ? ` · ${q.source_doc.replace(/\.(pdf|md|txt|docx?|pptx)$/i, '')}` : ''}{q.source_section ? ` › ${q.source_section}` : ''}
                  </span>
                  <blockquote className="text-slate-200 leading-relaxed border-l-2 border-emerald-500/50 pl-2.5 italic">
                    <MathText text={q.source_passage} />
                  </blockquote>
                </div>
              )}

              {/* Remedial tip */}
              {q.remedial_tip && (
                <p className="text-[11px] text-amber-300 font-medium">
                   Study Tip: <MathText text={q.remedial_tip} />
                </p>
              )}
            </div>
          ))}
        </div>

        {/* Footer Actions */}
        <div className="pt-4 border-t border-slate-800 flex flex-col sm:flex-row items-center justify-between gap-3">
          <button
            onClick={() => { onClose(); onNavigateToRadar(); }}
            className="btn-secondary text-xs py-2 px-4 w-full sm:w-auto"
          >
            <Target className="h-4 w-4 text-blue-400" />
            <span>View Mastery Radar Analytics</span>
          </button>

          <div className="flex items-center gap-3 w-full sm:w-auto justify-end">
            <button
              onClick={onClose}
              className="text-xs text-slate-400 hover:text-white py-2 px-3 font-medium transition-colors"
            >
              Close
            </button>
            <button
              onClick={() => { onClose(); onNavigateToStudyPlan(); }}
              className="btn-primary text-xs py-2 px-4 w-full sm:w-auto"
            >
              <Zap className="h-4 w-4" />
              <span>Personalized Study Plan</span>
            </button>
          </div>
        </div>

      </div>
    </div>
  );
}
