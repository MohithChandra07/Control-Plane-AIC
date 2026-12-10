const local = process.env.NODE_ENV !== "production";
const consoleOrigin = process.env.CONSOLE_BACKEND_URL || (local ? "http://127.0.0.1:8002" : "");
const gatewayOrigin = process.env.CONTROLPLANE_GATEWAY_URL || (local ? "http://127.0.0.1:8001" : "");

function origin(value) {
  if (!value) return "/service-unavailable";
  const url = new URL(value);
  if (url.username || url.password || url.pathname !== "/" || url.search || url.hash ||
      !(url.protocol === "https:" || (local && url.protocol === "http:" && ["localhost", "127.0.0.1"].includes(url.hostname)))) {
    throw new Error("Backend URLs must be HTTPS origins (loopback HTTP is supported in development).");
  }
  return url.origin;
}

export default {
  reactStrictMode: true,
  transpilePackages: ["three"],
  async rewrites() {
    return { afterFiles: [
      { source: "/app/:path*", destination: process.env.CONSOLE_FRONTEND_URL
        ? origin(process.env.CONSOLE_FRONTEND_URL) + "/app/:path*" : "/console" },
      { source: "/api/:path*", destination: origin(consoleOrigin) + "/api/:path*" },
      { source: "/healthz", destination: origin(gatewayOrigin) + "/healthz" },
      { source: "/v1/:path*", destination: origin(gatewayOrigin) + "/v1/:path*" },
    ] };
  },
};
