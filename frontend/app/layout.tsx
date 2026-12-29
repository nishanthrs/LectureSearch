import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "LectureSearch — Find the exact moment it was said",
  description:
    "Search across lecture video transcripts by keyword and jump straight to the timestamp in the video.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
