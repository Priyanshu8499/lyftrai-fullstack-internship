import { lazy, memo, Suspense, useState } from "react";
import { Check, Copy, Sparkles } from "lucide-react";
import { getMediaAssetUrl } from "../utils/api";

const MarkdownContent = lazy(() => import("./MarkdownContent"));

function MessageBubble({ message, anchorRef }) {
  const { role, content } = message;
  const media = message.metadata?.media_url
    ? {
        url: getMediaAssetUrl(message.metadata.media_url),
        type: message.metadata.media_type,
        mimeType: message.metadata.media_mime_type,
      }
    : null;
  const [copied, setCopied] = useState(false);

  if (role === "user")
    return (
      <div className="message-row message-row--user" ref={anchorRef}>
        <div className="user-message">{content}</div>
      </div>
    );
  if (role === "system")
    return (
      <div className="notice-message" role="status">
        {content}
      </div>
    );

  const copyResponse = async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      /* Clipboard may be unavailable in insecure contexts. */
    }
  };

  return (
    <article className="assistant-message" data-testid="assistant-message">
      <div className="assistant-avatar">
        <Sparkles size={16} />
      </div>
      <div className="assistant-content">
        <div className="assistant-name">Jimmy</div>
        <div className="markdown-body">
          <Suspense fallback={<span className="markdown-loading">Preparing response…</span>}>
            <MarkdownContent content={content} />
          </Suspense>
        </div>
        {media?.type === "image" && (
          <img className="generated-media" src={media.url} alt="Image created by Jimmy" loading="lazy" />
        )}
        {media?.type === "video" && (
          <video className="generated-media generated-video" controls preload="metadata" aria-label="Video created by Jimmy">
            <source src={media.url} type={media.mimeType} />
            Your browser does not support video playback.
          </video>
        )}
        <div className="message-tools">
          <button onClick={copyResponse} aria-label="Copy response">
            {copied ? <Check size={14} /> : <Copy size={14} />}
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
      </div>
    </article>
  );
}

export default memo(MessageBubble);
