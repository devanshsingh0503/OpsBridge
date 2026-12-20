/** @type {import('next').NextConfig} */
const backendTarget = (process.env.BACKEND_INTERNAL_URL || "").replace(/\/+$/, "");

const nextConfig = {
  reactStrictMode: true,
  output: process.env.VERCEL ? undefined : "standalone",
  async rewrites() {
    if (!backendTarget) return [];
    return [
      { source: "/api/v1/:path*", destination: `${backendTarget}/api/v1/:path*` },
      { source: "/webhooks/:path*", destination: `${backendTarget}/webhooks/:path*` },
      { source: "/health", destination: `${backendTarget}/health` },
      { source: "/ready", destination: `${backendTarget}/ready` },
    ];
  },
};

module.exports = nextConfig;
