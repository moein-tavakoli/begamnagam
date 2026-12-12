import type { MessageTone, MessageToneOption } from './message-tones';
import { canonicalInput } from './input-digits.ts';
export type Category = {
  key?: string;
  group_id?: number;
  id: string;
  label: string;
  description: string;
  example: string;
};
export type Bootstrap = {
  conversion_experiment?: {
    key: 'off' | 'preview' | 'examples' | 'price';
    variant: 'control' | 'treatment' | null;
    inline_checkout: boolean;
    show_examples: boolean;
  };
  identity_requests_enabled?: boolean;
  message_tones?: MessageToneOption[];
  default_message_tone?: MessageTone;
  wallet_balance_toman?: string;
  payment_options?: { wallet_enabled: boolean; gateway_enabled: boolean; gateway_configured: boolean; wallet_terms_version: string; card_enabled?: boolean; receipt_channels?: ReceiptChannel[] };
  purchased_sends_remaining?: number;
  message_packages?: MessagePackage[];
  package_checkout_enabled?: boolean;
  demo_mode: boolean;
  otp_is_real?: boolean;
  authenticated: boolean;
  phone?: string;
  phone_masked?: string;
  unlimited_free_sends?: boolean;
  prepared_gifts_only?: boolean;
  prepared_gifts_remaining?: number;
  free_sends_remaining?: number;
  free_sends_total?: number;
  free_sends_earned_total?: number;
  price_toman: number;
  categories: Category[];
  category_groups?: { id: number; label: string }[];
  rewrite_mode: string;
  payment_backend?: string;
  recent_auth?: boolean;
  support_contact?: string;
  session_identity?: string;
  message_visibility_revision?: string;
};
export type Preview = {
  is_reply?: boolean;
  is_shared_destination?: boolean;
  recipient_masked?: string;
  message_tone?: MessageTone;
  payment_method?: 'credit' | 'wallet' | 'gateway';
  wallet_terms_version?: string;
  is_free?: boolean;
  credit_requirement?: 'personal_message' | 'prepared_gift_unavailable' | null;
  preview_id: string;
  terms_version?: string;
  rewritten_text: string;
  full_sms?: string;
  sms_segments?: number;
  price_toman: number;
  expires_at: string;
  moderation_mode: string;
};
export type Order = {
  payment_method?: 'legacy' | 'credit' | 'wallet' | 'gateway';
  uses_purchased_credit?: boolean;
  is_free?: boolean;
  is_reply?: boolean;
  is_shared_destination?: boolean;
  id: string;
  status: string;
  amount_toman: number;
  payment_mode?: string;
  financial_status?: string;
  delivery_status?: string;
  status_reason?: { code: string; message: string } | null;
};
export type MessagePackage = { experiment_only?: boolean; gift_only?: boolean; id: number; name: string; message_count: number; price_toman: number; active: boolean; sort_order: number; revision: number };
export type ReceiptChannel = { name: string; label: string; url: string };
export type CreditPurchase = { id: string; package_id: number; name: string; message_count: number; amount_toman: number; environment: string; status: string; payment_method?: string; redirect_url?: string | null; created_at: string;
  gift?: { id: string; status: 'unpaid' | 'ready' };
  resume_status?: 'ready' | 'unavailable' | null;
  resume_preview_id?: string | null;
  manual_payment_id?: string; card?: { number: string; holder: string; bank_name?: string }; receipt_channels?: ReceiptChannel[]; receipt_submitted_at?: string | null; review_note?: string };
export type Message = Order & {
  recipient_phone: string;
  recipient_masked: string;
  text: string;
  created_at: string;
};

export class ApiError extends Error {
  code: string;
  fields?: Record<string, string | string[]>;
  details?: unknown;
  constructor(
    message: string,
    code = "network_error",
    fields?: Record<string, string | string[]>,
    details?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.fields = fields;
    this.details = details;
  }
}

const requestUnavailable = "درخواست فعلاً انجام نشد؛ کمی بعد دوباره تلاش کن.";
const rewriteUnavailable = "آماده‌سازی متن موقتاً در دسترس نیست. کمی بعد دوباره تلاش کن.";
const requestTimeoutsMs = new Map([
  ['/messages/preview', 45_000],
  ['/messages/text-trials', 45_000],
  ['/manage/sms-broadcasts/preview', 45_000],
  ['/manage/ai/test', 25_000],
  ['/manage/payments/review', 40_000],
  ['/manage/deliveries/recheck', 20_000],
]);

