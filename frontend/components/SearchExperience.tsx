"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { searchContent } from "@/lib/api";
import type {
  BookResult,
  PlayerState,
  SearchSource,
  SegmentDocument,
  VideoResult,
  WebpageResult,
} from "@/lib/types";
import {
  BookPassagesPanel,
  type BookPanelTarget,
} from "./BookPassagesPanel";
import { BookResultCard } from "./BookResultCard";
import { CloseIcon, SearchIcon, WaveIcon } from "./Icons";
import { ResultCard } from "./ResultCard";
import {
  TranscriptPanel,
  type TranscriptPanelTarget,
} from "./TranscriptPanel";
import { WebpageResultCard } from "./WebpageResultCard";

const SUGGESTIONS = [
  "peak finding",
  "dynamic programming",
  "microservices",
  "data warehouse",
];

const SOURCE_OPTIONS: ReadonlyArray<{ value: SearchSource; label: string }> = [
  { value: "both", label: "All" },
  { value: "videos", label: "Videos" },
  { value: "webpages", label: "Webpages" },
  { value: "books", label: "Books" },
];

function normalizeSearchSource(value: string | null): SearchSource {
  if (
    value === "videos" ||
    value === "webpages" ||
    value === "books" ||
    value === "both"
  ) {
    return value;
  }
  return "both";
}

function initialPlayerFor(result: VideoResult): PlayerState {
  const first = result.matches[0];
  return {
    startSecond: Math.floor((first?.document.start_ms ?? 0) / 1000),
    autoplay: false,
    nonce: 0,
    activeSegmentId: first?.document.id ?? null,
  };
}

