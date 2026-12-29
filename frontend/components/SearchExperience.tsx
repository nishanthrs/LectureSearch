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
  PlayerState,
  SearchSource,
  SegmentDocument,
  VideoResult,
  WebpageResult,
} from "@/lib/types";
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
  { value: "both", label: "Both" },
  { value: "videos", label: "Videos" },
  { value: "webpages", label: "Webpages" },
];

function isSearchSource(value: string | null): value is SearchSource {
  return value === "videos" || value === "webpages" || value === "both";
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
  const [players, setPlayers] = useState<Record<string, PlayerState>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchTimeMs, setSearchTimeMs] = useState<number | null>(null);
  const [webpageFound, setWebpageFound] = useState<number | null>(null);
  const [hasSearched, setHasSearched] = useState(false);
  const [panel, setPanel] = useState<TranscriptPanelTarget | null>(null);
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
      setPlayers({});
      setSearchTimeMs(null);
      setWebpageFound(null);
      setActiveQuery(q);
      setHasSearched(true);
      setPanel(null);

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
        setPlayers(nextPlayers);
        setSearchTimeMs(result.searchTimeMs);
        setWebpageFound(result.webpageFound ?? null);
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
    setPlayers({});
    setSearchTimeMs(null);
    setWebpageFound(null);
    setError(null);
    setLoading(false);
    setHasSearched(false);
    setPanel(null);
    updateLocationUrl(null, searchTypeRef.current);
  }, []);

  // Load ?q=...&type=... on first visit (shareable search URLs).
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const initialQuery = params.get("q")?.trim() ?? "";
    const rawType = params.get("type");
    const initialType: SearchSource = isSearchSource(rawType)
      ? rawType
      : "both";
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

  const totalVideoMatches = useMemo(
    () => videos.reduce((sum, result) => sum + result.matchCount, 0),
    [videos],
  );
  const webpagePageCount = useMemo(
    () => new Set(webpages.map((result) => result.pageId)).size,
    [webpages],
  );
  const totalWebpageMatches = webpageFound ?? webpages.length;
  const hasAnyResults = videos.length > 0 || webpages.length > 0;
  const activeSegmentId =
    panel !== null ? (players[panel.videoId]?.activeSegmentId ?? null) : null;

  let resultsSummary = `No matches for “${activeQuery}”`;
  if (loading) {
    resultsSummary = `Searching for “${activeQuery}”...`;
  } else if (hasAnyResults) {
    const parts: string[] = [];
    if (searchType !== "webpages" && videos.length > 0) {
      parts.push(
        `${totalVideoMatches.toLocaleString()} ${
          totalVideoMatches === 1 ? "match" : "matches"
        } across ${videos.length} ${videos.length === 1 ? "video" : "videos"}`,
      );
    }
    if (searchType !== "videos" && webpages.length > 0) {
      parts.push(
        `${totalWebpageMatches.toLocaleString()} webpage ${
          totalWebpageMatches === 1 ? "passage" : "passages"
        } across ${webpagePageCount} ${
          webpagePageCount === 1 ? "page" : "pages"
        }`,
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
            <span className="brand-tag">spoken-word search</span>
          </span>
        </a>
      </header>

      <main>
        <section
          className={`hero${hasSearched ? " hero--compact" : ""}`}
          aria-label="Search"
        >
          <div className="hero-inner">
            <p className="eyebrow">Search lectures &amp; articles</p>
            <h1>Find the exact moment it was said.</h1>
            {!hasSearched && (
              <p className="hero-subtitle">
                Search across lecture transcripts and technical articles by
                keyword, then jump straight to that timestamp or passage.
              </p>
            )}

            <form className="search-form" onSubmit={handleSubmit} role="search">
              <SearchIcon className="search-form-icon" />
              <input
                type="search"
                className="search-input"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search transcripts and articles... e.g. “peak finding”"
                aria-label="Search lecture transcripts and technical articles"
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
                {searchType !== "webpages" && videos.length > 0 && (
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

                {searchType !== "videos" && webpages.length > 0 && (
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
    </div>
  );
}
