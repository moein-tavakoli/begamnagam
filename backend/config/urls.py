from django.contrib import admin
from django.urls import include, path
from core import views
from core import invitations
from core import management_api as management
from core import management_changelog
from core import management_monitoring
from core import monitoring_access
from core import staff_management
from core import ai_management
from core import wallet_views
from core import package_views
from core import package_gifts
from core import example_views
from core import kavenegar_settings, sms_template_settings, zibal_settings
from core import manual_payment_views, support_views, provider_balances
from core import personal_share
from core import identity_consent, identity_settings
from core import seasonal_themes
from core import conversion_experiments, product_funnel, text_trials
from core import admin_broadcasts

handler404 = "core.views.not_found"
handler500 = "core.views.server_error"

urlpatterns = [
    path('api/v1/conversion-exposures', conversion_experiments.exposure),
    path('api/v1/product-funnel/events', product_funnel.events),
    path('api/v1/manage/staff/catalog', staff_management.catalog),
    path('api/v1/manage/staff/roles', staff_management.role_list),
    path('api/v1/manage/staff/roles/<int:role_id>', staff_management.role_detail),
    path('api/v1/manage/staff/employees', staff_management.employee_list),
    path('api/v1/manage/staff/employees/<int:user_id>', staff_management.employee_detail),
    path('api/v2/', include('core.api_v2.urls')),
    path('api/v1/manage/message-examples', example_views.catalog),
    path('api/v1/manage/message-examples/<str:kind>', example_views.save),
    path('api/v1/manage/message-examples/<str:kind>/<int:record_id>', example_views.save),
    path('api/v1/manage/message-examples/<str:kind>/<int:record_id>/delete', example_views.delete),
    path('api/v1/manage/sms-template', sms_template_settings.configuration),
    path('api/v1/manage/sms-broadcasts', admin_broadcasts.broadcasts),
    path('api/v1/manage/sms-broadcasts/preview', admin_broadcasts.preview),
    path('api/v1/manage/sms-template/preview', sms_template_settings.preview),
    path('api/v1/manage/sms-template/kavenegar-key', kavenegar_settings.configuration),
    path('api/v1/manage/zibal-settings', zibal_settings.configuration),
    path("api/v1/manage/provider-balances/<str:provider>", provider_balances.balance),
    path('api/v1/support/summary', support_views.summary),
    path('api/v1/support/messages', support_views.messages),
    path('api/v1/support/read', support_views.read),
    path('api/v1/manage/support/summary', support_views.staff_summary),
    path('api/v1/manage/support/inbox', support_views.inbox),
    path('api/v1/manage/support/<uuid:thread_id>/messages', support_views.staff_messages),
    path('api/v1/manage/support/<uuid:thread_id>/read', support_views.staff_read),
    path('api/v1/manage/support/<uuid:thread_id>/close', support_views.close),
    path('api/v1/manage/manual-payment-settings', manual_payment_views.configuration),
    path('api/v1/manage/manual-payments/grant', manual_payment_views.manual_grant),
    path('api/v1/manage/manual-payments/<uuid:manual_id>/approve', manual_payment_views.approve_payment),
    path('api/v1/manage/manual-payments/<uuid:manual_id>/reject', manual_payment_views.reject_payment),
    path('api/v1/credit-purchases/<uuid:purchase_id>/receipt', manual_payment_views.receipt),
    path('api/v1/credit-purchases/<uuid:purchase_id>/cancel-card', manual_payment_views.cancel),
    path('api/v1/wallet', wallet_views.wallet),
    path('api/v1/wallet/topups', wallet_views.topups),
    path('api/v1/wallet/topups/<uuid:topup_id>', wallet_views.topup),
    path('api/v1/orders/<uuid:order_id>/pay-wallet', wallet_views.pay_order),
    path('api/v1/manage/packages', package_views.packages),
    path('api/v1/manage/packages/<int:package_id>', package_views.package_update),
    path('api/v1/credit-purchases', package_views.purchases),
    path('api/v1/package-gifts', package_gifts.gifts),
    path('api/v1/package-gifts/<uuid:gift_id>/accept', package_gifts.accept),
    path('api/v1/credit-purchases/<uuid:purchase_id>', package_views.purchase_detail),
    path('api/v1/orders/<uuid:order_id>/confirm-credit', views.confirm_free),
    path("api/v1/manage/ai", ai_management.configuration),
    path("api/v1/manage/ai/test", ai_management.evaluate),
    path("api/v1/manage/session", management.session),
    path("api/v1/manage/changelog", management_changelog.changelog),
    path("api/v1/manage/login", management.login_view),
    path("api/v1/manage/logout", management.logout_view),
    path("api/v1/manage/dashboard", management.dashboard),
    path("api/v1/manage/monitoring", management_monitoring.monitoring),
    path('api/v1/manage/monitoring/access', monitoring_access.access),
    path('api/v1/manage/monitoring/settings', monitoring_access.configuration),
    path('api/v1/manage/identity-settings', identity_settings.configuration),
    path('api/v1/manage/seasonal-theme', seasonal_themes.configuration),
    path("api/v1/manage/records/<slug:resource>", management.records),
    path("api/v1/manage/users/<int:account_id>", management.user_summary),
    path("api/v1/manage/users/<int:account_id>/activity", management.user_activity),
    path("api/v1/manage/users/<int:account_id>/attempts/<uuid:attempt_id>/texts", management.review_attempt),
    path("api/v1/manage/limits", management.limits),
    path("api/v1/manage/request-limits/<slug:scope>", management.request_limits),
    path("api/v1/manage/actions", management.action),
    path("api/v1/manage/payments/review", management.payment_review),
    path("api/v1/manage/deliveries/recheck", management.delivery_review),
    path("api/v1/manage/deliveries/dismiss", management.delivery_dismiss),
    path("api/v1/manage/reports/<uuid:report_id>/review", management.review_report),
    path("api/v1/manage/orders/<uuid:order_id>/texts", management.review_message),
    path("admin/", admin.site.urls),
    path("healthz", views.health),
    path("api/v1/bootstrap", views.bootstrap),
    path("api/v1/seasonal-theme", seasonal_themes.active_theme),
    path("api/v1/auth/request-otp", views.request_otp),
    path("api/v1/auth/verify-otp", views.verify_otp),
    path("api/v1/auth/logout", views.logout_view),
    path("api/v1/personal-share", personal_share.manage),
    path("api/v1/personal-share/resolve", personal_share.resolve),
    path("api/v1/identity-requests", identity_consent.collection),
    path("api/v1/identity-requests/<uuid:consent_id>", identity_consent.decision),
    path("api/v1/identity-requests/<uuid:consent_id>/phone", identity_consent.phone),
    path("api/v1/messages/preview", views.preview),
    path("api/v1/messages/text-trials", views.text_trial),
    path("api/v1/messages/text-trials/<uuid:trial_id>/bind", text_trials.bind),
    path("api/v1/messages/preview/<uuid:preview_id>", views.resume_preview),
    path("api/v1/messages", views.messages),
    path("api/v1/messages/<uuid:order_id>", views.hide_message),
    path("api/v1/orders", views.create_order),
    path("api/v1/orders/<uuid:order_id>/pay-demo", views.pay_demo),
    path("api/v1/orders/<uuid:order_id>/confirm-free", views.confirm_free),
    path("api/v1/orders/<uuid:order_id>", views.order_detail),
    path("api/v1/orders/<uuid:order_id>/payments", views.begin_payment),
    path("api/v1/payments/return/zarinpal", views.payment_return),
    path("api/v1/payments/return/zibal", views.payment_return, {"provider": "zibal"}),
    path("api/v1/recipient/actions/<str:action>", views.recipient_action),
    path("api/v1/account/deletion", views.request_deletion),
    path("api/v1/operations/status", views.operations_status),
    path("api/v1/preferences", views.preferences),
    path("api/v1/invitations", invitations.invitations_view),
    path("api/v1/invitations/<uuid:invitation_id>/resend", invitations.resend_view),
]
