import type { NextConfig } from "next";

const API = process.env.AGENTTRACE_API_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  // Proxy the backend so the browser talks to one origin (no CORS, no hard-coded ports in the UI).
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API}/api/:path*` }];
  },
};

export default nextConfig;
