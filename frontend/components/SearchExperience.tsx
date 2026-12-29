"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { searchVideos } from "@/lib/api";
import type { PlayerState, SegmentDocument, VideoResult } from "@/lib/types";
import { CloseIcon, SearchIcon, WaveIcon } from "./Icons";
import { ResultCard } from "./ResultCard";
import {
  TranscriptPanel,
  type TranscriptPanelTarget,
} from "./TranscriptPanel";

const SUGGESTIONS = [
  "peak finding",
  "dynamic programming",
  "microservices",
  "data warehouse",
];

function initialPlayerFor(result: VideoResult): PlayerState {
  const first = result.matches[0];
  return {
    startSecond: Math.floor((first?.document.start_ms ?? 0) / 1000),
    autoplay: false,
    nonce: 0,
    activeSegmentId: first?.document.id ?? null,
  };
}

function SearchSkeleton() {
  return (
    <div className="results-list" aria-hidden="true">
      {[0, 1, 2].map((index) => (
        <div className="result-card skeleton-card" key={index}>
          <div className="skeleton-media shimmer" />
          <div className="skeleton-matches">
            <div className="skeleton-line w-40 shimmer" />
            <div className="skeleton-line w-90 shimmer" />
            <div className="skeleton-line w-80 shimmer" />
            <div className="skeleton-line w-70 shimmer" />
          </div>
        </div>
      ))}
    </div>
  );
}

