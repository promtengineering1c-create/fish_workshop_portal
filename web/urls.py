"""
Маршруты публичной витрины, скачивания/отправки прайса, 3-шаговой регистрации-подписки, входа, сброса пароля по Email и отписки.
"""

from django.urls import path

from web import views, views_account, views_auth

app_name = "web"

urlpatterns = [
    path("", views.IndexView.as_view(), name="index"),
    path("healthz/", views.healthz_view, name="healthz"),
    path("price/download/", views.price_download_view, name="price_download"),
    
    # Аутентификация, OTP-верификация и сброс пароля (Этап 6)
    path("auth/register/", views_auth.register_view, name="register"),
    path("auth/login/", views_auth.login_view, name="login"),
    path("auth/logout/", views_auth.logout_view, name="logout"),
    path("auth/verify-email/", views_auth.verify_email_view, name="verify_email"),
    path(
        "auth/verify-email/resend/",
        views_auth.resend_email_otp_view,
        name="resend_email_otp",
    ),
    path(
        "auth/password-reset/",
        views_auth.password_reset_request_view,
        name="password_reset_request",
    ),
    path(
        "auth/password-reset/confirm/",
        views_auth.password_reset_confirm_view,
        name="password_reset_confirm",
    ),
    # Личный кабинет и модерация допуска к заявкам (Этап 6)
    path("account/", views_account.account_dashboard_view, name="account_dashboard"),
    path(
        "account/order-access/request/",
        views_account.request_order_access_view,
        name="account_request_order_access",
    ),
    # TBD(depends: stage 10): Маршруты 3-шаговой подписки и отписки (subscription_service).
]

