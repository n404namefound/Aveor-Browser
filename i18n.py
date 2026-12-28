"""Словарь локализации RU / EN для интерфейса Aveor Browser."""
from __future__ import annotations

TRANSLATIONS: dict[str, dict[str, str]] = {
    "ru": {
        "new_tab": "Новая вкладка",
        "search_placeholder": "Поиск в Zenit или введите адрес",
        "tabs_title": "Вкладки",
        "workspace_title": "Пространство",
        "bookmarks_bar": "Панель закладок",
        "settings": "Настройки",
        "history": "История",
        "downloads": "Загрузки",
        "extensions": "Расширения",
        "menu": "Меню",
        "back": "Назад",
        "forward": "Вперёд",
        "reload": "Обновить",
        "home": "Домой",
        "sec_appearance": "Внешний вид",
        "sec_newtab": "Новая вкладка",
        "sec_tabs": "Вкладки и пространства",
        "sec_search": "Поиск",
        "sec_performance": "Производительность и сеть",
        "sec_extensions": "Расширения",
        "sec_privacy": "Приватность и сброс",
        "sec_passwords": "Пароли",
        "sec_domain_rules": "Правила доменов",
        "sec_sync_backup": "Бэкап и синхронизация",
        "sec_power_tools": "Автоматизация и диагностика",
        "sec_ui_builder": "Конструктор интерфейса",
        "sec_system": "Система и клавиши",
        "save_apply": "Сохранить и применить",
        "close": "Закрыть",
    },
    "en": {
        "new_tab": "New tab",
        "search_placeholder": "Search with Zenit or enter URL",
        "tabs_title": "Tabs",
        "workspace_title": "Workspace",
        "bookmarks_bar": "Bookmarks bar",
        "settings": "Settings",
        "history": "History",
        "downloads": "Downloads",
        "extensions": "Extensions",
        "menu": "Menu",
        "back": "Back",
        "forward": "Forward",
        "reload": "Reload",
        "home": "Home",
        "sec_appearance": "Appearance",
        "sec_newtab": "New Tab",
        "sec_tabs": "Tabs & Workspaces",
        "sec_search": "Search",
        "sec_performance": "Performance & Network",
        "sec_extensions": "Extensions",
        "sec_privacy": "Privacy & Reset",
        "sec_passwords": "Passwords",
        "sec_domain_rules": "Domain Rules",
        "sec_sync_backup": "Backup & Sync",
        "sec_power_tools": "Automation & Diagnostics",
        "sec_ui_builder": "UI Builder",
        "sec_system": "System & Shortcuts",
        "save_apply": "Save & Apply",
        "close": "Close",
    },
}


def tr(key: str, lang: str = "ru", default: str | None = None) -> str:
    code = "en" if (lang or "").lower().startswith("en") else "ru"
    table = TRANSLATIONS.get(code, TRANSLATIONS["ru"])
    if key in table:
        return table[key]
    return TRANSLATIONS["ru"].get(key, default if default is not None else key)
