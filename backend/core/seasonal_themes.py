"""The site-wide seasonal appearance selected by staff."""
from django.db import transaction
from django.views.decorators.vary import vary_on_cookie

from .management_api import staff_api
from .models import OperatorAudit, SeasonalThemeSettings
from .services import APIError, api
from .views import body


@api(['GET'])
def active_theme(request):
    theme = SeasonalThemeSettings.objects.filter(pk=1).values_list('theme', flat=True).first()
    return {'theme': theme if theme in SeasonalThemeSettings.Theme.values else SeasonalThemeSettings.Theme.DEFAULT}


@transaction.atomic
def update(actor, data):
    theme, revision = data.get('theme'), data.get('revision')
    if (set(data) != {'theme', 'revision'} or theme not in SeasonalThemeSettings.Theme.values
            or type(revision) is not int or not 0 <= revision < 2147483647):
        raise APIError('invalid_settings', 'تم یا نسخهٔ تنظیم تم معتبر نیست.', 422)

    current, _ = SeasonalThemeSettings.objects.select_for_update().get_or_create(pk=1)
    if current.revision != revision:
        raise APIError('settings_changed', 'تم فعال تغییر کرده است. آخرین وضعیت را دوباره دریافت کنید.', 409)
    if current.theme != theme:
        previous = current.theme
        current.theme = theme
        current.revision += 1
        current.save(update_fields=['theme', 'revision'])
        OperatorAudit.objects.create(
            actor=actor, action='update_seasonal_theme', object_id='seasonal-theme',
            reason='انتخاب تم مناسبتی در تنظیمات سایت',
            before={'theme': previous}, after={'theme': theme},
        )
    return {'theme': current.theme, 'revision': current.revision}


@vary_on_cookie
@staff_api(['GET', 'PUT'], 'core.manage_site_limits')
def configuration(request):
    if request.method == 'PUT':
        return update(request.user, body(request))
    saved = SeasonalThemeSettings.objects.filter(pk=1).values('theme', 'revision').first()
    return saved or {'theme': SeasonalThemeSettings.Theme.DEFAULT, 'revision': 0}
