import json
import os
from pathlib import Path
from typing import Any
import weakref

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import config as app_config
from engine import DownloadState
from theme import build_m3_palette, load_m3_pixmap
from widgets import apply_m3_scrollbars


def _fmt_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "—"
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if num_bytes < 1024:
            return f"{num_bytes:.0f} {unit}" if unit == "Б" else f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} ТБ"


class DownloadRow(QWidget):
    """Download entry card with progress, open-file, and open-folder buttons."""

    def __init__(
        self,
        file_path: Path,
        download: Any = None,
        saved_meta: dict[str, Any] | None = None,
        on_state_change=None,
    ):
        super().__init__()
        self.download = download
        self.file_path = file_path
        self._on_state_change = on_state_change

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        info = QVBoxLayout()
        info.setSpacing(2)

        self.lbl_name = QLabel(file_path.name, self)
        self.lbl_name.setObjectName("TabTitle")

        status_text = "Загрузка…"
        if saved_meta is not None:
            status_text = saved_meta.get("status", "Готово")
        self.lbl_status = QLabel(status_text, self)
        self.lbl_status.setObjectName("MutedText")

        info.addWidget(self.lbl_name)
        info.addWidget(self.lbl_status)

        self.btn_open = QPushButton("Открыть", self)
        self.btn_open.setObjectName("TonalButton")
        self.btn_open.setVisible(saved_meta is not None and file_path.exists())
        self.btn_open.clicked.connect(self._open_file)

        self.btn_cancel = QPushButton("Отмена", self)
        self.btn_cancel.setObjectName("EssentialTile")
        self.btn_cancel.setVisible(download is not None and saved_meta is None)
        if download is not None and hasattr(download, "cancel"):
            self.btn_cancel.clicked.connect(download.cancel)

        self.btn_folder = QPushButton("Папка", self)
        self.btn_folder.setObjectName("EssentialTile")
        self.btn_folder.clicked.connect(self._open_folder)

        top.addLayout(info, 1)
        top.addWidget(self.btn_cancel)
        top.addWidget(self.btn_open)
        top.addWidget(self.btn_folder)
        lay.addLayout(top)

        self.bar = QProgressBar(self)
        self.bar.setRange(0, 100)
        if saved_meta is not None:
            self.bar.setValue(100 if status_text.startswith("Готово") else 0)
            self.bar.setVisible(False)
        lay.addWidget(self.bar)

        if download is not None:
            download.receivedBytesChanged.connect(self._update_progress)
            download.stateChanged.connect(self._update_state)

    def _open_file(self):
        if self.file_path.exists():
            os.startfile(str(self.file_path))

    def _open_folder(self):
        if self.file_path.parent.exists():
            os.startfile(str(self.file_path.parent))

    def _update_progress(self):
        if self.download is None:
            return
        total = self.download.totalBytes()
        recv = self.download.receivedBytes()
        if total > 0:
            pct = int(recv * 100 / total)
            self.bar.setValue(pct)
            self.lbl_status.setText(f"{pct}%  •  {_fmt_size(recv)} / {_fmt_size(total)}")
        else:
            self.lbl_status.setText(f"Скачано {_fmt_size(recv)}")

    def _update_state(self, state):
        if state in (
            DownloadState.DownloadCompleted,
            DownloadState.DownloadCancelled,
            DownloadState.DownloadInterrupted,
        ):
            self.btn_cancel.setVisible(False)
        if state == DownloadState.DownloadCompleted:
            total = self.download.totalBytes() if self.download else 0
            self.bar.setValue(100)
            self.bar.setVisible(False)
            self.lbl_status.setText(f"Готово  •  {_fmt_size(total)}")
            self.btn_open.setVisible(True)
        elif state == DownloadState.DownloadCancelled:
            self.bar.setVisible(False)
            self.lbl_status.setText("Отменено")
        elif state == DownloadState.DownloadInterrupted:
            self.bar.setVisible(False)
            err = ""
            if self.download is not None and hasattr(self.download, "errorString"):
                err = str(self.download.errorString() or "").strip()
            self.lbl_status.setText(f"Ошибка загрузки ({err})" if err else "Ошибка загрузки")
        if self._on_state_change is not None:
            self._on_state_change(self.file_path, self.lbl_status.text())


_LIVE_DOWNLOAD_PAGES: weakref.WeakSet["DownloadsPageWidget"] = weakref.WeakSet()


def _dl_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except (OSError, ValueError):
        return str(path)


