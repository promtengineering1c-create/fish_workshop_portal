"""
Маршруты публичной витрины, скачивания/отправки прайса, 3-шаговой регистрации-подписки, входа, сброса пароля по Email и отписки.
"""

from django.urls import path

from web import views, views_account, views_auth, views_orders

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
    # Контур B2C-заявок (Этап 8.1)
    path("account/orders/", views_orders.order_list_view, name="order_list"),
    path(
        "account/orders/drafts/create/",
        views_orders.order_create_draft_view,
        name="order_create_draft",
    ),
    path(
        "account/orders/drafts/select/",
        views_orders.order_select_draft_view,
        name="order_select_draft",
    ),
    path(
        "account/orders/items/add/",
        views_orders.order_add_items_view,
        name="order_add_items",
    ),
    path(
        "account/orders/<int:order_id>/",
        views_orders.order_detail_view,
        name="order_detail",
    ),
    path(
        "account/orders/<int:order_id>/download/",
        views_orders.order_download_xlsx_view,
        name="order_download_xlsx",
    ),
    path(
        "account/orders/<int:order_id>/copy/",
        views_orders.order_copy_view,
        name="order_copy",
    ),
    path(
        "account/orders/<int:order_id>/delete/",
        views_orders.order_delete_draft_view,
        name="order_delete_draft",
    ),
    path(
        "account/orders/<int:order_id>/submit/",
        views_orders.order_submit_view,
        name="order_submit",
    ),
    path(
        "account/orders/<int:order_id>/confirm/",
        views_orders.order_confirm_view,
        name="order_confirm",
    ),
    path(
        "account/orders/<int:order_id>/cancel/",
        views_orders.order_cancel_view,
        name="order_cancel",
    ),
    path(
        "account/orders/<int:order_id>/save/",
        views_orders.order_save_draft_view,
        name="order_save_draft",
    ),
    path(
        "account/orders/<int:order_id>/items/<uuid:line_id>/duplicate/",
        views_orders.order_duplicate_item_view,
        name="order_duplicate_item",
    ),
    path(
        "account/orders/<int:order_id>/items/<uuid:line_id>/remove/",
        views_orders.order_remove_item_view,
        name="order_remove_item",
    ),
    # TBD(depends: stage 10): Маршруты 3-шаговой подписки и отписки (subscription_service).
]

