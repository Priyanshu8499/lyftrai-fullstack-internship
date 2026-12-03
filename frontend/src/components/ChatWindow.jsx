import React, { useEffect, useRef } from "react";
import {
  ArrowRight,
  Compass,
  Lightbulb,
  PenLine,
  Sparkles,
} from "lucide-react";
import MessageBubble from "./MessageBubble";

const suggestions = [
  {
    icon: <Lightbulb size={17} />,
    title: "Explain something",
    prompt: "Explain a complex topic in a simple, clear way.",
  },
  {
    icon: <PenLine size={17} />,
    title: "Help me write",
    prompt: "Help me draft a thoughtful message about…",
  },
  {
    icon: <Compass size={17} />,
    title: "Plan a project",
    prompt: "Help me break a new project into practical steps.",
  },
  {
    icon: <Sparkles size={17} />,
    title: "Explore an idea",
    prompt: "Help me explore an idea I have been thinking about.",
  },
];

export default function ChatWindow({
  messages,
  isLoading,
  loadingLabel = "Jimmy is thinking",
  onSuggestion,
  onLoadEarlier,
  hasEarlier,
  loadingEarlier,
  historyError,
}) {
  const conversationRef = useRef(null);
  const lastMessageRef = useRef(messages[messages.length - 1]);
  const latestUserRef = useRef(null);
  const keepNewTurnAtTopRef = useRef(false);

  const loadEarlier = async () => {
    const panel = conversationRef.current;
    if (!panel || loadingEarlier) return;
    const previousHeight = panel.scrollHeight;
    await onLoadEarlier?.();
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        if (conversationRef.current) {
          conversationRef.current.scrollTop +=
            conversationRef.current.scrollHeight - previousHeight;
        }
      }),
    );
  };

  useEffect(() => {
    const lastMessage = messages[messages.length - 1];
    if (lastMessage !== lastMessageRef.current) {
      if (lastMessage?.role === "user") {
        keepNewTurnAtTopRef.current = true;
        latestUserRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (lastMessage && keepNewTurnAtTopRef.current) {
        // Keep the new prompt at the top while its answer arrives.
        keepNewTurnAtTopRef.current = false;
      } else if (lastMessage) {
        // Opening a saved conversation should still show its newest response.
        conversationRef.current?.scrollTo({
          top: conversationRef.current.scrollHeight,
          behavior: "smooth",
        });
      } else {
        keepNewTurnAtTopRef.current = false;
      }
      lastMessageRef.current = lastMessage;
    }
  }, [messages]);

  const latestUserIndex = messages.reduce(
    (latestIndex, message, index) => message.role === "user" ? index : latestIndex,
    -1,
  );

  return (
    <div className="conversation-scroll" ref={conversationRef}>
      {messages.length === 0 && !isLoading && (
        <section className="welcome-screen">
          <div className="welcome-mark">
            <Sparkles size={22} />
          </div>
          <p className="welcome-overline">A little help goes a long way</p>
          <h1>
            Good to see you.
            <br />
            <span>What’s on your mind?</span>
          </h1>
          <p className="welcome-copy">
            Ask a question, work through an idea, or just get started.
          </p>
          <div className="suggestion-grid">
            {suggestions.map((item) => (
              <button
                key={item.title}
                className="suggestion-card"
                onClick={() => onSuggestion(item.prompt)}
              >
                <span className="suggestion-icon">{item.icon}</span>
                <span className="suggestion-text">
                  <strong>{item.title}</strong>
                  <span>{item.prompt}</span>
                </span>
                <ArrowRight size={16} className="suggestion-arrow" />
              </button>
            ))}
          </div>
        </section>
      )}
      {messages.length > 0 && (
        <div className="message-list">
          {hasEarlier && (
            <button className="load-earlier" onClick={loadEarlier} disabled={loadingEarlier}>
              {loadingEarlier ? "Loading earlier messages…" : historyError ? "Try loading earlier messages again" : "Load earlier messages"}
            </button>
          )}
          {messages.map((msg, i) => (
              <MessageBubble
                key={`${msg.id ?? msg.localId ?? i}-${msg.role}`}
                message={msg}
                anchorRef={i === latestUserIndex ? latestUserRef : undefined}
              />
          ))}
          {isLoading && (
            <article className="assistant-message">
              <div className="assistant-avatar">
                <Sparkles size={16} />
              </div>
              <div className="assistant-content">
                <div className="assistant-name">Jimmy</div>
                <div
                  className="typing-indicator"
                  aria-label={loadingLabel}
                >
                  <span />
                  <span />
                  <span />
                </div>
                <span className="loading-label">{loadingLabel}</span>
              </div>
            </article>
          )}
        </div>
      )}
    </div>
  );
}