export function SearchExperience() {
  const [query, setQuery] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [results, setResults] = useState<VideoResult[]>([]);
  const [players, setPlayers] = useState<Record<string, PlayerState>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchTimeMs, setSearchTimeMs] = useState<number | null>(null);
  const [hasSearched, setHasSearched] = useState(false);
  const [panel, setPanel] = useState<TranscriptPanelTarget | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const runSearch = useCallback(async (rawQuery: string, updateUrl = true) => {
    const q = rawQuery.trim();
    if (!q) {
      return;
    }
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setError(null);
    setResults([]);
    setPlayers({});
    setSearchTimeMs(null);
    setActiveQuery(q);
    setHasSearched(true);
    setPanel(null);

    if (updateUrl && typeof window !== "undefined") {
      const url = new URL(window.location.href);
      url.searchParams.set("q", q);
      window.history.replaceState(
        null,
        "",
        `${url.pathname}${url.search}${url.hash}`,
      );
    }

    try {
      const { results: nextResults, searchTimeMs: ms } =
        await searchVideos(q, controller.signal);
      if (controller.signal.aborted) {
        return;
      }
      const nextPlayers: Record<string, PlayerState> = {};
      for (const result of nextResults) {
        nextPlayers[result.videoId] = initialPlayerFor(result);
      }
      setResults(nextResults);
      setPlayers(nextPlayers);
      setSearchTimeMs(ms);
    } catch (err: unknown) {
      if (controller.signal.aborted) {
        return;
      }
      if ((err as Error).name === "AbortError") {
        return;
      }
      setError(
        err instanceof Error
          ? err.message
          : "Something went wrong while searching.",
      );
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, []);

  const clearSearch = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setQuery("");
    setActiveQuery("");
    setResults([]);
    setPlayers({});
    setSearchTimeMs(null);
    setError(null);
    setLoading(false);
    setHasSearched(false);
    setPanel(null);
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href);
      url.searchParams.delete("q");
      window.history.replaceState(
        null,
        "",
        `${url.pathname}${url.search}${url.hash}`,
      );
    }
  }, []);

  // Load ?q=... on first visit (shareable search URLs).
  useEffect(() => {
    const initialQuery =
      new URLSearchParams(window.location.search).get("q")?.trim() ?? "";
    if (initialQuery) {
      setQuery(initialQuery);
      void runSearch(initialQuery, false);
    }
    return () => abortRef.current?.abort();
  }, [runSearch]);

  // Debounced search-as-you-type.
  useEffect(() => {
    const trimmed = query.trim();
    if (trimmed === activeQuery) {
      return;
    }
    if (trimmed.length === 0) {
      if (hasSearched) {
        clearSearch();
      }
      return;
    }
    if (trimmed.length < 2) {
      return;
    }
    const timer = window.setTimeout(() => {
      void runSearch(trimmed);
    }, 320);
    return () => window.clearTimeout(timer);
  }, [query, activeQuery, hasSearched, runSearch, clearSearch]);

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = query.trim();
    if (trimmed) {
      void runSearch(trimmed);
    }
  };

  const applySuggestion = (suggestion: string) => {
    setQuery(suggestion);
    void runSearch(suggestion);
  };

  const playAt = useCallback(
    (videoId: string, startMs: number, segmentId: string) => {
      setPlayers((previous) => {
        const current = previous[videoId] ?? {
          startSecond: 0,
          autoplay: false,
          nonce: 0,
          activeSegmentId: null,
        };
        return {
          ...previous,
          [videoId]: {
            startSecond: Math.max(0, Math.floor(startMs / 1000)),
            autoplay: true,
            nonce: current.nonce + 1,
            activeSegmentId: segmentId,
          },
        };
      });
    },
    [],
  );

  const openTranscript = useCallback((result: VideoResult) => {
    setPanel({
      videoId: result.videoId,
      title: result.title,
      channel: result.channel,
    });
  }, []);

  const closeTranscript = useCallback(() => setPanel(null), []);

  const seekFromPanel = useCallback(
    (document: SegmentDocument) => {
      if (!panel) {
        return;
      }
      playAt(panel.videoId, document.start_ms, document.id);
    },
    [panel, playAt],
  );

  const totalMatches = useMemo(
    () => results.reduce((sum, result) => sum + result.matchCount, 0),
    [results],
  );
  const activeSegmentId =
    panel !== null ? (players[panel.videoId]?.activeSegmentId ?? null) : null;

  return (
    <div className="app-shell">
      <header className="site-header">
        <a className="brand" href="/" onClick={clearSearch}>
          <span className="brand-mark" aria-hidden="true">
            <WaveIcon />
          </span>
          <span className="brand-copy">
            <span className="brand-name">LectureSearch</span>
            <span className="brand-tag">spoken-word search</span>
          </span>
        </a>
        <span className="header-chip">Transcripts · Timestamps · Video</span>
      </header>

      <main>
        <section
          className={`hero${hasSearched ? " hero--compact" : ""}`}
          aria-label="Search"
        >
          <div className="hero-inner">
            <p className="eyebrow">Search the spoken word</p>
            <h1>Find the exact moment it was said.</h1>
            {!hasSearched && (
              <p className="hero-subtitle">
                Search across lecture transcripts by keyword, then jump
                straight to that timestamp in the video.
              </p>
            )}

            <form className="search-form" onSubmit={handleSubmit} role="search">
              <SearchIcon className="search-form-icon" />
              <input
                type="search"
                className="search-input"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search transcripts... e.g. “peak finding”"
                aria-label="Search lecture transcripts"
                autoComplete="off"
                spellCheck={false}
                enterKeyHint="search"
              />
              {query && (
                <button
                  type="button"
                  className="search-clear"
                  onClick={clearSearch}
                  aria-label="Clear search"
                >
                  <CloseIcon />
                </button>
              )}
              <button type="submit" className="search-submit">
                Search
              </button>
            </form>

            {!hasSearched && (
              <div className="suggestions" aria-label="Suggested searches">
                <span className="suggestions-label">Try</span>
                {SUGGESTIONS.map((suggestion) => (
                  <button
                    key={suggestion}
                    type="button"
                    className="suggestion-chip"
                    onClick={() => applySuggestion(suggestion)}
                  >
                    {suggestion}
                  </button>
                ))}
              </div>
            )}
          </div>
        </section>

        {!hasSearched && !error && (
          <section className="landing-details" aria-label="How it works">
            <div className="detail-card">
              <span className="detail-index">01</span>
              <h3>Search every spoken word</h3>
              <p>
                Full-text keyword search over lecture transcripts, ranked by
                relevance and matching highlights.
              </p>
            </div>
            <div className="detail-card">
              <span className="detail-index">02</span>
              <h3>Jump to the moment</h3>
              <p>
                Every matching segment carries its timestamp, so the embedded
                player can start right where the words were said.
              </p>
            </div>
            <div className="detail-card">
              <span className="detail-index">03</span>
              <h3>Read the full transcript</h3>
              <p>
                Open the transcript panel for any result and click timestamps
                to move through the video.
              </p>
            </div>
          </section>
        )}

        {hasSearched && (
          <section className="results-section" aria-live="polite">
            <div className="results-head">
              <div>
                <p className="eyebrow">Search results</p>
                <h2 className="results-title">
                  {loading
                    ? `Searching for “${activeQuery}”...`
                    : results.length > 0
                      ? `${totalMatches.toLocaleString()} ${
                          totalMatches === 1 ? "match" : "matches"
                        } across ${results.length} ${
                          results.length === 1 ? "video" : "videos"
                        }`
                      : `No matches for “${activeQuery}”`}
                </h2>
              </div>
              {!loading && !error && results.length > 0 && (
                <div className="results-tools">
                  {searchTimeMs !== null && (
                    <span className="perf-chip">
                      {searchTimeMs} ms search
                    </span>
                  )}
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={clearSearch}
                  >
                    New search
                  </button>
                </div>
              )}
            </div>

            {error && (
              <div className="error-card" role="alert">
                <div>
                  <p className="eyebrow">Search failed</p>
                  <p className="error-message">{error}</p>
                </div>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => void runSearch(activeQuery)}
                >
                  Retry
                </button>
              </div>
            )}

            {loading && !error && <SearchSkeleton />}

            {!loading && !error && results.length === 0 && (
              <div className="empty-state">
                <div className="empty-glyph" aria-hidden="true">
                  <SearchIcon />
                </div>
                <h3>Nothing matched “{activeQuery}”</h3>
                <p>
                  Try fewer or different words, check the spelling, or explore
                  one of the suggestions below.
                </p>
                <div className="suggestions suggestions--centered">
                  {SUGGESTIONS.map((suggestion) => (
                    <button
                      key={suggestion}
                      type="button"
                      className="suggestion-chip"
                      onClick={() => applySuggestion(suggestion)}
                    >
                      {suggestion}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {!loading && !error && results.length > 0 && (
              <div className="results-list">
                {results.map((result) => (
                  <ResultCard
                    key={result.videoId}
                    result={result}
                    player={
                      players[result.videoId] ?? initialPlayerFor(result)
                    }
                    onPlayAt={playAt}
                    onOpenTranscript={openTranscript}
                  />
                ))}
              </div>
            )}
          </section>
        )}
      </main>

      <footer className="site-footer">
        <span>LectureSearch</span>
        <span>Find it. Click it. Watch it.</span>
      </footer>

      <TranscriptPanel
        panel={panel}
        query={activeQuery}
        activeSegmentId={activeSegmentId}
        onSeek={seekFromPanel}
        onClose={closeTranscript}
      />
    </div>
  );
}
