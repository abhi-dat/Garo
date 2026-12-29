import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Decision Review",
  description: "Post-match tactical review for VALORANT",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
