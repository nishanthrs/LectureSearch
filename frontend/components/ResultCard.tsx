import type { PlayerState, VideoResult } from "@/lib/types";
import {
  formatDuration,
  formatTimestamp,
  formatUploadDate,
  formatViews,
  youtubeEmbedUrl,
} from "@/lib/format";
import { HighlightedText } from "./HighlightedText";
import {
  ExternalIcon,
  PlayIcon,
  TranscriptIcon,
} from "./Icons";

interface ResultCardProps {
  result: VideoResult;
  player: PlayerState;
  onPlayAt: (videoId: string, startMs: number, segmentId: string) => void;
  onOpenTranscript: (result: VideoResult) => void;
}

export function ResultCard({
  result,
  player,
  onPlayAt,
  onOpenTranscript,
}: ResultCardProps) {
  const firstMatch = result.matches[0];
  const channelInitial = result.channel.trim().charAt(0).toUpperCase() || "?";
  const embedSrc = youtubeEmbedUrl(
    result.videoId,
    player.startSecond,
    player.autoplay,
  );
  const matchLabel = `${result.matchCount.toLocaleString()} ${
    result.matchCount === 1 ? "match" : "matches"
  }`;

  return (
    <article className="result-card">
      <div className="result-media">
        <div className="video-frame">
          <iframe
            key={`${result.videoId}-${player.nonce}`}
            src={embedSrc}
            title={`${result.title} — YouTube video player`}
            allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
            referrerPolicy="strict-origin-when-cross-origin"
            allowFullScreen
            loading="lazy"
          />
          <div className="video-badge" aria-hidden="true">
            <span className="video-badge-dot" />
            {player.nonce === 0
              ? `First match · ${formatTimestamp(result.firstMatchMs)}`
              : `Jumped to · ${formatTimestamp(player.startSecond * 1000)}`}
          </div>
        </div>

        <div className="result-info">
          <div className="result-header">
            <h2 className="result-title">{result.title}</h2>
            <a
              className="youtube-link"
              href={result.webpageUrl}
              target="_blank"
              rel="noreferrer"
              aria-label="Open video on YouTube"
            >
              <ExternalIcon />
            </a>
          </div>

          <div className="channel-row">
            <span className="channel-avatar" aria-hidden="true">
              {channelInitial}
            </span>
            <div className="channel-details">
              <span className="channel-name">{result.channel}</span>
              <span className="meta-list">
                <span>{formatUploadDate(result.uploadDateTs)}</span>
                <span className="meta-dot">·</span>
                <span>{formatDuration(result.durationSeconds)}</span>
                <span className="meta-dot">·</span>
                <span>{formatViews(result.viewCount)}</span>
              </span>
            </div>
          </div>

          <div className="result-actions">
            {firstMatch && (
              <button
                type="button"
                className="btn btn-primary"
                onClick={() =>
                  onPlayAt(
                    result.videoId,
                    firstMatch.document.start_ms,
                    firstMatch.document.id,
                  )
                }
              >
                <PlayIcon className="btn-icon" />
                Play first match · {formatTimestamp(firstMatch.document.start_ms)}
              </button>
            )}
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => onOpenTranscript(result)}
            >
              <TranscriptIcon className="btn-icon" />
              Transcript
            </button>
          </div>
        </div>
      </div>

      <div className="matches-panel">
        <div className="matches-header">
          <span className="eyebrow">Matching moments</span>
          <span className="count-pill">{matchLabel}</span>
        </div>

        <ol className="matches-list">
          {result.matches.map((match) => {
            const isActive = player.activeSegmentId === match.document.id;
            return (
              <li key={match.id}>
                <button
                  type="button"
                  className={`match-row${isActive ? " is-active" : ""}`}
                  onClick={() =>
                    onPlayAt(
                      result.videoId,
                      match.document.start_ms,
                      match.document.id,
                    )
                  }
                  aria-label={`Play from ${formatTimestamp(match.document.start_ms)}`}
                >
                  <span className="match-time">
                    {formatTimestamp(match.document.start_ms)}
                  </span>
                  <span className="match-content">
                    {match.document.chapter_title && (
                      <span className="chapter-chip">
                        {match.document.chapter_title}
                      </span>
                    )}
                    <span className="match-text">
                      <HighlightedText html={match.highlight} />
                    </span>
                  </span>
                  <PlayIcon className="match-play" />
                </button>
              </li>
            );
          })}
        </ol>

        {result.matchCount > result.matches.length && (
          <p className="matches-note">
            Showing top {result.matches.length} of{" "}
            {result.matchCount.toLocaleString()} matching moments.
          </p>
        )}
        <p className="matches-hint">
          Click a moment to jump to that timestamp in the video.
        </p>
      </div>
    </article>
  );
}
