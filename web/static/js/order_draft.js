/* Сохранение и восстановление позиции прокрутки после POST-Redirect-GET в черновике заявки. */
(() => {
    "use strict";

    const storageKey = `order_draft_scroll:${window.location.pathname}`;

    function consumeSavedScrollY() {
        try {
            const raw = window.sessionStorage.getItem(storageKey);
            if (raw === null) {
                return null;
            }
            window.sessionStorage.removeItem(storageKey);
            const y = Number.parseInt(raw, 10);
            return Number.isFinite(y) && y >= 0 ? y : null;
        } catch {
            return null;
        }
    }

    function saveScrollY() {
        try {
            window.sessionStorage.setItem(storageKey, String(Math.round(window.scrollY)));
        } catch {
            // Игнорируем отказ хранилища (приватный режим или ограничения встроенного WebView).
        }
    }

    const savedY = consumeSavedScrollY();
    if (savedY !== null) {
        window.scrollTo(0, savedY);
    }

    document.addEventListener("submit", (event) => {
        const form = event.target;
        if (form instanceof HTMLFormElement && form.dataset.preserveScroll === "true") {
            saveScrollY();
        }
    });
})();