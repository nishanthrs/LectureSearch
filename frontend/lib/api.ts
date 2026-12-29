import type {
  GroupedHit,
  RawHit,
  SearchResponse,
  SegmentDocument,
  VideoResult,
} from "./types";

const API_BASE = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080"
).replace(/\/$/, "");

const SEARCH_PAGE_SIZE = 100;

async function fetchSearch(
  params: Record<string, string>,
  signal?: AbortSignal,
): Promise<SearchResponse> {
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

  let payload: SearchResponse | null = null;
  try {
    payload = (await response.json()) as SearchResponse;
  } catch {
    // Non-JSON error body; handled below.
  }

  if (!response.ok) {
    const message =
      payload?.message ??
      (payload as SearchResponse & { error?: string })?.error ??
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
