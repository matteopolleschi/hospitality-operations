import type { Metadata, Viewport } from "next";
import "./globals.css";
import { RegisterServiceWorker } from "@/components/RegisterServiceWorker";

export const metadata: Metadata = {
  title: "Daphne · I miei turni",
  description: "Turni, conferme, disponibilità e segnalazioni per il personale Daphne.",
  manifest: "/app/manifest.webmanifest",
  icons: { icon: "/app/icon.svg", apple: "/app/icon.svg" },
  appleWebApp: { capable: true, title: "I miei turni", statusBarStyle: "default" },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#0f5c4d" },
    { media: "(prefers-color-scheme: dark)", color: "#0b1f1b" },
  ],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="it">
      <body>
        {children}
        <RegisterServiceWorker />
      </body>
    </html>
  );
}
