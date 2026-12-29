import type {
  BookHit,
  BookPassageDocument,
  BookResult,
  BookSearchResponse,
  BothSearchResponse,
  ContentSearchResult,
  GroupedHit,
  RawHit,
  SearchResponse,
  SearchSource,
  SegmentDocument,
  VideoResult,
  WebpageHit,
  WebpageResult,
  WebpageSearchResponse,
} from "./types";

const API_BASE = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080"
).replace(/\/$/, "");

const SEARCH_PAGE_SIZE = 100;

async function fetchSearch<T = SearchResponse>(
  params: Record<string, string>,
  signal?: AbortSignal,
): Promise<T> {
  const qs = new URLSearchParams(params);
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/search?${qs.toString()}`, {
      signal,
      headers: { Accept: "application/json" },
    });
  } catch (error) {
    if ((error as Error).name === "AbortError") {
      throw error;
    }
    throw new Error(
      "Could not reach the search backend. Is the Drogon server running on " +
        API_BASE +
        "?",
    );
  }

  type ErrorableResponse = T & { message?: string; error?: string };
  let payload: ErrorableResponse | null = null;
  try {
    payload = (await response.json()) as ErrorableResponse;
  } catch {
    // Non-JSON error body; handled below.
  }

  if (!response.ok) {
    const message =
      payload?.message ??
      payload?.error ??
      `Search backend returned HTTP ${response.status}`;
    throw new Error(message);
  }
  if (!payload) {
    throw new Error("Search backend returned an invalid JSON response.");
  }
  return payload;
}

function getHighlight(hit: RawHit): string {
  const fromHighlights = hit.highlights?.find((item) => item.field === "content");
  return (
    fromHighlights?.value ??
    fromHighlights?.snippet ??
    hit.highlights?.[0]?.value ??
    hit.highlights?.[0]?.snippet ??
    hit.highlight?.content ??
    hit.document.content
  );
}

function groupVideoId(group: GroupedHit, firstHit: RawHit): string {
  if (Array.isArray(group.group_key) && group.group_key.length > 0) {
    return String(group.group_key[0]);
  }
  if (typeof group.group_key === "string" && group.group_key) {
    return group.group_key;
  }
  return firstHit.document.video_id;
}

function mapGroupToResult(group: GroupedHit): VideoResult | null {
  const hits = group.hits ?? [];
  if (hits.length === 0) {
    return null;
  }
  const first = hits[0].document;
  const videoId = groupVideoId(group, hits[0]);
  const matches = hits.map((hit) => ({
    id: hit.document.id,
    document: hit.document,
    highlight: getHighlight(hit),
  }));
  matches.sort((a, b) => a.document.start_ms - b.document.start_ms);

  return {
    videoId,
    title: first.title || "Untitled lecture",
    channel: first.channel || "Unknown channel",
    channelId: first.channel_id,
    uploadDateTs: first.upload_date_ts,
    durationSeconds: first.duration_seconds,
    viewCount: first.view_count,
    likeCount: first.like_count,
    webpageUrl:
      first.webpage_url ?? `https://www.youtube.com/watch?v=${videoId}`,
    thumbnailUrl: first.thumbnail_url,
    language: first.language,
    transcriptSource: first.transcript_source,
    playlistTitles: first.playlist_titles,
    matches,
    matchCount: Math.max(group.found ?? matches.length, matches.length),
    firstMatchMs: matches[0].document.start_ms,
  };
}

export async function searchVideos(
  query: string,
  signal?: AbortSignal,
): Promise<{ results: VideoResult[]; searchTimeMs: number | null }> {
  const data = await fetchSearch(
    {
      q: query,
      type: "videos",
      group_by_video: "true",
      group_limit: "5",
      per_page: "12",
      page: "1",
      sort_by: "relevance",
    },
    signal,
  );

  const groups = data.grouped_hits ?? [];
  const results = groups
    .map(mapGroupToResult)
    .filter((item): item is VideoResult => item !== null);
  return { results, searchTimeMs: data.search_time_ms ?? null };
}

