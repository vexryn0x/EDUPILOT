import type { Metadata } from "next";
import {  JetBrains_Mono, Inter } from "next/font/google";
import "./globals.css";
import { Providers } from "./providers";
import { SessionGaurd } from "@/components/SessionGaurd";

const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-jetbrains",
  weight: ["400", "500"],
});

const inter = Inter({ 
  subsets: ['latin'],
  preload: false  // add this
})

export const metadata: Metadata = {
  title: "EduPilot — Student Success AI Copilot",
  description:
    "Scholarships, eligibility checks, document analysis, and career roadmaps powered by multi-agent AI.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body
        className={`${jetbrainsMono.variable} antialiased `}
      >
        <SessionGaurd/>
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
