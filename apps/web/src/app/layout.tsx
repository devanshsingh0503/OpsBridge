import type { Metadata } from "next";
import { AuthProvider } from "@/components/AuthContext";
import { Sidebar } from "@/components/Sidebar";
import "./globals.css";

export const metadata: Metadata = {
  title: "OpsBridge — Multi-Tenant AI Integration & Reliability Console",
  description:
    "Live incidents, trace waterfall, Dead-Letter Queue replay, and automated eval regression tracking.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen flex bg-[#0a0d12] text-slate-200 antialiased">
        <AuthProvider>
          <Sidebar />
          <main className="flex-1 min-w-0 p-8 overflow-y-auto">{children}</main>
        </AuthProvider>
      </body>
    </html>
  );
}