function buildPassageUrl(doc: {
  passage_url?: string;
  url?: string;
  canonical_url?: string;
  text_fragment?: string;
  anchor?: string;
}): string {
  if (doc.passage_url) {
    return doc.passage_url;
  }
  const base = doc.url ?? doc.canonical_url ?? "";
  if (doc.text_fragment) {
    return `${base}#${doc.text_fragment}`;
  }
  if (doc.anchor) {
    return `${base}#${encodeURIComponent(doc.anchor)}`;
  }
  return base;
}

function mapWebpageHit(hit: WebpageHit): WebpageResult {
  const doc = hit.document;
  const fromHighlights = hit.highlights?.find((item) => item.field === "content");
  const highlight =
    fromHighlights?.value ??
    fromHighlights?.snippet ??
    hit.highlights?.[0]?.value ??
    hit.highlights?.[0]?.snippet ??
    hit.highlight?.content ??
    doc.content;
  return {
    id: doc.id,
    pageId: doc.page_id,
    passageIndex: doc.passage_index,
    content: doc.content,
    highlight,
    heading: doc.heading,
    anchor: doc.anchor,
    passageUrl: buildPassageUrl(doc),
    title: doc.title || "Untitled page",
    url: doc.url || doc.canonical_url || "",
    domain: doc.domain || "unknown",
    siteName: doc.site_name,
    author: doc.author,
    publishedTs: doc.published_ts,
    language: doc.language,
    wordCount: doc.word_count,
  };
}

export async function searchWebpages(
  query: string,
  signal?: AbortSignal,
): Promise<{
  results: WebpageResult[];
  searchTimeMs: number | null;
  found: number;
}> {
  const data = await fetchSearch<WebpageSearchResponse>(
    {
      q: query,
      type: "webpages",
      per_page: "12",
      page: "1",
    },
    signal,
  );
  const results = (data.hits ?? [])
    .map(mapWebpageHit)
    .filter((item) => Boolean(item.id));
  return {
    results,
    searchTimeMs: data.search_time_ms ?? null,
    found: data.found ?? results.length,
  };
}

function mapBookHit(hit: BookHit): BookResult {
  const doc = hit.document;
  const fromHighlights = hit.highlights?.find((item) => item.field === "content");
  const highlight =
    fromHighlights?.value ??
    fromHighlights?.snippet ??
    hit.highlights?.[0]?.value ??
    hit.highlights?.[0]?.snippet ??
    hit.highlight?.content ??
    doc.content;
  return {
    id: doc.id,
    bookId: doc.book_id,
    passageIndex: doc.passage_index,
    content: doc.content,
    highlight,
    heading: doc.heading,
    locationType: doc.location_type,
    pageNumber: doc.page_number,
    loc: doc.loc,
    title: doc.title || "Untitled book",
    author: doc.author,
    publisher: doc.publisher,
    publishedDate: doc.published_date,
    publishedTs: doc.published_ts,
    language: doc.language,
    isbn: doc.isbn,
    format: doc.format || "book",
    pageCount: doc.page_count,
    passageCount: doc.passage_count,
    wordCount: doc.word_count,
  };
}

export async function searchBooks(
  query: string,
  signal?: AbortSignal,
): Promise<{
  results: BookResult[];
  searchTimeMs: number | null;
  found: number;
}> {
  const data = await fetchSearch<BookSearchResponse>(
    {
      q: query,
      type: "books",
      per_page: "12",
      page: "1",
    },
    signal,
  );
  const results = (data.hits ?? [])
    .map(mapBookHit)
    .filter((item) => Boolean(item.id));
  return {
    results,
    searchTimeMs: data.search_time_ms ?? null,
    found: data.found ?? results.length,
  };
}

