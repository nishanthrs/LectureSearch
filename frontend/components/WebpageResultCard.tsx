import type { WebpageResult } from "@/lib/types";
import { formatUploadDate } from "@/lib/format";
import { HighlightedText } from "./HighlightedText";
import { ExternalIcon } from "./Icons";

interface WebpageResultCardProps {
  result: WebpageResult;
}

export function WebpageResultCard({ result }: WebpageResultCardProps) {
  const domainInitial = result.domain.trim().charAt(0).toUpperCase() || "W";
  const metaParts = [
    result.author,
    result.publishedTs ? formatUploadDate(result.publishedTs) : null,
    result.wordCount > 0
      ? `${result.wordCount.toLocaleString()} words`
      : null,
  ].filter(Boolean) as string[];

  return (
    <article className="webpage-card">
      <div className="webpage-top">
        <div className="webpage-source">
          <span className="webpage-domain-icon" aria-hidden="true">
            {domainInitial}
          </span>
          <div className="webpage-source-copy">
            <span className="webpage-domain">
              {result.siteName || result.domain}
            </span>
            <span className="webpage-domain-url">{result.domain}</span>
          </div>
        </div>
        {result.publishedTs ? (
          <span className="webpage-date">
            {formatUploadDate(result.publishedTs)}
          </span>
        ) : null}
      </div>

      <div className="webpage-main">
        <h2 className="webpage-title">
          <a href={result.url} target="_blank" rel="noreferrer">
            {result.title}
          </a>
        </h2>
        {metaParts.length > 0 && (
          <p className="webpage-meta">{metaParts.join(" · ")}</p>
        )}

        <a
          className="webpage-passage-link"
          href={result.passageUrl}
          target="_blank"
          rel="noreferrer"
          aria-label={`Open matching passage in ${result.title}`}
        >
          <span className="webpage-passage-meta">
            <span className="eyebrow">Matching passage</span>
            {result.heading && (
              <span className="chapter-chip">{result.heading}</span>
            )}
          </span>
          <blockquote className="webpage-passage">
            <HighlightedText html={result.highlight} />
          </blockquote>
          <span className="webpage-open">
            <ExternalIcon className="webpage-open-icon" />
            Open at this passage
          </span>
        </a>
      </div>
    </article>
  );
}
