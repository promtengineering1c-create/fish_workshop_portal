"""
Тонкие контроллеры витрины и клиентского контура: рендеринг каталога, обработка HTMX-шагов регистрации/подписки, подтверждение Email, сброс пароля и отдача .xlsx.
"""

import io
from typing import Any

from django.conf import settings
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.views.generic import TemplateView

from config.container import get_catalog_service, get_storage

_MAX_SEARCH_QUERY_LEN = 100
XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)


class IndexView(TemplateView):
    template_name = "web/index.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        storage = get_storage()

        q = self.request.GET.get("q", "").strip()[:_MAX_SEARCH_QUERY_LEN]
        
        context["showcase"] = get_catalog_service().get_showcase(search=q or None)
        context["price_download_available"] = storage.exists(
            settings.PRICE_XLSX_FILENAME
        )
        context["q"] = q
        context["map_embed_url"] = settings.MAP_EMBED_URL
        context["map_route_url"] = settings.MAP_ROUTE_URL

        # TBD(depends: stage 3): График выездной торговли MobileTradeSchedule.
        return context


def price_download_view(request: HttpRequest) -> FileResponse:
    """
    Тонкий контроллер прямой отдачи актуального кэша прайса.
    """
    storage = get_storage()
    try:
        data = storage.load(settings.PRICE_XLSX_FILENAME)
    except FileNotFoundError as exc:
        raise Http404(
            "Прайс-лист временно недоступен или находится в процессе сборки."
        ) from exc

     response = FileResponse(
        io.BytesIO(data),
        as_attachment=True,
        filename="price_list.xlsx",
        content_type=_XLSX_CONTENT_TYPE,
    )

    response["Cache-Control"] = "no-cache"
    return response

# TBD(depends: stages 7-8): Контроллеры разовой отправки прайса на Email (HTMX),
# 3-шагового онбординга подписки, регистрации, входа и сброса пароля будут 
# реализованы по мере внедрения account_service и subscription_service.



def healthz_view(request: HttpRequest) -> HttpResponse:
    """Легковесный эндпоинт проверки готовности для Docker healthcheck без запросов к БД."""
    return HttpResponse("ok", content_type="text/plain", status=200)
