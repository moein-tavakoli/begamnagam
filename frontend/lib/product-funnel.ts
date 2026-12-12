"use client";

import { useCallback, useEffect, useRef, useState } from 'react';
import { api, ApiError } from './api';

type FunnelEvent =
  | [stage: 'form_opened' | 'draft_started' | 'recipient_step' | 'preview_requested' | 'trial_preview_ready' | 'preview_ready' |
      'send_clicked' | 'checkout_seen' | 'gateway_redirect']
  | [stage: 'form_error', detail: 'draft_short' | 'draft_unavailable' | 'invalid_phrase' | 'invalid_recipient' | 'consent' |
      'preview_expired' | 'review_rejected' | 'rewrite_unavailable' | 'preview_request' | 'send_request']
  | [stage: 'offer_seen', detail: 'preview_open' | 'preview_closed' | 'pricing_open' | 'pricing_closed']
  | [stage: 'offer_clicked', detail: 'starter' | 'packages' | 'catalog']
  | [stage: 'payment_clicked', detail: 'gateway' | 'card']
  | [stage: 'payment_error', detail: 'consent' | 'preview_expired' | 'package_changed' | 'payment_disabled' |
      'payment_reconciliation' | 'invalid_gateway' | 'request_timeout' | 'request_failed'];

type RecordEvent = (...event: FunnelEvent) => void;
const measuredPaths = new Set(['/', '/send', '/try-message', '/pricing', '/credits', '/credits/review', '/payments/receipt']);

export function previewErrorDetail(error: unknown) {
  const code = error instanceof ApiError ? error.code : '';
  if (code === 'rewrite_unavailable') return 'rewrite_unavailable';
  if (code === 'preview_expired') return 'preview_expired';
  if (['moderation_rejected', 'rewrite_output_rejected', 'rewrite_intent_changed'].includes(code)) return 'review_rejected';
  return 'preview_request';
}

export function useProductFunnel(sessionIdentity: string | undefined): RecordEvent {
  const pending = useRef(new Set<string>());
  return useCallback((...event: FunnelEvent) => {
    if (!sessionIdentity || !measuredPaths.has(window.location.pathname)) return;
    const [stage, detail = ''] = event;
    const key = `${sessionIdentity}:${stage}:${detail}`;
    const requests = pending.current;
    if (requests.has(key)) return;
    requests.add(key);
    // Keep short requests alive across navigation without delaying the product action.
    void api('/product-funnel/events', {
      method: 'POST', body: { stage, detail }, keepalive: true, referrerPolicy: 'origin',
    }).catch(() => {}).finally(() => requests.delete(key));
  }, [sessionIdentity]);
}

export function useFunnelVisibility<T extends HTMLElement>(
  enabled: boolean, record: RecordEvent, ...event: FunnelEvent
) {
  const [element, setElement] = useState<T | null>(null);
  const [stage, detail] = event;
  useEffect(() => {
    if (!enabled || !element || typeof IntersectionObserver === 'undefined') return;
    let visible = false;
    function report() {
      if (!visible || document.hidden) return;
      record(...event);
    }
    const observer = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting && entry.intersectionRatio >= 0.5;
      report();
    }, { threshold: 0.5 });
    observer.observe(element);
    document.addEventListener('visibilitychange', report);
    return () => {
      observer.disconnect();
      document.removeEventListener('visibilitychange', report);
    };
  }, [enabled, element, record, stage, detail]);
  return setElement;
}

export function exhaustedFunnelSession(data: {
  authenticated: boolean;
  session_identity?: string;
  unlimited_free_sends?: boolean;
  free_sends_remaining?: number;
  prepared_gifts_only?: boolean;
  prepared_gifts_remaining?: number;
  purchased_sends_remaining?: number;
} | null): string | undefined {
  const remaining = data?.prepared_gifts_only ? data.prepared_gifts_remaining : data?.free_sends_remaining;
  if (data?.authenticated && !data.unlimited_free_sends &&
      remaining === 0 && data.purchased_sends_remaining === 0) {
    return data.session_identity;
  }
}
