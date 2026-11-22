/** @type {import('next').NextConfig} */

// When the UI is shared through a single public tunnel, the browser must reach the API on the
// same origin. Set API_PROXY_TARGET (e.g. http://127.0.0.1:8000) to forward /api/v1/* to the
// backend, and build with an empty NEXT_PUBLIC_API_URL so the client uses relative URLs.
const apiTarget = process.env.API_PROXY_TARGET;

const nextConfig = {
  // Lets a shared build live next to the dev server (which owns .next).
  distDir: process.env.NEXT_DIST_DIR || '.next',
  ...(apiTarget
    ? {
        experimental: { proxyClientMaxBodySize: '60mb' },
        async rewrites() {
          return [{ source: '/api/v1/:path*', destination: `${apiTarget}/api/v1/:path*` }];
        },
      }
    : {}),
};

export default nextConfig;
