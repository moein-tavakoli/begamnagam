"""Write-only management of the Zibal internet payment gateway."""
from cryptography.fernet import InvalidToken
from django.db import transaction
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.vary import vary_on_cookie

from .management_api import staff_api
from .models import OperatorAudit, ZibalSettings
from .providers.zibal import valid_merchant
from .services import APIError
from .views import body


def saved_settings():
    try:
        return ZibalSettings.objects.filter(pk=1).first() or ZibalSettings()
    except InvalidToken:
        return ZibalSettings.objects.defer('merchant').filter(pk=1).first() or ZibalSettings()


def read_merchant(config):
    try:
        return config.merchant
    except InvalidToken:
        return None


def settings_data(config):
    return {'configured': valid_merchant(read_merchant(config)), 'description': config.description,
            'revision': config.revision}


@sensitive_variables('data', 'merchant')
@transaction.atomic
def update_settings(actor, data):
    revision, description = data.get('revision'), data.get('description')
    merchant = data.get('merchant', None)
    if (set(data) not in ({'revision', 'description'}, {'revision', 'description', 'merchant'})
            or type(revision) is not int or not 0 <= revision < 2147483647
            or not isinstance(description, str) or not 1 <= len(description.strip()) <= 120
            or not description.isprintable()
            or ('merchant' in data and merchant != '' and not valid_merchant(merchant))):
        raise APIError('invalid_zibal_settings', 'شرح تراکنش و توکن زیبال را بررسی کنید.', 422)

    config, _ = ZibalSettings.objects.defer('merchant').select_for_update().get_or_create(pk=1)
    if config.revision != revision:
        raise APIError('settings_changed', 'تنظیمات تغییر کرده است. صفحه را تازه‌سازی کنید.', 409)
    before = settings_data(config)
    fields = []
    if merchant is not None and merchant != read_merchant(config):
        config.merchant = merchant
        fields.append('merchant')
    if config.description != description.strip():
        config.description = description.strip()
        fields.append('description')
    if fields:
        config.revision += 1
        config.save(update_fields=[*fields, 'revision'])
        OperatorAudit.objects.create(actor=actor, action='update_zibal_settings', object_id='zibal',
            reason='ویرایش تنظیمات زیبال از پنل مدیریت', before=before, after=settings_data(config))
    return settings_data(config)


@vary_on_cookie
@staff_api(['GET', 'PUT'])
def configuration(request):
    if not request.user.is_superuser:
        raise APIError('forbidden', 'فقط مدیر اصلی می‌تواند تنظیمات زیبال را مدیریت کند.', 403)
    if request.method == 'PUT':
        return update_settings(request.user, body(request))
    return settings_data(saved_settings())
