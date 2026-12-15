"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

import { useLanguage } from "@/components/LanguageProvider";
import { Button, Card } from "@/components/ui";
import { ApiError, postChat, type ChatToolCall } from "@/lib/api";

type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  tools?: ChatToolCall[];
  disclaimer?: string;
};

function newId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function toolSummary(call: ChatToolCall): string {
  const args = call.arguments;
  const parts = Object.entries(args)
    .filter(([, value]) => value !== null && value !== undefined && value !== "")
    .map(([key, value]) => `${key}=${String(value)}`)
    .slice(0, 4);
  return parts.length > 0 ? `${call.name} (${parts.join(", ")})` : call.name;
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
      const response = await postChat(question, locale);
      setMessages((current) => [
        ...current,
        {
          id: newId(),
          role: "assistant",
          text: response.answer,
          tools: response.tools_used,
          disclaimer: response.disclaimer || copy.askDisclaimer,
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
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-8">
      <header className="flex flex-col gap-3">
        <h1 className="text-3xl sm:text-4xl">{copy.askTitle}</h1>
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
                <details className="border-t border-ink/10 pt-3">
                  <summary className="cursor-pointer text-base font-medium text-ink">
                    {copy.askHowTitle}
                  </summary>
                  <ul className="mt-3 flex list-disc flex-col gap-1 pl-5 text-base text-ink/80">
                    {message.tools.map((tool, index) => (
                      <li key={`${tool.name}-${index}`}>{toolSummary(tool)}</li>
                    ))}
                  </ul>
                </details>
              ) : null}

              {message.disclaimer ? (
                <p className="text-base leading-relaxed text-ink/70">
                  {message.disclaimer}
                </p>
              ) : null}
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
        <div className="flex items-center justify-between gap-3">
          <p className="text-base text-ink/60">{copy.askDisclaimer}</p>
          <Button type="submit" disabled={pending || !input.trim()}>
            {copy.askSend}
          </Button>
        </div>
      </form>
    </div>
  );
}
