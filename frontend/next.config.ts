import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactCompiler: true,
  output: "standalone",  // required for Docker multi-stage build
  allowedDevOrigins: ["localhost", "127.0.0.1"],
};

export default nextConfig;
