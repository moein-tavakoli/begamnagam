"use client";

import { useState } from 'react';
import Alert from '@mui/material/Alert';
import Stack from '@mui/material/Stack';
import Typography from '@mui/material/Typography';
import { api, errorMessage } from '@/lib/api';
import { managementDate, managementState, type ManagementAction } from '@/lib/management';
import { ManagementButton, ManagementDialog } from './management-ui';

type DeliveryResult = {
  status: string;
  queue_state: string;
  lookup: 'checked' | 'checking' | 'recent' | 'unavailable' | 'closed';
  checked_at: string | null;
  provider_reference: string;
  local_id: string;
};

export function DeliveryRecheckDialog({ action, onClose, onComplete, onFailure }: {
  action: ManagementAction;
  onClose: () => void;
  onComplete: () => void;
  onFailure: (failure: unknown) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<DeliveryResult | null>(null);

  async function recheck() {
    setBusy(true);
    setError('');
    try {
      setResult(await api<DeliveryResult>('/manage/deliveries/recheck', {
        method: 'POST', body: { source: action.deliverySource, record_id: action.object_id },
      }));
    } catch (failure) {
      setError(errorMessage(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  return <ManagementDialog title={action.label} busy={busy} onClose={result ? onComplete : onClose}>
    {error && <Alert severity="error">{error}</Alert>}
    {result ? <Stack spacing={2}>
      <Alert severity={result.status === 'delivered' ? 'success' : result.status === 'failed' || result.status === 'unknown' ? 'warning' : 'info'}>
        وضعیت پیامک <strong>{managementState(result.status)}</strong>
        {result.lookup === 'checking' && <Typography variant="body2">استعلام دیگری برای همین پیامک در حال انجام است.</Typography>}
        {result.lookup === 'recent' && <Typography variant="body2">همین پیامک در ۳۰ ثانیهٔ گذشته استعلام شده است.</Typography>}
        {result.lookup === 'unavailable' && <Typography variant="body2">کاوه‌نگار نتیجهٔ قابل تطبیق برنگرداند. وضعیت تحویل همچنان نیاز به بررسی دارد.</Typography>}
      </Alert>
      {result.queue_state === 'archived' && <Typography variant="body2">این مورد در بایگانی صف باقی مانده است.</Typography>}
      {result.checked_at && <Typography variant="body2" color="text.secondary">آخرین استعلام {managementDate(result.checked_at)}</Typography>}
      {result.provider_reference && <Typography variant="body2">شناسهٔ پیامک کاوه‌نگار <bdi>{result.provider_reference}</bdi></Typography>}
      {result.local_id && <Typography variant="body2">شناسهٔ محلی ارسال <bdi>{result.local_id}</bdi></Typography>}
      <ManagementButton type="button" onClick={onComplete}>بازگشت به فهرست</ManagementButton>
    </Stack> : <Stack spacing={2}>
      <Typography variant="body2">وضعیت همان پیامک از کاوه‌نگار خوانده و در صورت دریافت نتیجهٔ معتبر ثبت می‌شود.</Typography>
      <ManagementButton type="button" disabled={busy} onClick={() => void recheck()}>{busy ? 'در حال استعلام…' : action.label}</ManagementButton>
    </Stack>}
  </ManagementDialog>;
}