class DownloadsPageWidget(QWidget):
    """In-browser persistent downloads manager page (Ctrl+J)."""

    def __init__(
        self,
        parent=None,
        storage_path: Path | None = None,
        theme_mode: str = "dark",
        accent_color: str = "#d8c8fa",
        incognito: bool = False,
    ):
        super().__init__(parent)
        self.setObjectName("InternalPageHost")
        self._incognito = bool(incognito)
        self.storage_path = storage_path if storage_path is not None else app_config.DOWNLOADS_PATH
        self._theme_mode = theme_mode
        self._accent_color = accent_color
        self._records: list[dict[str, Any]] = [] if self._incognito else self._load_records()
        if not self._incognito:
            _LIVE_DOWNLOAD_PAGES.add(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(14)

        header = QHBoxLayout()
        title = QLabel("Загрузки", self)
        title.setObjectName("SectionTitle")
        btn_clear = QPushButton("Очистить список", self)
        btn_clear.setObjectName("TonalButton")
        btn_clear.clicked.connect(self.clear_history)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(btn_clear)
        root.addLayout(header)

        self.search = QLineEdit(self)
        self.search.setObjectName("SearchBar")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Поиск по имени файла или статусу…")
        self.search.textChanged.connect(self._apply_filter)
        root.addWidget(self.search)

        card = QFrame(self)
        card.setObjectName("Card")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(12, 12, 12, 12)
        c_lay.setSpacing(8)

        self.list_widget = QListWidget(card)
        self.list_widget.setObjectName("ZenTabList")
        self.list_widget.setSpacing(4)
        apply_m3_scrollbars(self.list_widget)
        c_lay.addWidget(self.list_widget, 1)

        self.empty_state = QWidget(card)
        es_lay = QVBoxLayout(self.empty_state)
        es_lay.setContentsMargins(16, 36, 16, 36)
        es_lay.setSpacing(10)
        es_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        p = build_m3_palette(self._theme_mode, self._accent_color)
        self._empty_icon = QLabel(self.empty_state)
        self._empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_icon.setPixmap(load_m3_pixmap("download", p["on_surface_variant"], 32))
        self.empty_lbl = QLabel("Загрузок пока нет", self.empty_state)
        self.empty_lbl.setObjectName("MutedText")
        self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        es_lay.addWidget(self._empty_icon)
        es_lay.addWidget(self.empty_lbl)
        c_lay.addWidget(self.empty_state)
        root.addWidget(card, 1)

        self._restore_saved()
        self._sync_empty_state()

    def set_theme(self, mode: str, accent: str):
        self._theme_mode = mode
        self._accent_color = accent
        p = build_m3_palette(mode, accent)
        self._empty_icon.setPixmap(load_m3_pixmap("download", p["on_surface_variant"], 32))
        apply_m3_scrollbars(self.list_widget, mode, accent)

    def _load_records(self) -> list[dict[str, Any]]:
        if not self.storage_path.exists():
            return []
        try:
            data = json.loads(self.storage_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save_records(self):
        if self._incognito:
            return
        try:
            app_config.atomic_write_text(
                self.storage_path,
                json.dumps(self._records[:100], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            my_key = _dl_key(self.storage_path)
            for sibling in list(_LIVE_DOWNLOAD_PAGES):
                if sibling is self or sibling._incognito or _dl_key(sibling.storage_path) != my_key:
                    continue
                sibling._records = [dict(r) for r in self._records]
        except OSError:
            pass

    def _restore_saved(self):
        for rec in self._records:
            p = Path(rec.get("path", ""))
            if not p.name:
                continue
            item = QListWidgetItem()
            row = DownloadRow(p, saved_meta=rec)
            item.setSizeHint(row.sizeHint())
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, row)

    def _sync_empty_state(self):
        visible_rows = 0
        for i in range(self.list_widget.count()):
            if not self.list_widget.item(i).isHidden():
                visible_rows += 1
        has_visible = visible_rows > 0
        self.list_widget.setVisible(has_visible)
        self.empty_state.setVisible(not has_visible)
        self.empty_lbl.setVisible(not has_visible)
        if not has_visible:
            q = self.search.text().strip() if hasattr(self, "search") else ""
            self.empty_lbl.setText("Ничего не найдено" if q else "Загрузок пока нет")

    def _apply_filter(self, query: str):
        q = query.strip().lower()
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            w = self.list_widget.itemWidget(item)
            if w is None:
                continue
            hay = f"{w.lbl_name.text()} {w.lbl_status.text()}".lower()
            item.setHidden(bool(q and q not in hay))
        self._sync_empty_state()

    def _on_row_finished(self, file_path: Path, status: str):
        self._records = [r for r in self._records if r.get("path") != str(file_path)]
        self._records.insert(0, {"path": str(file_path), "status": status})
        self._save_records()

    def add_download(self, download: Any, file_path: Path):
        item = QListWidgetItem()
        row = DownloadRow(file_path, download=download, on_state_change=self._on_row_finished)
        item.setSizeHint(row.sizeHint())
        self.list_widget.insertItem(0, item)
        self.list_widget.setItemWidget(item, row)
        self._apply_filter(self.search.text() if hasattr(self, "search") else "")

    def clear_history(self):
        self._records.clear()
        self._save_records()
        self.list_widget.clear()
        self._sync_empty_state()
        if not self._incognito:
            my_key = _dl_key(self.storage_path)
            for sibling in list(_LIVE_DOWNLOAD_PAGES):
                if sibling is self or sibling._incognito or _dl_key(sibling.storage_path) != my_key:
                    continue
                sibling._records.clear()
                sibling.list_widget.clear()
                sibling._sync_empty_state()


class DownloadsDialog(QDialog):
    """Dialog wrapper kept for API compatibility; browser opens DownloadsPageWidget inside a tab."""

    def __init__(self, parent=None, storage_path: Path | None = None, incognito: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Загрузки — Aveor Browser")
        self.setMinimumSize(560, 420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.page_widget = DownloadsPageWidget(self, storage_path=storage_path, incognito=incognito)
        lay.addWidget(self.page_widget)
        self.storage_path = self.page_widget.storage_path
        self.list_widget = self.page_widget.list_widget
        self.empty_lbl = self.page_widget.empty_lbl

    @property
    def _records(self) -> list[dict[str, Any]]:
        return self.page_widget._records

    @_records.setter
    def _records(self, val: list[dict[str, Any]]):
        self.page_widget._records = val

    def _save_records(self):
        self.page_widget._save_records()

    def add_download(self, download: Any, file_path: Path):
        self.page_widget.add_download(download, file_path)

    def clear_history(self):
        self.page_widget.clear_history()
