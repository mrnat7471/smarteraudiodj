import "./globals.css";
import {Providers} from "@/components/providers";

export const metadata = {title: "SMARTERaudiodj", description: "AutoDJ for AzuraCast."};

export default function RootLayout({children}: {children: React.ReactNode}) {
  return <html lang="en"><body className="grid-bg"><Providers>{children}</Providers></body></html>;
}
