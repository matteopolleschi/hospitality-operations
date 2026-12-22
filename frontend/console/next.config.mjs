/**
 * Static export served from the API origin under /console/ (same-origin session
 * cookies + CSRF, no CORS). On Cloudflare it is published with Workers Static
 * Assets; on a server, behind the same reverse proxy as Django.
 * In development, /api is proxied to Django (see rewrites below).
 * @type {import('next').NextConfig}
 */
const isDev = process.env.NODE_ENV !== "production";

const config = {
  output: isDev ? undefined : "export",
  basePath: "/console",
  trailingSlash: true,
  images: { unoptimized: true },
  reactStrictMode: true,
  ...(isDev && {
    async rewrites() {
      const api = process.env.API_ORIGIN || "http://127.0.0.1:8000";
      return [{ source: "/api/:path*", destination: `${api}/api/:path*`, basePath: false }];
    },
  }),
};

export default config;
