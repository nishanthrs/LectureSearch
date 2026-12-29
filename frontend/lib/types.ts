export interface SegmentDocument {
  id: string;
  video_id: string;
  segment_index: number;
  content: string;
  start_ms: number;
  end_ms?: number;
  title?: string;
  channel: string;
  channel_id?: string;
  playlist_ids?: string[];
  playlist_titles?: string[];
  chapter_title?: string;
  upload_date_ts?: number;
  duration_seconds?: number;
  view_count?: number;
  like_count?: number;
  language?: string;
  transcript_source?: string;
  transcript_model?: string;
  thumbnail_url?: string;
  webpage_url?: string;
}

export interface HighlightInfo {
  field?: string;
  snippet?: string;
  value?: string;
  matched_tokens?: string[];
}

export interface RawHit {
  document: SegmentDocument;
  highlights?: HighlightInfo[];
  highlight?: Record<string, string>;
  text_match?: number;
}

export interface GroupedHit {
  group_key: string[] | string;
  found?: number;
  hits: RawHit[];
}

export interface SearchResponse {
  found?: number;
  found_docs?: number;
  out_of?: number;
  page?: number;
  search_time_ms?: number;
  hits?: RawHit[];
  grouped_hits?: GroupedHit[];
  message?: string;
}

export interface MatchMoment {
  id: string;
  document: SegmentDocument;
  highlight: string;
}

export interface VideoResult {
  videoId: string;
  title: string;
  channel: string;
  channelId?: string;
  uploadDateTs?: number;
  durationSeconds?: number;
  viewCount?: number;
  likeCount?: number;
  webpageUrl: string;
  thumbnailUrl?: string;
  language?: string;
  transcriptSource?: string;
  playlistTitles?: string[];
  matches: MatchMoment[];
  matchCount: number;
  firstMatchMs: number;
}

export type SearchSource = "videos" | "webpages" | "books" | "both";

export interface PlayerState {
  startSecond: number;
  autoplay: boolean;
  nonce: number;
  activeSegmentId: string | null;
}

export interface WebpagePassageDocument {
  id: string;
  page_id: string;
  passage_index: number;
  content: string;
  heading?: string;
  anchor?: string;
  text_fragment?: string;
  passage_url?: string;
  char_start?: number;
  char_end?: number;
  title?: string;
  url: string;
  canonical_url?: string;
  source_url?: string;
  domain: string;
  site_name?: string;
  author?: string;
  published_ts?: number;
  language?: string;
  extractor?: string;
  word_count: number;
}

export interface WebpageHit {
  document: WebpagePassageDocument;
  highlights?: HighlightInfo[];
  highlight?: Record<string, string>;
  text_match?: number;
}

export interface WebpageSearchResponse {
  found?: number;
  found_docs?: number;
  out_of?: number;
  page?: number;
  search_time_ms?: number;
  hits?: WebpageHit[];
  message?: string;
}

export interface BookPassageDocument {
  id: string;
  book_id: string;
  passage_index: number;
  content: string;
  heading?: string;
  location_type: "page" | "loc" | string;
  page_number?: number;
  loc?: number;
  char_start?: number;
  char_end?: number;
  title?: string;
  author?: string;
  publisher?: string;
  published_date?: string;
  published_ts?: number;
  language?: string;
  isbn?: string;
  format: string;
  extractor?: string;
  page_count?: number;
  passage_count?: number;
  word_count: number;
}

export interface BookHit {
  document: BookPassageDocument;
  highlights?: HighlightInfo[];
  highlight?: Record<string, string>;
  text_match?: number;
}

export interface BookSearchResponse {
  found?: number;
  found_docs?: number;
  out_of?: number;
  page?: number;
  search_time_ms?: number;
  hits?: BookHit[];
  message?: string;
}

export interface BothSearchResponse {
  videos?: SearchResponse;
  webpages?: WebpageSearchResponse;
  books?: BookSearchResponse;
}

export interface WebpageResult {
  id: string;
  pageId: string;
  passageIndex: number;
  content: string;
  highlight: string;
  heading?: string;
  anchor?: string;
  passageUrl: string;
  title: string;
  url: string;
  domain: string;
  siteName?: string;
  author?: string;
  publishedTs?: number;
  language?: string;
  wordCount: number;
}

export interface BookResult {
  id: string;
  bookId: string;
  passageIndex: number;
  content: string;
  highlight: string;
  heading?: string;
  locationType: string;
  pageNumber?: number;
  loc?: number;
  title: string;
  author?: string;
  publisher?: string;
  publishedDate?: string;
  publishedTs?: number;
  language?: string;
  isbn?: string;
  format: string;
  pageCount?: number;
  passageCount?: number;
  wordCount: number;
}

export interface ContentSearchResult {
  videos: VideoResult[];
  webpages: WebpageResult[];
  books: BookResult[];
  searchTimeMs: number | null;
  webpageFound?: number;
  bookFound?: number;
}
