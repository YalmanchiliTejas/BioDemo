/** Build a static frontend that connects to the diagnostic API. */
const nextConfig = {
  output: 'export',
  distDir: process.env.NEXT_DIST_DIR ?? 'dist',
  trailingSlash: true,
  images: { unoptimized: true },
  reactStrictMode: true,
};

export default nextConfig;
