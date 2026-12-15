"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

import { useLanguage } from "@/components/LanguageProvider";
import { Button, Card } from "@/components/ui";
import { ApiError, postChat, type ChatToolCall } from "@/lib/api";
import type { Copy } from "@/lib/i18n";

type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  tools?: ChatToolCall[];
};

function newId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

const TOOL_LABEL_KEYS = {
  get_price: "toolGetPrice",
  get_trend: "toolGetTrend",
  compare_mandis: "toolCompareMandis",
  get_weather: "toolGetWeather",
  get_signal: "toolGetSignal",
} as const;

const ARG_LABEL_KEYS = {
  crop: "toolArgCrop",
  mandi: "toolArgMandi",
  district: "toolArgDistrict",
  days: "toolArgDays",
  origin_mandi: "toolArgOriginMandi",
} as const;

function toolLabel(name: string, copy: Copy): string {
  const key = TOOL_LABEL_KEYS[name as keyof typeof TOOL_LABEL_KEYS];
  if (!key) {
    return name;
  }
  return copy[key];
}

function argLabel(key: string, copy: Copy): string {
  const mapped = ARG_LABEL_KEYS[key as keyof typeof ARG_LABEL_KEYS];
  if (!mapped) {
    return key;
  }
  return copy[mapped];
}

/** Readable “How I found this” line: translated tool + arguments. */
export function formatToolDisclosure(call: ChatToolCall, copy: Copy): string {
  const label = toolLabel(call.name, copy);
  const args = call.arguments ?? {};
  const parts = Object.entries(args)
    .filter(([, value]) => value !== null && value !== undefined && value !== "")
    .map(([key, value]) => `${argLabel(key, copy)}: ${String(value)}`);
  if (parts.length === 0) {
    return label;
  }
  return `${label} — ${parts.join(" · ")}`;
}

export default function AskPage() {
  const { copy, locale } = useLanguage();
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const suggestions = [
    copy.askSuggestion1,
    copy.askSuggestion2,
    copy.askSuggestion3,
    copy.askSuggestion4,
  ];

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, pending]);

  async function sendQuestion(raw: string) {
    const question = raw.trim();
    if (!question || pending) {
      return;
    }

    setError(null);
    setInput("");
    setMessages((current) => [
      ...current,
      { id: newId(), role: "user", text: question },
    ]);
    setPending(true);

    try {
      // Always send the UI locale — agent must not guess language from Hinglish alone.
      const response = await postChat(question, locale);
      const tools = Array.isArray(response.tools_used)
        ? response.tools_used.filter((tool) => Boolean(tool?.name))
        : [];
      setMessages((current) => [
        ...current,
        {
          id: newId(),
          role: "assistant",
          text: response.answer,
          tools,
        },
      ]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : copy.askError);
    } finally {
      setPending(false);
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void sendQuestion(input);
  }

  return (
    <div className="mx-auto flex w-full min-w-0 max-w-2xl flex-col gap-8">
      <header className="flex flex-col gap-3">
        <h1 className="break-words text-3xl sm:text-4xl">{copy.askTitle}</h1>
        <p className="text-base leading-relaxed text-ink/80">{copy.askSubtitle}</p>
      </header>

      {messages.length === 0 ? (
        <section className="flex flex-col gap-3" aria-label={copy.askSuggested}>
          <p className="text-base font-medium text-ink">{copy.askSuggested}</p>
          <div className="flex flex-col gap-2">
            {suggestions.map((suggestion) => (
              <button
                key={suggestion}
                type="button"
                className="border border-sand bg-sand px-4 py-3 text-left text-base text-ink transition-colors hover:border-ink disabled:opacity-50"
                disabled={pending}
                onClick={() => void sendQuestion(suggestion)}
              >
                {suggestion}
              </button>
            ))}
          </div>
        </section>
      ) : null}

      <section className="flex flex-col gap-4" aria-live="polite">
        {messages.length === 0 && !pending ? (
          <p className="text-base text-ink/70">{copy.askEmpty}</p>
        ) : null}

        {messages.map((message) =>
          message.role === "user" ? (
            <div key={message.id} className="flex justify-end">
              <p className="max-w-[90%] border border-green bg-green px-4 py-3 text-base text-cream">
                {message.text}
              </p>
            </div>
          ) : (
            <Card key={message.id} className="flex flex-col gap-4 p-5 sm:p-6">
              <p className="whitespace-pre-wrap text-base leading-relaxed text-ink">
                {message.text}
              </p>

              {message.tools && message.tools.length > 0 ? (
                <details className="border-t border-ink/10 pt-3" open>
                  <summary className="cursor-pointer text-base font-medium text-ink">
                    {copy.askHowTitle}
                  </summary>
                  <ul className="mt-3 flex list-disc flex-col gap-2 pl-5 text-base leading-relaxed text-ink/80">
                    {message.tools.map((tool, index) => (
                      <li key={`${tool.name}-${index}`} className="break-words">
                        {formatToolDisclosure(tool, copy)}
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}

              <p className="border-t border-ink/10 pt-3 text-base leading-relaxed text-ink/70">
                {copy.askDisclaimer}
              </p>
            </Card>
          ),
        )}

        {pending ? (
          <Card className="p-5 text-base text-ink/70 sm:p-6">{copy.askThinking}</Card>
        ) : null}

        {error ? (
          <Card className="border-dashed p-5 text-base text-down sm:p-6">{error}</Card>
        ) : null}

        <div ref={bottomRef} />
      </section>

      <form
        onSubmit={onSubmit}
        className="sticky bottom-0 flex flex-col gap-3 border-t border-sand bg-cream py-4"
      >
        <label className="sr-only" htmlFor="ask-input">
          {copy.askPlaceholder}
        </label>
        <textarea
          id="ask-input"
          name="message"
          rows={3}
          value={input}
          disabled={pending}
          placeholder={copy.askPlaceholder}
          className="w-full resize-y border border-sand bg-sand px-4 py-3 text-base text-ink placeholder:text-ink/50"
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              void sendQuestion(input);
            }
          }}
        />
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <p className="min-w-0 text-base leading-relaxed text-ink/60">
            {copy.askDisclaimer}
          </p>
          <Button
            type="submit"
            className="w-full shrink-0 sm:w-auto"
            disabled={pending || !input.trim()}
          >
            {copy.askSend}
          </Button>
        </div>
      </form>
    </div>
  );
}
