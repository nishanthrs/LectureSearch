export function formatTimestamp(ms: number | undefined): string {
  if (ms === undefined || Number.isNaN(ms)) {
    return "0:00";
  }
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

export function formatDuration(seconds: number | undefined): string {
  if (seconds === undefined || Number.isNaN(seconds)) {
    return "—";
  }
  return formatTimestamp(Math.max(0, seconds) * 1000);
}

export function formatUploadDate(timestampSeconds: number | undefined): string {
  if (!timestampSeconds) {
    return "Unknown date";
  }
  try {
    return new Intl.DateTimeFormat("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
      timeZone: "UTC",
    }).format(new Date(timestampSeconds * 1000));
  } catch {
    return "Unknown date";
  }
}

export function formatBookLocation(location: {
  locationType?: string;
  location_type?: string;
  pageNumber?: number;
  page_number?: number;
  loc?: number;
  passageIndex?: number;
  passage_index?: number;
}): string {
  const pageNumber = location.pageNumber ?? location.page_number;
  const passageIndex = location.passageIndex ?? location.passage_index;
  const locationType = location.locationType ?? location.location_type;
  if (typeof pageNumber === "number") {
    return `Page ${pageNumber}`;
  }
  if (typeof location.loc === "number") {
    return `Loc ${location.loc.toLocaleString()}`;
  }
  if (typeof passageIndex === "number") {
    return `Passage ${passageIndex + 1}`;
  }
  return locationType === "page" ? "Page —" : "Loc —";
}

export function formatViews(views: number | undefined): string {
  if (views === undefined || views === null || Number.isNaN(views)) {
    return "—";
  }
  if (views < 1000) {
    return `${views} view${views === 1 ? "" : "s"}`;
  }
  const compact = new Intl.NumberFormat("en-US", {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(views);
  return `${compact} views`;
}

export function youtubeEmbedUrl(
  videoId: string,
  startSecond: number,
  autoplay: boolean,
): string {
  const params = new URLSearchParams({
    start: String(Math.max(0, Math.floor(startSecond))),
    autoplay: autoplay ? "1" : "0",
    rel: "0",
    playsinline: "1",
  });
  return `https://www.youtube.com/embed/${encodeURIComponent(videoId)}?${params.toString()}`;
}

export function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
