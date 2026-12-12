import { isSeasonalTheme, type SeasonalTheme } from "./theme.ts";

export async function readSeasonalTheme(publicHttps: boolean): Promise<SeasonalTheme> {
  const origin = process.env.INTERNAL_API_URL || "http://localhost:8000";
  try {
    const url = new URL("/api/v1/seasonal-theme", origin);
    // The CT backend receives loopback HTTP behind an HTTPS edge and expects
    // that scheme from its trusted proxy. Use the configured public origin.
    const headers = publicHttps && url.protocol === "http:" ? { "X-Forwarded-Proto": "https" } : undefined;
    const response = await fetch(url, {
      cache: "no-store",
      headers,
      redirect: "error",
      signal: AbortSignal.timeout(4500),
    });
    if (response.ok) {
      const { theme } = await response.json();
      if (isSeasonalTheme(theme)) return theme;
    }
  } catch {
    // Keep rendering the site during a backend restart or mixed-version rollout.
  }
  return "default";
}