export async function searchContent(
  query: string,
  source: SearchSource,
  signal?: AbortSignal,
): Promise<ContentSearchResult> {
  if (source === "videos") {
    const { results, searchTimeMs } = await searchVideos(query, signal);
    return { videos: results, webpages: [], books: [], searchTimeMs };
  }
  if (source === "webpages") {
    const { results, searchTimeMs, found } = await searchWebpages(query, signal);
    return {
      videos: [],
      webpages: results,
      books: [],
      searchTimeMs,
      webpageFound: found,
    };
  }
  if (source === "books") {
    const { results, searchTimeMs, found } = await searchBooks(query, signal);
    return {
      videos: [],
      webpages: [],
      books: results,
      searchTimeMs,
      bookFound: found,
    };
  }

  const data = await fetchSearch<BothSearchResponse>(
    {
      q: query,
      type: "both",
      group_by_video: "true",
      group_limit: "5",
      per_page: "12",
      page: "1",
      sort_by: "relevance",
    },
    signal,
  );

  const videoResponse = data.videos;
  const webpageResponse = data.webpages;
  const bookResponse = data.books;
  const videos = (videoResponse?.grouped_hits ?? [])
    .map(mapGroupToResult)
    .filter((item): item is VideoResult => item !== null);
  const webpages = (webpageResponse?.hits ?? [])
    .map(mapWebpageHit)
    .filter((item) => Boolean(item.id));
  const books = (bookResponse?.hits ?? [])
    .map(mapBookHit)
    .filter((item) => Boolean(item.id));
  const times = [
    videoResponse?.search_time_ms,
    webpageResponse?.search_time_ms,
    bookResponse?.search_time_ms,
  ].filter((value): value is number => typeof value === "number");

  return {
    videos,
    webpages,
    books,
    searchTimeMs: times.length ? Math.max(...times) : null,
    webpageFound: webpageResponse?.found ?? webpages.length,
    bookFound: bookResponse?.found ?? books.length,
  };
}

const bookPassagesCache = new Map<string, BookPassageDocument[]>();

export async function fetchBookPassages(
  bookId: string,
  signal?: AbortSignal,
): Promise<BookPassageDocument[]> {
  const cached = bookPassagesCache.get(bookId);
  if (cached) {
    return cached;
  }

  const baseParams = {
    q: "*",
    type: "books",
    book_id: bookId,
    sort_by: "passage_index",
    per_page: String(SEARCH_PAGE_SIZE),
  };
  const first = await fetchSearch<BookSearchResponse>(
    { ...baseParams, page: "1" },
    signal,
  );
  const total = first.found ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / SEARCH_PAGE_SIZE));

  const restPages =
    pageCount > 1
      ? await Promise.all(
          Array.from({ length: pageCount - 1 }, (_, index) =>
            fetchSearch<BookSearchResponse>(
              { ...baseParams, page: String(index + 2) },
              signal,
            ),
          ),
        )
      : [];

  const docs = [first, ...restPages]
    .flatMap((page) => (page.hits ?? []).map((hit) => hit.document))
    .sort((a, b) => a.passage_index - b.passage_index);

  bookPassagesCache.set(bookId, docs);
  return docs;
}

const transcriptCache = new Map<string, SegmentDocument[]>();

export async function fetchTranscript(
  videoId: string,
  signal?: AbortSignal,
): Promise<SegmentDocument[]> {
  const cached = transcriptCache.get(videoId);
  if (cached) {
    return cached;
  }

  const baseParams = {
    q: "*",
    video_id: videoId,
    sort_by: "segment_index",
    per_page: String(SEARCH_PAGE_SIZE),
  };
  const first = await fetchSearch({ ...baseParams, page: "1" }, signal);
  const total = first.found ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / SEARCH_PAGE_SIZE));

  const restPages =
    pageCount > 1
      ? await Promise.all(
          Array.from({ length: pageCount - 1 }, (_, index) =>
            fetchSearch({ ...baseParams, page: String(index + 2) }, signal),
          ),
        )
      : [];

  const docs = [first, ...restPages]
    .flatMap((page) => (page.hits ?? []).map((hit) => hit.document))
    .sort((a, b) => a.segment_index - b.segment_index);

  transcriptCache.set(videoId, docs);
  return docs;
}
