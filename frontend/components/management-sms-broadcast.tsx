"use client";

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react';
import Alert from '@mui/material/Alert';
import Box from '@mui/material/Box';
import Card from '@mui/material/Card';
import CircularProgress from '@mui/material/CircularProgress';
import Stack from '@mui/material/Stack';
import Typography from '@mui/material/Typography';
import PreviewOutlined from '@mui/icons-material/PreviewOutlined';
import RefreshRounded from '@mui/icons-material/RefreshRounded';
import { api, ApiError, errorMessage } from '@/lib/api';
import { managementDate, managementNumber, managementState } from '@/lib/management';
import { ManagementButton, ManagementDialog, ManagementSelect, ManagementTextarea } from './management-ui';

type GroupKey = 'all' | 'no_successful_send' | 'no_send_request';
type SendMode = 'demo' | 'live';
type Audience = {
  key: GroupKey;
  label: string;
  description: string;
  default_message: string;
  recipient_count: number;
};
type Broadcast = {
  id: string;
  group: GroupKey;
  mode: SendMode;
  created_at: string;
  recipient_count: number;
  counts: Record<string, number>;
};
type BroadcastPage = {
  mode: SendMode | 'disabled';
  groups: Audience[];
  recent: Broadcast[];
};
type Preview = {
  group: GroupKey;
  token: string | null;
  message: string;
  recipient_count: number;
  segments: number;
  mode: BroadcastPage['mode'];
};
type RequestKind = 'load' | 'preview' | 'send';

const endpoint = '/manage/sms-broadcasts';
const deliveryStates = ['pending', 'submitting', 'accepted', 'delivered', 'delivered_demo', 'failed', 'unknown', 'suppressed'];
const invalidReviewCodes = ['admin_sms_preview_expired', 'admin_sms_audience_changed', 'admin_sms_disabled', 'admin_sms_no_recipients', 'admin_sms_text_invalid'];

