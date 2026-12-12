from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from core.models import (AbuseReport, Account, AdminSMSBroadcast, Invitation, InvitationSend, KavenegarSettings,
                         ManualPayment, ManualPaymentSettings, MessageAttempt, Order, OTPChallenge, PackageGift, PaymentAttempt,
                         Preview, SupportMessage, ZibalSettings)
from core.privacy import decrypt, encrypt


class Command(BaseCommand):
    help = 'Re-encrypt with the configured active key; needs old keys as fallbacks. HMAC identifiers do not change.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        count = 0
        try:
            with transaction.atomic():
                for model, field in [
                    # Payment verification locks its attempt before locking Account.
                    (PaymentAttempt, 'zibal_merchant'),
                    (MessageAttempt, 'original_text'), (MessageAttempt, 'recipient_phone'),
                    (Account, 'phone_cipher'), (OTPChallenge, 'phone_cipher'),
                    (Order, 'recipient_cipher'), (Order, 'text'), (Order, 'full_sms'),
                    (Preview, 'original_text'), (Preview, 'text'), (Preview, 'full_sms'), (Preview, 'generated_body'),
                    (AbuseReport, 'details'), (Invitation, 'phone_cipher'), (InvitationSend, 'full_sms'),
                    (ManualPaymentSettings, 'card_number'), (ManualPayment, 'card_number'),
                    (ManualPayment, 'receipt_reference'), (ManualPayment, 'confirmed_reference'),
                    (SupportMessage, 'text'), (KavenegarSettings, 'api_key'),
                    (AdminSMSBroadcast, 'message'),
                    (PackageGift, 'recipient_phone'), (PackageGift, 'sender_name'),
                    (ZibalSettings, 'merchant'),
                ]:
                    records = model.objects.select_for_update()
                    if model is PaymentAttempt:
                        records = records.filter(provider='zibal').exclude(zibal_merchant='')
                    for obj in records.iterator(chunk_size=200):
                        value = getattr(obj, field)
                        if not value:
                            continue
                        raw_cipher_field = field.endswith('_cipher')
                        plain = decrypt(value) if raw_cipher_field else value
                        if options['apply']:
                            setattr(obj, field, encrypt(plain) if raw_cipher_field else plain)
                            obj.save(update_fields=[field])
                        count += 1
        except Exception:
            raise CommandError('Key validation/rotation failed; transaction rolled back. No private data logged.') from None
        self.stdout.write(f'{"Re-encrypted" if options["apply"] else "Validated"} {count} fields; HMAC identifiers and financial events unchanged.')
