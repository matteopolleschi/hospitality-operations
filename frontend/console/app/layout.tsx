import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Daphne · Console",
  description: "Operatività, qualità e amministrazione dei servizi alberghieri.",
  icons: { icon: "/console/icon.svg" },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return <html lang="it"><body>{children}</body></html>;
}
