"use client";

import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import Alert from "@mui/material/Alert";
import Card from "@mui/material/Card";
import Stack from "@mui/material/Stack";
import Typography from "@mui/material/Typography";
import { api, ApiError, errorMessage } from "@/lib/api";
import { isSeasonalTheme, seasonalThemes, type SeasonalTheme } from "@/lib/theme";
import { ManagementButton, ManagementSelect } from "./management-ui";

type Settings = { theme: SeasonalTheme; revision: number };
const settingsPath = "/manage/seasonal-theme";

export function SeasonalThemeSettings({ onFailure }: { onFailure: (error: unknown) => void }) {
  const titleId = useId();
  const fieldId = useId();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [selected, setSelected] = useState<SeasonalTheme>("default");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError("");
    try {
      const current = await api<Settings>(settingsPath, { signal });
      if (signal?.aborted) return;
      setSettings(current);
      setSelected(current.theme);
    } catch (error) {
      if (signal?.aborted) return;
      setError(errorMessage(error));
      onFailure(error);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [onFailure]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!settings || saving || selected === settings.theme) return;
    setSaving(true);
    setError("");
    setSaved(false);
    try {
      const current = await api<Settings>(settingsPath, {
        method: "PUT", body: { theme: selected, revision: settings.revision },
      });
      setSettings(current);
      setSelected(current.theme);
      setSaved(true);
    } catch (error) {
      if (error instanceof ApiError && error.code === "settings_changed") setSettings(null);
      setError(errorMessage(error));
      onFailure(error);
    } finally {
      setSaving(false);
    }
  }

  return <Card component="form" aria-labelledby={titleId} onSubmit={save} sx={{ p: { xs: 2, sm: 3 } }}>
    <Stack spacing={2} sx={{ alignItems: "start" }}>
      <Typography id={titleId} component="h2" variant="h6">تم‌های مناسبتی</Typography>
      {error && <Alert severity="error">{error}</Alert>}
      {saved && <Alert severity="success" role="status">تم ذخیره شد. بازدیدکنندگان با بارگذاری دوبارهٔ سایت آن را می‌بینند.</Alert>}
      {loading && <Typography role="status">در حال دریافت تم فعال…</Typography>}
      {!loading && !settings && <ManagementButton type="button" variant="outlined" onClick={() => void load()}>
        دریافت آخرین وضعیت
      </ManagementButton>}
      {settings && <>
        <ManagementSelect id={fieldId} label="تم سایت" value={selected} disabled={loading || saving}
          helperText="تم یلدا اناری است و تم عزاداری ظاهر سیاه و خاکستری دارد."
          onChange={event => {
            const theme = event.target.value;
            if (isSeasonalTheme(theme)) setSelected(theme);
            setSaved(false);
          }}>
          {seasonalThemes.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
        </ManagementSelect>
        <ManagementButton disabled={loading || saving || selected === settings.theme}>
          {saving ? "در حال ذخیره…" : "ذخیرهٔ تم"}
        </ManagementButton>
      </>}
    </Stack>
  </Card>;
}
