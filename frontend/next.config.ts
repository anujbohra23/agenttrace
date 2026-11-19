import type { NextConfig } from "next";

// The browser talks to one origin: /api/* is served by the server-side proxy in app/api/[...path]/route.ts
// (it reads AGENTTRACE_API_URL at request time and, in Docker Compose, adds the web container's API key).
//
// The Docker image builds with NEXT_OUTPUT=standalone for a small runtime image (node .next/standalone/server.js).
// Source mode keeps the default output so `npm run start` (next start) works as before.
const nextConfig: NextConfig = {
  ...(process.env.NEXT_OUTPUT === "standalone" ? { output: "standalone" as const } : {}),
};

export default nextConfig;
