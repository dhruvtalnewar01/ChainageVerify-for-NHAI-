"use client";

import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { usePathname, useSearchParams } from "next/navigation";
import {
  Loader2,
  MessageSquareText,
  RotateCcw,
  Send,
  X,
} from "lucide-react";
import { ApiClientError, sendVerificationChat } from "@/lib/api";
import type { ChatMessageDTO } from "@/lib/types";

export interface AssistantOpenDetail {
  projectId?: string | null;
  findingId?: string | null;
  findingLabel?: string | null;
  prompt?: string;
}

const OPEN_EVENT_NAME = "cv:open-assistant";
const CONTEXT_EVENT_NAME = "cv:assistant-context";

export function dispatchOpenAssistant(detail: AssistantOpenDetail = {}): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent<AssistantOpenDetail>(OPEN_EVENT_NAME, { detail }));
}

export function dispatchAssistantContext(detail: AssistantOpenDetail): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent<AssistantOpenDetail>(CONTEXT_EVENT_NAME, { detail }));
}

interface UiChatEntry {
  id: string;
  role: "user" | "assistant";
  content: string;
  referencedRules?: string[];
  error?: boolean;
}

const DEFAULT_PROMPTS_HOME = [
  "Which deliverables are required for a 4-lane NHAI review?",
  "Compare IRC:SP:73-2018 vs IRC:SP:84-2019 geometry checks.",
  "Summarize risks across my ingested DPR projects.",
];

const DEFAULT_PROMPTS_PROJECT = [
  "Summarize the critical engineering and BOQ risks in this DPR.",
  "Which chainages have repeated geometry or cross-section conflicts?",
  "Prioritize discrepancies for NHAI Pre-Appraisal rectification.",
];

const DEFAULT_PROMPTS_FINDING = [
  "Explain why this observation breaches the cited IRC clause.",
  "Draft a formal NHAI observation query for the DPR consultant.",
  "What verification checks confirm Accept vs Override here?",
];

