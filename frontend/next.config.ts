import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // The app is opened from its LAN hostname during local development.
  allowedDevOrigins: ["192.168.1.13"],
};

export default nextConfig;
