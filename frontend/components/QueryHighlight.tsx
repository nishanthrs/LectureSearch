import { Fragment } from "react";
import { escapeRegExp } from "@/lib/format";

interface QueryHighlightProps {
  text: string;
  query: string;
}

export function QueryHighlight({ text, query }: QueryHighlightProps) {
  const tokens = query
    .trim()
    .split(/\s+/)
    .map((token) => token.trim())
    .filter(Boolean)
    .map(escapeRegExp);

  if (tokens.length === 0) {
    return <>{text}</>;
  }

  const splitter = new RegExp(`(${tokens.join("|")})`, "gi");
  const parts = text.split(splitter);
  return (
    <>
      {parts.map((part, index) =>
        index % 2 === 1 ? (
          <mark key={index} className="query-mark">
            {part}
          </mark>
        ) : (
          <Fragment key={index}>{part}</Fragment>
        ),
      )}
    </>
  );
}
