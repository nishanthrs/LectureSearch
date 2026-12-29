interface HighlightedTextProps {
  html: string;
  className?: string;
}

/**
 * Typesense returns highlighted content with <mark> tags. Escape everything
 * else so transcript text can never inject markup, then re-enable only <mark>.
 */
export function HighlightedText({ html, className }: HighlightedTextProps) {
  const escaped = html
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
  const safe = escaped
    .replace(/&lt;mark&gt;/g, "<mark>")
    .replace(/&lt;\/mark&gt;/g, "</mark>");

  return (
    <span
      className={className}
      dangerouslySetInnerHTML={{ __html: safe }}
    />
  );
}