function renderFormattedInline(text: string): ReactNode[] {
  const tokens = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return tokens.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-[#08131F]">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={idx}
          className="rounded border border-[#A9BDC9]/50 bg-[#EEF4F8] px-1 py-0.5 font-mono text-[0.82em] font-medium text-[#16314A]"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

function renderFormattedMessage(text: string): ReactNode {
  const lines = text.split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();

    if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
      const tableLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        tableLines.push(lines[i].trim());
        i += 1;
      }
      const rows = tableLines
        .filter((ln) => !/^\|(\s*:?-{2,}:?\s*\|)+\s*$/.test(ln))
        .map((ln) =>
          ln
            .slice(1, ln.endsWith("|") ? -1 : undefined)
            .split("|")
            .map((cell) => cell.trim())
        );

      if (rows.length > 0) {
        const [header, ...body] = rows;
        blocks.push(
          <div key={`tbl-${i}`} className="my-2 overflow-x-auto rounded-lg border border-[#A9BDC9]/60">
            <table className="w-full border-collapse text-xs">
              <thead>
                <tr className="bg-[#EEF4F8] text-left font-semibold text-[#08131F]">
                  {header.map((col, ci) => (
                    <th key={ci} className="border-b border-[#A9BDC9]/50 px-2 py-1.5">
                      {renderFormattedInline(col)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {body.map((r, ri) => (
                  <tr key={ri} className="border-b border-[#A9BDC9]/30 last:border-none">
                    {r.map((cell, ci) => (
                      <td key={ci} className="px-2 py-1 text-[#08131F]">
                        {renderFormattedInline(cell)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
        continue;
      }
    }

    const headingMatch = trimmed.match(/^#{1,4}\s+(.+)$/);
    if (headingMatch) {
      blocks.push(
        <p key={`h-${i}`} className="mt-1.5 mb-1 text-sm font-bold text-[#08131F]">
          {renderFormattedInline(headingMatch[1])}
        </p>
      );
      i += 1;
      continue;
    }

    if (!trimmed) {
      blocks.push(<div key={`sp-${i}`} className="h-1.5" />);
      i += 1;
      continue;
    }

    blocks.push(
      <p key={`p-${i}`} className="leading-relaxed">
        {renderFormattedInline(lines[i])}
      </p>
    );
    i += 1;
  }

  return <div className="space-y-1">{blocks}</div>;
}

export function VerificationAssistant() {
  const pathname = usePathname() || "/";
  const searchParams = useSearchParams();

  const routeMatch = pathname.match(/^\/projects\/([^/]+)/);
  const routeProjectId = routeMatch ? decodeURIComponent(routeMatch[1]) : null;
  const queryFindingId = searchParams.get("findingId");

  const [isOpen, setIsOpen] = useState(false);
  const [overrideState, setOverrideState] = useState<{
    pathname: string;
    detail: AssistantOpenDetail;
  } | null>(null);
  const [messages, setMessages] = useState<UiChatEntry[]>([]);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [inputValue, setInputValue] = useState("");
  const [sending, setSending] = useState(false);

  const scrollEndRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const seqRef = useRef(0);

  const activeOverride =
    overrideState && overrideState.pathname === pathname
      ? overrideState.detail
      : null;

  const activeProjectId = activeOverride?.projectId ?? routeProjectId;
  const activeFindingId = activeOverride?.findingId ?? queryFindingId;
  const activeFindingLabel = activeOverride?.findingLabel ?? null;

  useEffect(() => {
    const onOpen = (ev: Event) => {
      const detail = (ev as CustomEvent<AssistantOpenDetail>).detail ?? {};
      if (detail.projectId !== undefined || detail.findingId !== undefined) {
        setOverrideState({
          pathname: window.location.pathname || "/",
          detail,
        });
      }
      setIsOpen(true);
      if (detail.prompt) {
        setInputValue(detail.prompt);
      }
      window.setTimeout(() => {
        inputRef.current?.focus();
      }, 60);
    };

    const onContext = (ev: Event) => {
      const detail = (ev as CustomEvent<AssistantOpenDetail>).detail ?? {};
      setOverrideState({
        pathname: window.location.pathname || "/",
        detail,
      });
    };

    window.addEventListener(OPEN_EVENT_NAME, onOpen);
    window.addEventListener(CONTEXT_EVENT_NAME, onContext);
    return () => {
      window.removeEventListener(OPEN_EVENT_NAME, onOpen);
      window.removeEventListener(CONTEXT_EVENT_NAME, onContext);
    };
  }, []);

  useEffect(() => {
    if (isOpen) {
      scrollEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, isOpen, sending]);

  const activePrompts =
    suggestions.length > 0
      ? suggestions
      : activeFindingId
      ? DEFAULT_PROMPTS_FINDING
      : activeProjectId
      ? DEFAULT_PROMPTS_PROJECT
      : DEFAULT_PROMPTS_HOME;

  const submitPrompt = async (rawText: string) => {
    const trimmed = rawText.trim();
    if (!trimmed || sending) return;

    seqRef.current += 1;
    const userMsgId = `u-${seqRef.current}`;
    const userMsg: UiChatEntry = {
      id: userMsgId,
      role: "user",
      content: trimmed,
    };
    const historyPayload: ChatMessageDTO[] = messages
      .filter((m) => !m.error)
      .slice(-8)
      .map((m) => ({ role: m.role, content: m.content }));

    setMessages((prev) => [...prev, userMsg]);
    setInputValue("");
    setSending(true);

    try {
      const res = await sendVerificationChat({
        message: trimmed,
        project_id: activeProjectId,
        finding_id: activeFindingId,
        route_context: pathname,
        history: historyPayload,
      });

      seqRef.current += 1;
      const assistantMsgId = `a-${seqRef.current}`;
      setMessages((prev) => [
        ...prev,
        {
          id: assistantMsgId,
          role: "assistant",
          content: res.reply,
          referencedRules: res.referenced_rule_ids,
        },
      ]);
      if (res.suggested_prompts.length > 0) {
        setSuggestions(res.suggested_prompts);
      }
    } catch (err) {
      const errMsg =
        err instanceof ApiClientError
          ? err.message
          : err instanceof Error
          ? err.message
          : "Unable to reach verification assistant right now.";
      seqRef.current += 1;
      const errMsgId = `e-${seqRef.current}`;
      setMessages((prev) => [
        ...prev,
        {
          id: errMsgId,
          role: "assistant",
          content: errMsg,
          error: true,
        },
      ]);
    } finally {
      setSending(false);
    }
  };

  const handleFormSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void submitPrompt(inputValue);
  };

  const contextScopeLabel = activeFindingLabel
    ? `Focused on ${activeFindingLabel}`
    : activeFindingId
    ? "Focused on selected observation"
    : activeProjectId
    ? "Scoped to active DPR project"
    : "Workspace & IRC knowledge scope";

  if (!isOpen) {
    return null;
  }

  return (
    <aside
      role="dialog"
      aria-modal="false"
      aria-label="NHAI DPR Scrutiny Assistant"
      data-testid="verification-assistant-drawer"
      className="liquid-glass-drawer fixed right-4 bottom-4 z-50 flex h-[min(620px,calc(100vh-5.5rem))] w-[min(440px,calc(100vw-2rem))] flex-col overflow-hidden rounded-2xl border border-[#2E4F6B]/30 shadow-[0_24px_48px_-16px_rgba(8,19,31,0.34)]"
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-3 border-b border-[#5F7F98]/25 bg-gradient-to-r from-[#08131F] to-[#16314A] px-4 py-3.5 text-[#F5F9FB]">
        <div className="min-w-0 space-y-0.5">
          <div className="flex items-center gap-2">
            <MessageSquareText className="h-4 w-4 shrink-0 text-[#A9BDC9]" strokeWidth={1.9} aria-hidden="true" />
            <h2 className="text-base font-semibold text-[#FFFFFF]">
              Engineering Scrutiny Assistant
            </h2>
          </div>
          <p className="truncate text-xs font-medium text-[#A9BDC9]">
            {contextScopeLabel}
          </p>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {messages.length > 0 ? (
            <button
              type="button"
              onClick={() => {
                setMessages([]);
                setSuggestions([]);
              }}
              aria-label="Clear assistant conversation"
              className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-[#A9BDC9]/25 text-[#E8EFF3] hover:bg-white/10"
            >
              <RotateCcw className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => setIsOpen(false)}
            aria-label="Close Scrutiny Assistant"
            className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-[#A9BDC9]/25 text-[#E8EFF3] hover:bg-white/10"
          >
            <X className="h-4 w-4" strokeWidth={1.9} aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Conversation Body using daisyUI chat component */}
      <div className="flex-1 space-y-3 overflow-y-auto bg-[#F5F8FA]/92 p-4">
        {messages.length === 0 ? (
          <div className="space-y-3">
            <div className="chat chat-start">
              <div className="chat-bubble border border-[#A9BDC9]/60 bg-white/95 text-sm leading-relaxed text-[#08131F] shadow-sm">
                Ask technical questions about this DPR package, IRC:SP:73-2018 or IRC:SP:84-2019 clauses, chainage gaps, horizontal curve thresholds, or BOQ discrepancies.
              </div>
            </div>

            <div className="space-y-1.5 pt-1">
              <p className="text-xs font-semibold text-[#2E4F6B]">
                Suggested Questions
              </p>
              <div className="flex flex-col gap-1.5">
                {activePrompts.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => void submitPrompt(prompt)}
                    className="liquid-glass-btn liquid-hover-btn min-h-[40px] rounded-xl px-3 py-2 text-left text-xs font-semibold text-[#08131F]"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <>
            {messages.map((msg) => (
              <div
                key={msg.id}
                className={`chat ${msg.role === "user" ? "chat-end" : "chat-start"}`}
              >
                <div
                  className={`chat-bubble max-w-[92%] text-sm leading-relaxed ${
                    msg.role === "user"
                      ? "whitespace-pre-wrap bg-[#16314A] text-[#F5F9FB]"
                      : msg.error
                      ? "whitespace-pre-wrap border border-[#E5B4B8] bg-[#FDF2F2] text-[#991B1B]"
                      : "border border-[#A9BDC9]/70 bg-white/95 text-[#08131F] shadow-sm"
                  }`}
                >
                  {msg.role === "assistant" && !msg.error
                    ? renderFormattedMessage(msg.content)
                    : msg.content}
                  {msg.referencedRules && msg.referencedRules.length > 0 ? (
                    <div className="mt-2 flex flex-wrap gap-1.5 border-t border-[#A9BDC9]/35 pt-2">
                      {msg.referencedRules.map((rule) => (
                        <span
                          key={rule}
                          className="tabular-mono rounded border border-[#A9BDC9] bg-[#EEF4F8] px-1.5 py-0.5 text-xs font-semibold text-[#16314A]"
                        >
                          {rule}
                        </span>
                      ))}
                    </div>
                  ) : null}
                </div>
              </div>
            ))}

            {sending ? (
              <div className="chat chat-start">
                <div className="chat-bubble flex items-center gap-2 border border-[#A9BDC9]/70 bg-white/95 text-sm text-[#2E4F6B]">
                  <Loader2 className="h-4 w-4 animate-spin" strokeWidth={1.8} aria-hidden="true" />
                  <span>Reviewing DPR context...</span>
                </div>
              </div>
            ) : null}

            {!sending && suggestions.length > 0 ? (
              <div className="flex flex-wrap gap-1.5 pt-1">
                {suggestions.slice(0, 2).map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => void submitPrompt(prompt)}
                    className="liquid-glass-btn min-h-[34px] rounded-lg px-2.5 py-1 text-left text-xs font-medium text-[#08131F]"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            ) : null}
          </>
        )}
        <div ref={scrollEndRef} />
      </div>

      {/* Input Bar */}
      <form
        onSubmit={handleFormSubmit}
        className="flex items-center gap-2 border-t border-[#5F7F98]/25 bg-white/95 p-3"
      >
        <label htmlFor="assistant-chat-input" className="sr-only">
          Ask engineering scrutiny question
        </label>
        <input
          ref={inputRef}
          id="assistant-chat-input"
          type="text"
          value={inputValue}
          onChange={(e) => setInputValue(e.target.value)}
          placeholder="Ask about findings, IRC clauses, or chainages"
          disabled={sending}
          className="input liquid-glass-input min-w-0 flex-1 px-3 text-sm font-medium text-[#08131F]"
        />
        <button
          type="submit"
          disabled={sending || !inputValue.trim()}
          data-testid="send-assistant-btn"
          aria-label="Send message"
          className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] min-w-[44px] shrink-0 px-3 text-[#F5F9FB] disabled:opacity-50"
        >
          <Send className="h-4 w-4" strokeWidth={1.9} aria-hidden="true" />
        </button>
      </form>
    </aside>
  );
}
