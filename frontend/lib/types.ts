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

export interface PlayerState {
  startSecond: number;
  autoplay: boolean;
  nonce: number;
  activeSegmentId: string | null;
}
