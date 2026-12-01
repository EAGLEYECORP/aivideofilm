// STATIC_EXPORT=1 builds a fully static site (GitHub Pages). PAGES_BASE_PATH=/<repo>
// serves it under the repository sub-path, e.g. https://<owner>.github.io/<repo>/.
const staticExport = process.env.STATIC_EXPORT === "1";

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  ...(staticExport
    ? { output: "export", basePath: process.env.PAGES_BASE_PATH || "", trailingSlash: true, images: { unoptimized: true } }
    : {}),
};
export default nextConfig;
