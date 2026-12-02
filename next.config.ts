import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  async headers() {
    return [
      {
        // Only this site may use the mic (voice input, design 17 §5.2); nothing uses camera or location.
        source: "/:path*",
        headers: [{ key: "Permissions-Policy", value: "microphone=(self), camera=(), geolocation=()" }],
      },
    ];
  },
};

export default nextConfig;