function updateLocationUrl(query: string | null, source: SearchSource) {
  if (typeof window === "undefined") {
    return;
  }
  const url = new URL(window.location.href);
  if (query && query.trim()) {
    url.searchParams.set("q", query.trim());
  } else {
    url.searchParams.delete("q");
  }
  if (source === "both") {
    url.searchParams.delete("type");
  } else {
    url.searchParams.set("type", source);
  }
  window.history.replaceState(
    null,
    "",
    `${url.pathname}${url.search}${url.hash}`,
  );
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
  const [searchType, setSearchType] = useState<SearchSource>("both");
  const [videos, setVideos] = useState<VideoResult[]>([]);
  const [webpages, setWebpages] = useState<WebpageResult[]>([]);
  const [books, setBooks] = useState<BookResult[]>([]);
  const [players, setPlayers] = useState<Record<string, PlayerState>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchTimeMs, setSearchTimeMs] = useState<number | null>(null);
  const [webpageFound, setWebpageFound] = useState<number | null>(null);
  const [bookFound, setBookFound] = useState<number | null>(null);
  const [hasSearched, setHasSearched] = useState(false);
  const [panel, setPanel] = useState<TranscriptPanelTarget | null>(null);
  const [bookPanel, setBookPanel] = useState<BookPanelTarget | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const searchTypeRef = useRef<SearchSource>("both");

  const runSearch = useCallback(
    async (
      rawQuery: string,
      updateUrl = true,
      sourceOverride?: SearchSource,
    ) => {
      const q = rawQuery.trim();
      if (!q) {
        return;
      }
      const source = sourceOverride ?? searchTypeRef.current;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      setLoading(true);
      setError(null);
      setVideos([]);
      setWebpages([]);
      setBooks([]);
      setPlayers({});
      setSearchTimeMs(null);
      setWebpageFound(null);
      setBookFound(null);
      setActiveQuery(q);
      setHasSearched(true);
      setPanel(null);
      setBookPanel(null);

      if (updateUrl) {
        updateLocationUrl(q, source);
      }

      try {
        const result = await searchContent(q, source, controller.signal);
        if (controller.signal.aborted) {
          return;
        }
        const nextPlayers: Record<string, PlayerState> = {};
        for (const video of result.videos) {
          nextPlayers[video.videoId] = initialPlayerFor(video);
        }
        setVideos(result.videos);
        setWebpages(result.webpages);
        setBooks(result.books);
        setPlayers(nextPlayers);
        setSearchTimeMs(result.searchTimeMs);
        setWebpageFound(result.webpageFound ?? null);
        setBookFound(result.bookFound ?? null);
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
    },
    [],
  );

  const clearSearch = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setQuery("");
    setActiveQuery("");
    setVideos([]);
    setWebpages([]);
    setBooks([]);
    setPlayers({});
    setSearchTimeMs(null);
    setWebpageFound(null);
    setBookFound(null);
    setError(null);
    setLoading(false);
    setHasSearched(false);
    setPanel(null);
    setBookPanel(null);
    updateLocationUrl(null, searchTypeRef.current);
  }, []);

  // Load ?q=...&type=... on first visit (shareable search URLs).
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const initialQuery = params.get("q")?.trim() ?? "";
    const initialType = normalizeSearchSource(params.get("type"));
    setSearchType(initialType);
    searchTypeRef.current = initialType;
    if (initialQuery) {
      setQuery(initialQuery);
      void runSearch(initialQuery, false, initialType);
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

  const handleSourceChange = (next: SearchSource) => {
    if (next === searchType) {
      return;
    }
    setSearchType(next);
    searchTypeRef.current = next;
    if (activeQuery && hasSearched) {
      void runSearch(activeQuery, true, next);
    } else {
      updateLocationUrl(query || null, next);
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
    setBookPanel(null);
    setPanel({
      videoId: result.videoId,
      title: result.title,
      channel: result.channel,
    });
  }, []);

  const closeTranscript = useCallback(() => setPanel(null), []);

  const openBookPassages = useCallback((result: BookResult) => {
    setPanel(null);
    setBookPanel({
      bookId: result.bookId,
      title: result.title,
      author: result.author,
      format: result.format,
      passageId: result.id,
    });
  }, []);

  const closeBookPassages = useCallback(() => setBookPanel(null), []);

  const seekFromPanel = useCallback(
    (document: SegmentDocument) => {
      if (!panel) {
        return;
      }
      playAt(panel.videoId, document.start_ms, document.id);
    },
    [panel, playAt],
  );

  const totalVideoMatches = useMemo(
    () => videos.reduce((sum, result) => sum + result.matchCount, 0),
    [videos],
  );
  const webpagePageCount = useMemo(
    () => new Set(webpages.map((result) => result.pageId)).size,
    [webpages],
  );
  const bookCount = useMemo(
    () => new Set(books.map((result) => result.bookId)).size,
    [books],
  );
  const totalWebpageMatches = webpageFound ?? webpages.length;
  const totalBookMatches = bookFound ?? books.length;
  const includeVideos = searchType === "both" || searchType === "videos";
  const includeWebpages = searchType === "both" || searchType === "webpages";
  const includeBooks = searchType === "both" || searchType === "books";
  const hasAnyResults =
    videos.length > 0 || webpages.length > 0 || books.length > 0;
  const activeSegmentId =
    panel !== null ? (players[panel.videoId]?.activeSegmentId ?? null) : null;

  let resultsSummary = `No matches for “${activeQuery}”`;
  if (loading) {
    resultsSummary = `Searching for “${activeQuery}”...`;
  } else if (hasAnyResults) {
    const parts: string[] = [];
    if (includeVideos && videos.length > 0) {
      parts.push(
        `${totalVideoMatches.toLocaleString()} ${
          totalVideoMatches === 1 ? "match" : "matches"
        } across ${videos.length} ${videos.length === 1 ? "video" : "videos"}`,
      );
    }
    if (includeWebpages && webpages.length > 0) {
      parts.push(
        `${totalWebpageMatches.toLocaleString()} webpage ${
          totalWebpageMatches === 1 ? "passage" : "passages"
        } across ${webpagePageCount} ${
          webpagePageCount === 1 ? "page" : "pages"
        }`,
      );
    }
    if (includeBooks && books.length > 0) {
      parts.push(
        `${totalBookMatches.toLocaleString()} book ${
          totalBookMatches === 1 ? "passage" : "passages"
        } across ${bookCount} ${bookCount === 1 ? "book" : "books"}`,
      );
    }
    resultsSummary = parts.join(" · ");
  }

  return (
    <div className="app-shell">
      <header className="site-header">
        <a className="brand" href="/" onClick={clearSearch}>
          <span className="brand-mark" aria-hidden="true">
            <WaveIcon />
          </span>
          <span className="brand-copy">
            <span className="brand-name">LectureSearch</span>
            <span className="brand-tag">lecture, web &amp; book search</span>
          </span>
        </a>
      </header>

      <main>
        <section
          className={`hero${hasSearched ? " hero--compact" : ""}`}
          aria-label="Search"
        >
          <div className="hero-inner">
            <p className="eyebrow">Search lectures, articles &amp; books</p>
            <h1>Find the exact moment it was said.</h1>
            {!hasSearched && (
              <p className="hero-subtitle">
                Search across lecture transcripts, technical articles, and books
                by keyword, then jump straight to that timestamp, passage, or
                page.
              </p>
            )}

            <form className="search-form" onSubmit={handleSubmit} role="search">
              <SearchIcon className="search-form-icon" />
              <input
                type="search"
                className="search-input"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search transcripts, articles, and books... e.g. “peak finding”"
                aria-label="Search lecture transcripts, technical articles, and books"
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

            <div className="source-selector" role="group" aria-label="Search source">
              <span className="source-selector-label">Search in</span>
              <div className="source-options">
                {SOURCE_OPTIONS.map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    className={`source-option${
                      searchType === option.value ? " is-active" : ""
                    }`}
                    aria-pressed={searchType === option.value}
                    onClick={() => handleSourceChange(option.value)}
                  >
                    {option.label}
                  </button>
                ))}
              </div>
            </div>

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

        {hasSearched && (
          <section className="results-section" aria-live="polite">
            <div className="results-head">
              <div>
                <p className="eyebrow">Search results</p>
                <h2 className="results-title">{resultsSummary}</h2>
              </div>
              {!loading && !error && hasAnyResults && (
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
                  onClick={() =>
                    void runSearch(activeQuery, true, searchTypeRef.current)
                  }
                >
                  Retry
                </button>
              </div>
            )}

            {loading && !error && <SearchSkeleton />}

            {!loading && !error && !hasAnyResults && (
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

            {!loading && !error && hasAnyResults && (
              <div className="results-groups">
                {includeVideos && videos.length > 0 && (
                  <div className="results-group">
                    {searchType === "both" && (
                      <div className="group-header">
                        <span className="eyebrow">From videos</span>
                        <span className="count-pill">
                          {videos.length} {videos.length === 1 ? "video" : "videos"}
                        </span>
                      </div>
                    )}
                    <div className="results-list">
                      {videos.map((result) => (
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
                  </div>
                )}

                {includeWebpages && webpages.length > 0 && (
                  <div className="results-group">
                    {searchType === "both" && (
                      <div className="group-header">
                        <span className="eyebrow">From the web</span>
                        <span className="count-pill">
                          {webpages.length}{" "}
                          {webpages.length === 1 ? "passage" : "passages"}
                        </span>
                      </div>
                    )}
                    <div className="results-list webpage-results-list">
                      {webpages.map((result) => (
                        <WebpageResultCard key={result.id} result={result} />
                      ))}
                    </div>
                  </div>
                )}

                {includeBooks && books.length > 0 && (
                  <div className="results-group">
                    {searchType === "both" && (
                      <div className="group-header">
                        <span className="eyebrow">From books</span>
                        <span className="count-pill">
                          {books.length}{" "}
                          {books.length === 1 ? "passage" : "passages"}
                        </span>
                      </div>
                    )}
                    <div className="results-list webpage-results-list">
                      {books.map((result) => (
                        <BookResultCard
                          key={result.id}
                          result={result}
                          onOpenPassages={openBookPassages}
                        />
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </section>
        )}
      </main>

      <TranscriptPanel
        panel={panel}
        query={activeQuery}
        activeSegmentId={activeSegmentId}
        onSeek={seekFromPanel}
        onClose={closeTranscript}
      />

      <BookPassagesPanel
        panel={bookPanel}
        query={activeQuery}
        onClose={closeBookPassages}
      />
    </div>
  );
}