// randomUUID is unavailable on a phone opening a local HTTP LAN address.
// getRandomValues remains available there and keeps retry keys unpredictable.
export function createIdempotencyKey(): string {
  if (typeof globalThis.crypto.randomUUID === "function")
    return globalThis.crypto.randomUUID();
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function csrfToken(): string {
  if (typeof document === "undefined") return "";
  return (
    document.cookie
      .split("; ")
      .find((row) => row.startsWith("csrftoken="))
      ?.split("=")
      .slice(1)
      .join("=") || ""
  );
}

export async function api<T>(
  path: string,
  options: {
    method?: string;
    body?: unknown;
    idempotencyKey?: string;
    signal?: AbortSignal;
    keepalive?: boolean;
    referrerPolicy?: ReferrerPolicy;
    beforeSessionReset?: (result: T) => Promise<void>;
  } = {},
): Promise<T> {
  const method = options.method || "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") {
    headers["Content-Type"] = "application/json";
    headers["X-CSRFToken"] = decodeURIComponent(csrfToken());
  }
  if (options.idempotencyKey)
    headers["Idempotency-Key"] = options.idempotencyKey;
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, requestTimeoutsMs.get(path) ?? 15_000);
  const cancel = () => controller.abort();
  if (options.signal?.aborted) cancel();
  options.signal?.addEventListener("abort", cancel, { once: true });
  try {
    const response = await fetch(`/api/v1${path}`, {
      method,
      credentials: "same-origin",
      cache: "no-store",
      keepalive: options.keepalive,
      referrerPolicy: options.referrerPolicy,
      headers,
      body:
        options.body === undefined ? undefined : JSON.stringify(canonicalInput(options.body)),
      signal: controller.signal,
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const code = data?.error?.code || "service_error";
      const safeServiceMessage = code === 'rewrite_unavailable' ? rewriteUnavailable : requestUnavailable;
      throw new ApiError(
        (response.status >= 500 ? safeServiceMessage : data?.error?.message) ||
          "سرویس در دسترس نیست. چند لحظه دیگر دوباره تلاش کنید.",
        code,
        response.status >= 500 ? undefined : data?.error?.fields,
        response.status >= 500 ? undefined : data?.error?.details,
      );
    }
    if (data === null)
      throw new ApiError(
        "پاسخ سرویس معتبر نیست. دوباره تلاش کنید.",
        "invalid_response",
      );
    if (typeof window !== 'undefined' && method === 'DELETE' && /^\/messages\/[a-f0-9-]+$/.test(path)) {
      window.dispatchEvent(new CustomEvent('message-visibility-changed'));
    }
    if (typeof window !== "undefined" && method === "POST" &&
        ["/auth/logout", "/auth/verify-otp", "/manage/login", "/manage/logout"].includes(path)) {
      // Both phone and staff authentication replace the shared Django session.
      // Clear private views in every open tab only after a successful response.
      // Other tabs reset immediately; the initiating OTP UI may finish bounded
      // visual feedback before this tab discards its anonymous form state.
      let resetTimer: ReturnType<typeof setTimeout> | undefined;
      const settled = path === "/auth/verify-otp" && options.beforeSessionReset
        ? Promise.race([
            Promise.resolve().then(() => options.beforeSessionReset!(data as T)).catch(() => {}),
            new Promise<void>(resolve => { resetTimer = setTimeout(resolve, 3000); }),
          ]).finally(() => clearTimeout(resetTimer))
        : undefined;
      window.dispatchEvent(new CustomEvent("privacy-reset", { detail: { settled } }));
      if (settled) await settled;
    }
    return data as T;
  } catch (error) {
    if (timedOut)
      throw new ApiError(
        "پاسخ سرویس بیش از حد طول کشید. چند لحظه دیگر دوباره تلاش کنید.",
        "request_timeout",
      );
    if (
      error instanceof ApiError ||
      (error instanceof DOMException && error.name === "AbortError")
    )
      throw error;
    throw new ApiError(
      "ارتباط با سرویس برقرار نشد. اتصال اینترنت را بررسی و دوباره تلاش کنید.",
    );
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", cancel);
  }
}

export function errorMessage(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : requestUnavailable;
}


export function approvedPaymentRedirect(value: string, demo: boolean): string {
  const url = new URL(value);
  if (!demo && url.origin === 'https://gateway.zibal.ir' && !url.username && !url.password &&
      !url.search && !url.hash && /^\/start\/[1-9][0-9]{0,18}$/.test(url.pathname)) return url.href;
  const hosts = demo ? ['www.zarinpal.com', 'sandbox.zarinpal.com'] : ['www.zarinpal.com'];
  if (url.protocol === 'https:' && hosts.includes(url.hostname) && url.pathname.startsWith('/pg/StartPay/')) return url.href;
  if (demo && url.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) && url.pathname.startsWith('/pg/StartPay/')) return url.href;
  throw new ApiError('نشانی درگاه معتبر نیست؛ از سابقه وضعیت را بررسی کن.', 'invalid_gateway');
}

export function openPaymentGateway(value: string, demo: boolean, beforeRedirect?: () => void): void {
  const url = approvedPaymentRedirect(value, demo);
  beforeRedirect?.();
  if (new URL(url).hostname !== 'gateway.zibal.ir') {
    window.location.assign(url);
    return;
  }
  const link = document.createElement('a');
  link.href = url;
  link.referrerPolicy = 'origin';
  document.body.append(link);
  link.click();
  link.remove();
}
