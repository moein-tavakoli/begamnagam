'use client';

import { useCallback, useEffect, useState, type FormEvent } from 'react';
import Alert from '@mui/material/Alert';
import Card from '@mui/material/Card';
import Chip from '@mui/material/Chip';
import Stack from '@mui/material/Stack';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';
import { api, errorMessage } from '@/lib/api';
import { ManagementButton } from './management-ui';

const path = '/manage/zibal-settings';
type Configuration = { configured: boolean; description: string; revision: number };

export function ZibalSettings({ onFailure, onSaved }: { onFailure: (error: unknown) => void; onSaved: () => void }) {
  const [config, setConfig] = useState<Configuration | null>(null);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(true);

  const load = useCallback(async () => {
    setBusy(true);
    setError('');
    setSaved(false);
    try {
      setConfig(await api<Configuration>(path));
    } catch (failure) {
      setError(errorMessage(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
    }
  }, [onFailure]);

  useEffect(() => { void load(); }, [load]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!config || busy) return;
    const form = event.currentTarget;
    const values = new FormData(form, (event.nativeEvent as SubmitEvent).submitter);
    const merchant = String(values.get('merchant') ?? '');
    const clear = values.get('operation') === 'remove';
    setBusy(true);
    setError('');
    setSaved(false);
    try {
      setConfig(await api<Configuration>(path, { method: 'PUT', body: {
        revision: config.revision, description: String(values.get('description')),
        ...(clear ? { merchant: '' } : merchant ? { merchant } : {}),
      } }));
      form.reset();
      setSaved(true);
      onSaved();
    } catch (failure) {
      setError(errorMessage(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  return <Card component="section" aria-labelledby="zibal-settings-title" sx={{ p: { xs: 2, sm: 3 } }}>
    <Stack spacing={2}>
      <Stack direction="row" useFlexGap sx={{ gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
        <Typography id="zibal-settings-title" component="h2" variant="h6">درگاه پرداخت زیبال</Typography>
        {config && <Chip size="small" variant="outlined" label={config.configured ? 'توکن ثبت شده' : 'توکن تنظیم نشده'}/>}
      </Stack>
      {error && <Alert severity="error">{error}</Alert>}
      {saved && <Alert severity="success" role="status">تنظیمات زیبال ذخیره شد.</Alert>}
      {config ? <Stack component="form" method="post" key={config.revision} onSubmit={save} spacing={2}>
        <TextField name="merchant" label="توکن پذیرندهٔ زیبال" type="password" autoComplete="new-password"
          disabled={busy} helperText="برای نگه داشتن توکن فعلی، این فیلد را خالی بگذارید."
          slotProps={{ htmlInput: { dir: 'ltr', maxLength: 256, spellCheck: false } }}/>
        <TextField name="description" label="شرح تراکنش در زیبال" defaultValue={config.description} required disabled={busy}
          slotProps={{ htmlInput: { maxLength: 120 } }}/>
        <Stack direction={{ xs: 'column', sm: 'row' }} useFlexGap sx={{ gap: 1, flexWrap: 'wrap' }}>
          <ManagementButton disabled={busy}>{busy ? 'در حال ذخیره…' : 'ذخیرهٔ تنظیمات'}</ManagementButton>
          {config.configured && <ManagementButton name="operation" value="remove" variant="outlined" disabled={busy}>
            حذف توکن
          </ManagementButton>}
          {error && <ManagementButton type="button" variant="outlined" disabled={busy} onClick={() => void load()}>تازه‌سازی</ManagementButton>}
        </Stack>
      </Stack> : busy ? <Typography role="status">در حال دریافت تنظیمات…</Typography>
        : <ManagementButton type="button" variant="outlined" onClick={() => void load()}>دریافت تنظیمات</ManagementButton>}
    </Stack>
  </Card>;
}
