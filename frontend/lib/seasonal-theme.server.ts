import { isSeasonalTheme, type SeasonalTheme } from "./theme.ts";

export async function readSeasonalTheme(): Promise<SeasonalTheme> {
  const origin = process.env.INTERNAL_API_URL || "http://localhost:8000";
  try {
    const response = await fetch(new URL("/api/v1/seasonal-theme", origin), {
      cache: "no-store",
      signal: AbortSignal.timeout(800),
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
