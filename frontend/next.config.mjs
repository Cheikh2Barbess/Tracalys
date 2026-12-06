// Le navigateur ne parle qu'a Next.js (meme domaine). Next.js relaie /api/* vers Django.
// Consequence : le cookie de session reste sur un seul domaine, sans CORS.
const API_URL = process.env.API_INTERNAL_URL || "http://localhost:8000";

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Django attend les URL avec "/" final : Next.js ne doit pas l'enlever.
  skipTrailingSlashRedirect: true,
  // Next.js 16.2 et plus bloque en mode dev les fichiers /_next/* pour toute
  // adresse autre que localhost : la page s'affiche mais ne reagit plus
  // (connexion impossible). On autorise aussi 127.0.0.1. Sans effet en production.
  allowedDevOrigins: ["127.0.0.1", "localhost"],
  async rewrites() {
    return [
      // Avec "/" final (cas normal pour Django), puis sans.
      { source: "/api/:path*/", destination: `${API_URL}/api/:path*/` },
      { source: "/api/:path*", destination: `${API_URL}/api/:path*` },
    ];
  },
};

export default nextConfig;
