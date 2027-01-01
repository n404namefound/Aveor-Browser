from datetime import datetime

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from suggestions import HistoryManager
from theme import build_m3_palette, load_m3_icon, load_m3_pixmap
from widgets import apply_m3_scrollbars


class HistoryPageWidget(QWidget):
    """In-browser history viewer page with instant M3 search and removal (Ctrl+H)."""

    open_url = Signal(str)

    def __init__(
        self,
        history_mgr: HistoryManager,
        parent=None,
        theme_mode: str = "dark",
        accent_color: str = "#d8c8fa",
    ):
        super().__init__(parent)
        self.setObjectName("InternalPageHost")
        self.history_mgr = history_mgr
        self._theme_mode = theme_mode
        self._accent_color = accent_color
        self._build_ui()
        self.refresh()

    def set_theme(self, mode: str, accent: str):
        self._theme_mode = mode
        self._accent_color = accent
        apply_m3_scrollbars(self.list_widget, mode, accent)
        self.refresh()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(14)

        header = QHBoxLayout()
        title = QLabel("История посещений", self)
        title.setObjectName("SectionTitle")

        self.btn_del_sel = QPushButton("Удалить выбранное", self)
        self.btn_del_sel.setObjectName("EssentialTile")
        self.btn_del_sel.clicked.connect(self._delete_selected)

        self.btn_clear = QPushButton("Очистить всё", self)
        self.btn_clear.setObjectName("DangerButton")
        self.btn_clear.clicked.connect(self._clear_history)

        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.btn_del_sel)
        header.addWidget(self.btn_clear)
        root.addLayout(header)

        self.search = QLineEdit(self)
        self.search.setObjectName("SearchBar")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Поиск по названию или адресу…")
        self.search.textChanged.connect(self._populate)
        root.addWidget(self.search)

        card = QFrame(self)
        card.setObjectName("Card")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(12, 12, 12, 12)
        c_lay.setSpacing(8)

        self.list_widget = QListWidget(card)
        self.list_widget.setObjectName("ZenTabList")
        self.list_widget.setSpacing(2)
        self.list_widget.setIconSize(QSize(16, 16))
        self.list_widget.itemDoubleClicked.connect(self._on_open)
        apply_m3_scrollbars(self.list_widget)
        c_lay.addWidget(self.list_widget, 1)

        self.empty_state = QWidget(card)
        es_lay = QVBoxLayout(self.empty_state)
        es_lay.setContentsMargins(16, 36, 16, 36)
        es_lay.setSpacing(10)
        es_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_icon = QLabel(self.empty_state)
        self._empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_lbl = QLabel("История посещений пуста", self.empty_state)
        self.empty_lbl.setObjectName("MutedText")
        self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        es_lay.addWidget(self._empty_icon)
        es_lay.addWidget(self.empty_lbl)
        c_lay.addWidget(self.empty_state)

        root.addWidget(card, 1)

        footer = QHBoxLayout()
        hint = QLabel("Двойной клик по записи откроет страницу.", self)
        hint.setObjectName("MutedText")
        btn_open = QPushButton("Открыть", self)
        btn_open.setObjectName("FilledButton")
        btn_open.clicked.connect(lambda: self._on_open(self.list_widget.currentItem()))
        footer.addWidget(hint)
        footer.addStretch(1)
        footer.addWidget(btn_open)
        root.addLayout(footer)

    def refresh(self):
        self._populate(self.search.text())

    def _populate(self, query: str):
        self.list_widget.clear()
        p = build_m3_palette(self._theme_mode, self._accent_color)
        icon = load_m3_icon("history", p["primary"], 15)
        for entry in self.history_mgr.match(query, limit=200):
            title = str(entry.get("title", "Страница"))[:56]
            url = str(entry.get("url", ""))
            ts = entry.get("visited_at")
            ts_str = ""
            if isinstance(ts, (int, float)) and ts > 0:
                ts_str = datetime.fromtimestamp(ts).strftime("%d.%m %H:%M  •  ")
            item = QListWidgetItem(icon, f"{ts_str}{title}  —  {url}")
            item.setData(Qt.ItemDataRole.UserRole, url)
            item.setToolTip(url)
            self.list_widget.addItem(item)
        has_items = self.list_widget.count() > 0
        self.list_widget.setVisible(has_items)
        self.empty_state.setVisible(not has_items)
        if not has_items:
            self._empty_icon.setPixmap(load_m3_pixmap("history", p["on_surface_variant"], 32))
            self.empty_lbl.setText(
                "Ничего не найдено" if query.strip() else "История посещений пуста"
            )

    def _on_open(self, item: QListWidgetItem | None):
        if item is None:
            return
        url = item.data(Qt.ItemDataRole.UserRole)
        if url:
            self.open_url.emit(url)

    def _delete_selected(self):
        item = self.list_widget.currentItem()
        if item is None:
            return
        url = item.data(Qt.ItemDataRole.UserRole)
        if url:
            self.history_mgr.remove(url)
            self._populate(self.search.text())

    def _clear_history(self):
        self.history_mgr.clear()
        self._populate("")


class HistoryDialog(QDialog):
    """Dialog wrapper kept for API compatibility; browser opens HistoryPageWidget inside a tab."""

    open_url = Signal(str)

    def __init__(self, history_mgr: HistoryManager, parent=None):
        super().__init__(parent)
        self.setWindowTitle("История — Aveor Browser")
        self.setMinimumSize(620, 500)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.page_widget = HistoryPageWidget(history_mgr, self)
        self.page_widget.open_url.connect(self._forward_open)
        lay.addWidget(self.page_widget)
        self.search = self.page_widget.search
        self.list_widget = self.page_widget.list_widget
        self.btn_del_sel = self.page_widget.btn_del_sel
        self.btn_clear = self.page_widget.btn_clear

    def _forward_open(self, url: str):
        self.open_url.emit(url)
        self.accept()

    def _populate(self, query: str):
        self.page_widget._populate(query)

    def _delete_selected(self):
        self.page_widget._delete_selected()

    def _clear_history(self):
        self.page_widget._clear_history()

    def _on_open(self, item: QListWidgetItem | None):
        self.page_widget._on_open(item)
