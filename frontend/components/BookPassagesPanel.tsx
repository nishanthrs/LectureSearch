"use client";

import { useEffect, useState } from "react";
import { fetchBookPassages } from "@/lib/api";
import { formatBookLocation } from "@/lib/format";
import type { BookPassageDocument } from "@/lib/types";
import { CloseIcon } from "./Icons";
import { QueryHighlight } from "./QueryHighlight";

export interface BookPanelTarget {
  bookId: string;
  title: string;
  author?: string;
  format?: string;
  passageId?: string;
}

interface BookPassagesPanelProps {
  panel: BookPanelTarget | null;
  query: string;
  onClose: () => void;
}

export function BookPassagesPanel({
  panel,
  query,
  onClose,
}: BookPassagesPanelProps) {
  const [passages, setPassages] = useState<BookPassageDocument[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retryKey, setRetryKey] = useState(0);
  const [activePassageId, setActivePassageId] = useState<string | null>(null);

  useEffect(() => {
    setActivePassageId(panel?.passageId ?? null);
    if (!panel) {
      setPassages([]);
      setError(null);
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setPassages([]);

    fetchBookPassages(panel.bookId, controller.signal)
      .then((docs) => {
        if (!controller.signal.aborted) {
          setPassages(docs);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        if ((err as Error).name === "AbortError") {
          return;
        }
        setError(
          err instanceof Error ? err.message : "Could not load book passages.",
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => controller.abort();
  }, [panel, retryKey]);

  useEffect(() => {
    if (!panel) {
      return;
    }
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [panel, onClose]);

  useEffect(() => {
    if (loading || !activePassageId) {
      return;
    }
    const row = document.getElementById(`book-passage-${activePassageId}`);
    row?.scrollIntoView({ block: "nearest" });
  }, [loading, passages, activePassageId]);

  if (!panel) {
    return null;
  }

  const subtitleParts = [
    panel.author,
    panel.format?.toUpperCase(),
    !loading && passages.length > 0
      ? `${passages.length.toLocaleString()} passages`
      : null,
  ].filter(Boolean) as string[];

  return (
    <div
      className="transcript-overlay"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <aside
        className="transcript-panel book-passages-panel"
        role="dialog"
        aria-modal="true"
        aria-label={`Book passages for ${panel.title}`}
      >
        <header className="transcript-header">
          <div className="transcript-heading">
            <p className="eyebrow">Book passages</p>
            <h2>{panel.title}</h2>
            <p className="transcript-subtitle">
              {subtitleParts.join(" · ")}
            </p>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label="Close book passages"
          >
            <CloseIcon />
          </button>
        </header>

        <div className="transcript-body">
          {loading && (
            <div
              className="transcript-skeleton"
              aria-label="Loading book passages"
            >
              {Array.from({ length: 7 }).map((_, index) => (
                <div className="transcript-skeleton-row" key={index}>
                  <div className="skeleton-pill shimmer" />
                  <div className="transcript-skeleton-lines">
                    <div className="skeleton-line w-90 shimmer" />
                    <div className="skeleton-line w-80 shimmer" />
                    <div className="skeleton-line w-60 shimmer" />
                  </div>
                </div>
              ))}
            </div>
          )}

          {!loading && error && (
            <div className="transcript-error">
              <p>{error}</p>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => setRetryKey((value) => value + 1)}
              >
                Try again
              </button>
            </div>
          )}

          {!loading && !error && passages.length === 0 && (
            <div className="transcript-empty">
              No text passages were found for this book.
            </div>
          )}

          {!loading &&
            !error &&
            passages.map((passage) => {
              const location = formatBookLocation({
                location_type: passage.location_type,
                page_number: passage.page_number,
                loc: passage.loc,
                passage_index: passage.passage_index,
              });
              const isActive = activePassageId === passage.id;
              return (
                <div
                  key={passage.id}
                  id={`book-passage-${passage.id}`}
                  className={`transcript-row${isActive ? " is-active" : ""}`}
                >
                  <button
                    type="button"
                    className="timestamp-btn book-location-btn"
                    onClick={() => setActivePassageId(passage.id)}
                    aria-label={`Mark passage at ${location}`}
                    title={`Mark passage at ${location}`}
                  >
                    {location}
                  </button>
                  <div className="transcript-copy">
                    {passage.heading && (
                      <span className="chapter-chip">{passage.heading}</span>
                    )}
                    <p>
                      <QueryHighlight text={passage.content} query={query} />
                    </p>
                  </div>
                </div>
              );
            })}
        </div>

        <footer className="transcript-footer">
          Click any page or loc label to mark a passage. Locations come from PDF
          page numbers or EPUB reading-order character offsets.
        </footer>
      </aside>
    </div>
  );
}