export function ManagementSmsBroadcast({ onFailure }: { onFailure: (error: unknown) => void }) {
  const [data, setData] = useState<BroadcastPage | null>(null);
  const [selected, setSelected] = useState<GroupKey>('all');
  const [drafts, setDrafts] = useState<Partial<Record<GroupKey, string>>>({});
  const [preview, setPreview] = useState<(Preview & { draft: string }) | null>(null);
  const [reviewOpen, setReviewOpen] = useState(false);
  const [pending, setPending] = useState<RequestKind | null>('load');
  const [failure, setFailure] = useState<{ kind: RequestKind; error: unknown } | null>(null);
  const [confirmation, setConfirmation] = useState<SendMode | null>(null);
  const currentRequest = useRef<AbortController | null>(null);
  const groupId = useId();
  const messageId = useId();

  const run = useCallback(async <T,>(
    kind: RequestKind,
    path: string,
    accept: (result: T) => void,
    body?: Record<string, string>,
  ) => {
    if (currentRequest.current) return;
    const request = new AbortController();
    currentRequest.current = request;
    setPending(kind);
    setFailure(null);
    try {
      const options = body ? { method: 'POST', body, signal: request.signal } : { signal: request.signal };
      const result = await api<T>(path, options);
      if (!request.signal.aborted) accept(result);
    } catch (error) {
      if (!request.signal.aborted) {
        setFailure({ kind, error });
        onFailure(error);
      }
    } finally {
      if (currentRequest.current === request) {
        currentRequest.current = null;
        setPending(null);
      }
    }
  }, [onFailure]);

  const load = useCallback(() => run<BroadcastPage>('load', endpoint, setData), [run]);
  useEffect(() => {
    void load();
    return () => {
      currentRequest.current?.abort();
      currentRequest.current = null;
    };
  }, [load]);

  const audience = data?.groups.find(group => group.key === selected) ?? data?.groups[0];
  const message = audience ? drafts[audience.key] ?? audience.default_message : '';
  const unavailable = data?.mode === 'disabled';
  const canPreview = audience && !pending && !!message.trim();
  const sendFailure = failure?.kind === 'send' ? failure : null;
  const requiresNewReview = sendFailure?.error instanceof ApiError && invalidReviewCodes.includes(sendFailure.error.code);
  const currentPreview = preview && preview.group === audience?.key && preview.mode === data?.mode ? preview : null;

  function resetReview() {
    setPreview(null);
    setReviewOpen(false);
    setConfirmation(null);
    setFailure(current => current?.kind === 'load' ? current : null);
  }

  function requestPreview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canPreview) return;
    if (currentPreview && sendFailure) {
      setReviewOpen(true);
      return;
    }
    setConfirmation(null);
    void run<Preview>('preview', `${endpoint}/preview`, result => {
      setData(current => current && { ...current, mode: result.mode });
      setPreview({ ...result, draft: message });
      setReviewOpen(true);
    }, { group: audience.key, message });
  }

  function closeReview() {
    setReviewOpen(false);
    if (!sendFailure || requiresNewReview) {
      setPreview(null);
      setFailure(null);
    }
    if (requiresNewReview) void load();
  }

  function confirm() {
    if (!reviewOpen || !currentPreview?.token || currentPreview.mode === 'disabled'
        || requiresNewReview || currentPreview.recipient_count < 1) return;
    void run<{ broadcast: Broadcast }>('send', endpoint, ({ broadcast }) => {
      setData(current => current && {
        ...current,
        recent: [broadcast, ...current.recent.filter(row => row.id !== broadcast.id)],
      });
      setPreview(null);
      setReviewOpen(false);
      setConfirmation(broadcast.mode);
    }, { group: currentPreview.group, message: currentPreview.draft, token: currentPreview.token });
  }

  const refresh = <ManagementButton type="button" variant="outlined" size="small" startIcon={<RefreshRounded />}
    sx={{ minHeight: 44 }} disabled={!!pending} onClick={() => void load()}>به‌روزرسانی</ManagementButton>;

  return <>
    {data?.mode === 'demo' && <Alert severity="info">ارسال در حالت آزمایشی شبیه‌سازی می‌شود.</Alert>}
    {unavailable && <Alert severity="info">ویرایش و پیش‌نمایش در دسترس است. ثبت ارسال فعلاً غیرفعال است.</Alert>}
    {failure?.kind === 'load' && <Alert severity="error" action={refresh}>{errorMessage(failure.error)}</Alert>}
    {confirmation && <Alert severity="success">{confirmation === 'demo'
      ? 'درخواست ارسال آزمایشی ثبت شد.' : 'درخواست ارسال پیامک ثبت شد.'}</Alert>}
    {pending === 'load' && !data && <Stack direction="row" spacing={1.5} role="status" sx={{ alignItems: 'center', p: 2 }}>
      <CircularProgress size={20} aria-hidden="true" />
      <Typography color="text.secondary">در حال دریافت اطلاعات…</Typography>
    </Stack>}

    {audience && <Card sx={{ p: { xs: 2, sm: 3 } }}>
      <Stack component="form" spacing={2.5} onSubmit={requestPreview}>
        <ManagementSelect id={groupId} label="گروه گیرندگان" helperText={audience.description}
          value={audience.key} disabled={!!pending} onChange={event => {
            setSelected(event.target.value as GroupKey);
            resetReview();
          }}>
          {data?.groups.map(group => <option key={group.key} value={group.key}>{group.label}</option>)}
        </ManagementSelect>
        <ManagementTextarea id={messageId} label="متن پیامک" value={message} rows={5}
          required disabled={!!pending} onChange={event => {
            const draft = event.target.value;
            setDrafts(current => ({ ...current, [audience.key]: draft }));
            resetReview();
          }} />
        {failure?.kind === 'preview' && <Alert severity="error">{errorMessage(failure.error)}</Alert>}
        <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5}
          sx={{ alignItems: { sm: 'center' }, justifyContent: 'space-between' }}>
          <Typography role="status" color="text.secondary">
            {managementNumber(audience.recipient_count)} گیرندهٔ واجد شرایط
          </Typography>
          <ManagementButton type="submit" disabled={!canPreview} startIcon={<PreviewOutlined />} sx={{ minHeight: 44 }}>
            {pending === 'preview' ? 'در حال آماده‌سازی…' : 'پیش‌نمایش پیامک'}
          </ManagementButton>
        </Stack>
      </Stack>
    </Card>}

    {data && <Card component="section" sx={{ p: { xs: 2, sm: 3 } }}>
      <Stack spacing={2}>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <Typography component="h2" variant="h6">ارسال‌های اخیر</Typography>
          {refresh}
        </Stack>
        {data.recent.length === 0 && <Typography color="text.secondary">ارسالی ثبت نشده است.</Typography>}
        {data.recent.length > 0 && <Stack component="ul" spacing={1.5} sx={{ listStyle: 'none', p: 0, m: 0 }}>
          {data.recent.map(row => <Stack component="li" key={row.id} spacing={.75}
            sx={{ borderTop: 1, borderColor: 'divider', pt: 1.5 }}>
            <Stack direction="row" sx={{ alignItems: 'baseline', justifyContent: 'space-between', gap: 1, flexWrap: 'wrap' }}>
              <Typography component="h3" variant="subtitle2">
                {data.groups.find(group => group.key === row.group)?.label ?? 'گیرندگان پیامک'}
              </Typography>
              <Typography variant="caption" color="text.secondary">{managementDate(row.created_at)}</Typography>
            </Stack>
            <Typography variant="body2" color="text.secondary">
              {row.mode === 'demo' ? 'ارسال آزمایشی' : 'ارسال واقعی'} · {managementNumber(row.recipient_count)} گیرنده
            </Typography>
            <Box component="ul" sx={{ display: 'flex', flexWrap: 'wrap', columnGap: 2, rowGap: .25, listStyle: 'none', m: 0, p: 0 }}>
              {deliveryStates.filter(status => row.counts[status] > 0).map(status => (
                <Typography component="li" variant="body2" key={status}>
                  {managementState(status)} {managementNumber(row.counts[status])}
                </Typography>
              ))}
            </Box>
          </Stack>)}
        </Stack>}
      </Stack>
    </Card>}

    {reviewOpen && currentPreview && <ManagementDialog title="پیش‌نمایش پیامک" busy={pending === 'send'} onClose={closeReview}>
      <Typography variant="body2">
        {audience?.label} · {managementNumber(currentPreview.recipient_count)} نفر · {managementNumber(currentPreview.segments)} بخش پیامک
      </Typography>
      <Typography variant="body1" sx={{
        whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', unicodeBidi: 'plaintext',
        bgcolor: 'action.hover', borderRadius: 2, p: 2,
      }}>{currentPreview.message}</Typography>
      {currentPreview.recipient_count === 0 && <Alert severity="info">این گروه مخاطب واجد شرایطی ندارد.</Alert>}
      {sendFailure && <Alert severity="error">{errorMessage(sendFailure.error)}</Alert>}
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}
        sx={{ alignItems: { sm: 'center' }, justifyContent: 'flex-end' }}>
        <ManagementButton type="button" variant="outlined" autoFocus disabled={pending === 'send'} onClick={closeReview} sx={{ minHeight: 44 }}>
          بازگشت به ویرایش
        </ManagementButton>
        {currentPreview.token && currentPreview.mode !== 'disabled' && <ManagementButton type="button"
          color={currentPreview.mode === 'live' ? 'error' : 'primary'} sx={{ minHeight: 44 }}
          disabled={!!pending || requiresNewReview || currentPreview.recipient_count < 1} onClick={confirm}>
          {pending === 'send' ? 'در حال ثبت ارسال…' : sendFailure && !requiresNewReview
            ? 'تلاش دوباره برای ثبت ارسال'
            : `${currentPreview.mode === 'demo' ? 'ارسال آزمایشی به' : 'ارسال واقعی به'} ${managementNumber(currentPreview.recipient_count)} نفر`}
        </ManagementButton>}
      </Stack>
    </ManagementDialog>}
  </>;
}
