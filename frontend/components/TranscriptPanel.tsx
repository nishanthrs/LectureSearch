"use client";

import { useEffect, useState } from "react";
import { fetchTranscript } from "@/lib/api";
import { formatTimestamp } from "@/lib/format";
import type { SegmentDocument } from "@/lib/types";
import { CloseIcon } from "./Icons";
import { QueryHighlight } from "./QueryHighlight";

export interface TranscriptPanelTarget {
  videoId: string;
  title: string;
  channel: string;
}

interface TranscriptPanelProps {
  panel: TranscriptPanelTarget | null;
  query: string;
  activeSegmentId: string | null;
  onSeek: (document: SegmentDocument) => void;
  onClose: () => void;
}

export function TranscriptPanel({
  panel,
  query,
  activeSegmentId,
  onSeek,
  onClose,
}: TranscriptPanelProps) {
  const [segments, setSegments] = useState<SegmentDocument[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retryKey, setRetryKey] = useState(0);

  useEffect(() => {
    if (!panel) {
      setSegments([]);
      setError(null);
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setSegments([]);

    fetchTranscript(panel.videoId, controller.signal)
      .then((docs) => {
        if (!controller.signal.aborted) {
          setSegments(docs);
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
          err instanceof Error ? err.message : "Could not load the transcript.",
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

  if (!panel) {
    return null;
  }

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
        className="transcript-panel"
        role="dialog"
        aria-modal="true"
        aria-label={`Transcript for ${panel.title}`}
      >
        <header className="transcript-header">
          <div className="transcript-heading">
            <p className="eyebrow">Full transcript</p>
            <h2>{panel.title}</h2>
            <p className="transcript-subtitle">
              {panel.channel}
              {!loading && segments.length > 0 && (
                <>
                  {" "}
                  · {segments.length.toLocaleString()} segments
                </>
              )}
            </p>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label="Close transcript"
          >
            <CloseIcon />
          </button>
        </header>

        <div className="transcript-body">
          {loading && (
            <div className="transcript-skeleton" aria-label="Loading transcript">
              {Array.from({ length: 9 }).map((_, index) => (
                <div className="transcript-skeleton-row" key={index}>
                  <div className="skeleton-pill shimmer" />
                  <div className="transcript-skeleton-lines">
                    <div className="skeleton-line w-90 shimmer" />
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

          {!loading && !error && segments.length === 0 && (
            <div className="transcript-empty">
              No transcript segments were found for this video.
            </div>
          )}

          {!loading &&
            !error &&
            segments.map((segment) => {
              const isActive = activeSegmentId === segment.id;
              return (
                <div
                  key={segment.id}
                  className={`transcript-row${isActive ? " is-active" : ""}`}
                >
                  <button
                    type="button"
                    className="timestamp-btn"
                    onClick={() => onSeek(segment)}
                    aria-label={`Jump to ${formatTimestamp(segment.start_ms)}`}
                    title={`Jump to ${formatTimestamp(segment.start_ms)}`}
                  >
                    {formatTimestamp(segment.start_ms)}
                  </button>
                  <div className="transcript-copy">
                    {segment.chapter_title && (
                      <span className="chapter-chip">
                        {segment.chapter_title}
                      </span>
                    )}
                    <p>
                      <QueryHighlight text={segment.content} query={query} />
                    </p>
                  </div>
                </div>
              );
            })}
        </div>

        <footer className="transcript-footer">
          Click any timestamp to jump the video to that moment.
        </footer>
      </aside>
    </div>
  );
}
