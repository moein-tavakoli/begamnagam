"use client";

import { useState, type FormEvent } from 'react';
import Alert from '@mui/material/Alert';
import Stack from '@mui/material/Stack';
import Typography from '@mui/material/Typography';
import { api, errorMessage } from '@/lib/api';
import { toman } from '@/lib/format';
import { managementDate, managementDisplayValue, managementState, type ManagementAction } from '@/lib/management';
import { ManagementButton, ManagementDialog, ManagementDigitInput, ManagementInput, ManagementTextarea } from './management-ui';

type ReviewResult = { status: string; checked_at: string | null; checking: boolean; payment_reference: string | null };

export function PaymentReviewDialog({ action, onClose, onComplete, onFailure }: {
  action: ManagementAction & { paymentReview: NonNullable<ManagementAction['paymentReview']> };
  onClose: () => void;
  onComplete: () => void;
  onFailure: (failure: unknown) => void;
}) {
  const { operation, provider, amount_toman, authority } = action.paymentReview;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ReviewResult | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    try {
      setResult(await api<ReviewResult>('/manage/payments/review', {
        method: 'POST',
        body: {
          payment_id: action.object_id,
          operation,
          ...(operation !== 'recheck' && { reason: form.get('reason') }),
          ...(operation === 'approve' && { amount_toman: Number(form.get('amount_toman')), bank_reference: form.get('bank_reference') }),
        },
      }));
    } catch (failure) {
      setError(errorMessage(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  return <ManagementDialog title={action.label} busy={busy} onClose={result ? onComplete : onClose}>
    <Stack spacing={2}>
      <Typography variant="body2">{String(managementDisplayValue('provider', provider))} · {toman(amount_toman)}</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>
        شناسهٔ پرداخت <bdi>{action.object_id}</bdi>
      </Typography>
      {authority && <Typography variant="body2" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>
        شناسهٔ پیگیری درگاه <bdi>{authority}</bdi>
      </Typography>}
      {error && <Alert severity="error">{error}</Alert>}
      {result ? <>
        <Alert severity={result.status === 'verified' ? 'success' : 'info'}>
          {operation === 'review' ? 'یادداشت بررسی در سوابق مدیران ثبت شد.'
            : result.checking ? 'استعلام این پرداخت در حال اجراست. وضعیت پس از دریافت پاسخ به‌روز می‌شود.'
            : <>وضعیت فعلی پرداخت <strong>{managementState(result.status)}</strong></>}
        </Alert>
        {result.checked_at && <Typography variant="body2" color="text.secondary">آخرین استعلام {managementDate(result.checked_at)}</Typography>}
        {result.payment_reference && <Typography variant="body2">شمارهٔ مرجع بانکی <bdi>{result.payment_reference}</bdi></Typography>}
        <ManagementButton type="button" onClick={onComplete}>بازگشت به پرداخت‌ها</ManagementButton>
      </> : <Stack component="form" spacing={2} onSubmit={submit}>
        {operation === 'recheck' && <Alert severity="info">نتیجهٔ همین تراکنش از درگاه دوباره استعلام می‌شود.</Alert>}
        {operation === 'approve' && <>
          <Alert severity="info">مبلغ و شمارهٔ مرجع را از گزارش درگاه وارد کنید. پس از تطبیق با درگاه، پرداخت در دفتر مالی ثبت می‌شود.</Alert>
          <ManagementDigitInput name="amount_toman" label="مبلغ تأییدشده (تومان)" type="number" min={1} step={1} required disabled={busy}/>
          <ManagementInput name="bank_reference" label="شمارهٔ مرجع بانکی" inputMode="numeric" dir="ltr" maxLength={30} autoComplete="off" required disabled={busy}/>
        </>}
        {operation !== 'recheck' && <ManagementTextarea name="reason" label="نتیجهٔ بررسی" minLength={3} maxLength={200} required disabled={busy}/>}
        <ManagementButton disabled={busy}>{busy ? 'در حال بررسی…' : action.label}</ManagementButton>
      </Stack>}
    </Stack>
  </ManagementDialog>;
}
