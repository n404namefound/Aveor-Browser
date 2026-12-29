"""Browser engine abstraction layer (CEF backend)."""
from engine.cef_backend import (
    CefHistoryAdapter,
    CefLoadingInfo,
    CefProfileAdapter,
    CefWebPage,
    CefWebSettingsAdapter,
    CefWebView,
    clear_browsing_data,
    init_engine,
    is_engine_initialized,
    process_engine_events,
    shutdown_engine,
    start_message_loop_pump,
    stop_message_loop_pump,
)

__all__ = [
    "CefHistoryAdapter",
    "CefLoadingInfo",
    "CefProfileAdapter",
    "CefWebPage",
    "CefWebSettingsAdapter",
    "CefWebView",
    "clear_browsing_data",
    "init_engine",
    "is_engine_initialized",
    "process_engine_events",
    "shutdown_engine",
    "start_message_loop_pump",
    "stop_message_loop_pump",
]
