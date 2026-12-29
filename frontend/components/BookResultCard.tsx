import type { BookResult } from "@/lib/types";
import { formatBookLocation, formatUploadDate } from "@/lib/format";
import { HighlightedText } from "./HighlightedText";
import { TranscriptIcon } from "./Icons";

interface BookResultCardProps {
  result: BookResult;
  onOpenPassages: (result: BookResult) => void;
}

export function BookResultCard({
  result,
  onOpenPassages,
}: BookResultCardProps) {
  const formatLabel = (result.format || "book").toUpperCase();
  const location = formatBookLocation(result);
  const sourceLabel = result.publisher || result.author || "Book";
  const passageCount = result.passageCount;
  const metaParts = [
    result.author,
    result.publishedTs
      ? formatUploadDate(result.publishedTs)
      : result.publishedDate,
    result.pageCount ? `${result.pageCount} pages` : null,
    result.wordCount > 0
      ? `${result.wordCount.toLocaleString()} words`
      : null,
  ].filter(Boolean) as string[];

  return (
    <article className="webpage-card book-card">
      <div className="webpage-top">
        <div className="webpage-source">
          <span
            className="webpage-domain-icon book-format-icon"
            aria-hidden="true"
          >
            {formatLabel.charAt(0)}
          </span>
          <div className="webpage-source-copy">
            <span className="webpage-domain">{sourceLabel}</span>
            <span className="webpage-domain-url">
              {[
                formatLabel,
                result.isbn ? `ISBN ${result.isbn}` : null,
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </div>
        </div>
        <span className="book-location-pill">{location}</span>
      </div>

      <div className="webpage-main">
        <h2 className="webpage-title">{result.title}</h2>
        {metaParts.length > 0 && (
          <p className="webpage-meta">{metaParts.join(" · ")}</p>
        )}

        <button
          type="button"
          className="webpage-passage-link book-passage-button"
          onClick={() => onOpenPassages(result)}
          aria-label={`Open all passages from ${result.title}`}
        >
          <span className="webpage-passage-meta">
            <span className="eyebrow">Matching passage</span>
            {result.heading && (
              <span className="chapter-chip">{result.heading}</span>
            )}
            <span className="book-location-chip">{location}</span>
          </span>
          <span className="webpage-passage book-passage-text">
            <HighlightedText html={result.highlight} />
          </span>
          <span className="webpage-open">
            <TranscriptIcon className="webpage-open-icon" />
            View all passages
            {typeof passageCount === "number" && passageCount > 0
              ? ` (${passageCount.toLocaleString()})`
              : ""}
            {result.locationType === "page" ? " · page numbers" : " · loc numbers"}
          </span>
        </button>
      </div>
    </article>
  );
}
