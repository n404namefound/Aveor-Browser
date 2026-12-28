"""Расширения Chrome (только Manifest V3) через встроенный менеджер Qt 6.10+."""
import atexit
import shutil
import tempfile
import warnings
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

_TEMP_EXTRACT_DIRS: list[Path] = []


def _cleanup_temp_dirs():
    for d in list(_TEMP_EXTRACT_DIRS):
        shutil.rmtree(d, ignore_errors=True)
    _TEMP_EXTRACT_DIRS.clear()


atexit.register(_cleanup_temp_dirs)


def crx_to_zip(path: Path) -> Path:
    """.crx это zip с заголовком: отрезаем заголовок и пишем во временный zip."""
    data = path.read_bytes()
    if data[:4] != b"Cr24":
        return path
    version = int.from_bytes(data[4:8], "little")
    if version == 3:
        start = 12 + int.from_bytes(data[8:12], "little")
    else:
        start = 16 + int.from_bytes(data[8:12], "little") + int.from_bytes(data[12:16], "little")
    tmp_dir = Path(tempfile.mkdtemp(prefix="aveor_ext_"))
    _TEMP_EXTRACT_DIRS.append(tmp_dir)
    out = tmp_dir / (path.stem + ".zip")
    out.write_bytes(data[start:])
    return out


def _safe_extensions(manager) -> tuple[list, bool]:
    """Return non-None extension infos plus flag indicating broken PySide6 bindings."""
    if manager is None:
        return [], False
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message=r".*SbkConverter::copyToPython is null.*QWebEngineExtensionInfo.*",
                category=RuntimeWarning,
            )
            raw = manager.extensions()
    except Exception:
        return [], True
    valid = [info for info in raw if info is not None]
    return valid, len(valid) < len(raw)


def enable_extensions(profile) -> None:
    """Qt не запоминает включённость, поэтому включаем при каждом запуске."""
    get = getattr(profile, "extensionManager", None)
    if get is None:
        return
    manager = get()
    infos, _ = _safe_extensions(manager)
    for info in infos:
        if info.isInstalled() and not info.isEnabled():
            manager.setExtensionEnabled(info, True)


class ChromeExtensionsCard(QFrame):
    def __init__(self, profile, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.profile = profile
        self.manager = getattr(profile, "extensionManager", lambda: None)()
        self._popups: list[QWebEngineView] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr = QLabel("Расширения Chrome (Manifest V3)")
        hdr.setObjectName("SectionTitle")
        lay.addWidget(hdr)

        self.status = QLabel()
        self.status.setObjectName("MutedText")
        self.status.setWordWrap(True)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(6)
        lay.addLayout(self.rows)

        buttons = QHBoxLayout()
        for text, slot in (("Из файла .zip / .crx…", self._from_file), ("Из папки…", self._from_folder)):
            btn = QPushButton(text)
            btn.setObjectName("TonalButton")
            btn.clicked.connect(slot)
            btn.setEnabled(self.manager is not None and not profile.isOffTheRecord())
            buttons.addWidget(btn)
        buttons.addStretch(1)
        lay.addLayout(buttons)
        lay.addWidget(self.status)

        if self.manager is None:
            self.status.setText("Нужен PySide6 6.10 или новее: запусти update.bat")
            return
        self.manager.installFinished.connect(self._installed)
        self.manager.uninstallFinished.connect(lambda _info: self._refresh())
        self._refresh()

    def _from_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Расширение", "", "Расширения (*.zip *.crx)")
        if path:
            self.manager.installExtension(str(crx_to_zip(Path(path))))

    def _from_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Папка с manifest.json")
        if path:
            self.manager.installExtension(path)

    def _installed(self, info):
        if info is not None and info.isInstalled():
            self.status.setText(f"Установлено: {info.name()}")
            QTimer.singleShot(500, lambda ext_id=info.id(): self._enable(ext_id))
        else:
            err = info.error() if info is not None else "ошибка установки"
            self.status.setText(f"Не получилось: {err}")
        self._refresh()

    def _enable(self, ext_id: str):
        infos, _ = _safe_extensions(self.manager)
        for info in infos:
            if info.id() == ext_id:
                self.manager.setExtensionEnabled(info, True)
        self._refresh()

    def _refresh(self):
        while self.rows.count():
            widget = self.rows.takeAt(0).widget()
            if widget:
                widget.deleteLater()
        infos, broken_bindings = _safe_extensions(self.manager)
        installed = [info for info in infos if info.isInstalled()]
        if broken_bindings and not installed:
            self.status.setText(
                "В текущей версии PySide6 (6.10.2) список Chrome-расширений недоступен из-за ошибки биндингов. "
                "Используйте встроенные JS-расширения выше или обновите PySide6 через update.bat."
            )
            return
        for info in installed:
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(QLabel(info.name()), 1)
            url = info.actionPopupUrl()
            if not url.isEmpty():
                open_btn = QPushButton("Открыть")
                open_btn.setObjectName("EssentialTile")
                open_btn.clicked.connect(lambda _=False, u=QUrl(url): self._popup(u))
                line.addWidget(open_btn)
            remove = QPushButton("Удалить")
            remove.setObjectName("DangerButton")
            remove.clicked.connect(lambda _=False, i=info: self.manager.uninstallExtension(i))
            line.addWidget(remove)
            self.rows.addWidget(row)

    def _popup(self, url: QUrl):
        view = QWebEngineView(self.window())
        view.setPage(QWebEnginePage(self.profile, view))
        view.setWindowFlag(Qt.WindowType.Window)
        view.resize(380, 520)
        view.load(url)
        view.show()
        self._popups.append(view)

    def set_lang(self, lang: str):
        is_en = (lang or "ru").lower().startswith("en")
        txt = self.status.text()
        if "PySide6" in txt:
            self.status.setText(
                "In this PySide6 (6.10.2) build, Chrome extension listing is unavailable due to binding issues. "
                "Use the built-in JS extensions above or update PySide6 via update.bat."
                if is_en
                else "В текущей версии PySide6 (6.10.2) список Chrome-расширений недоступен из-за ошибки биндингов. "
                "Используйте встроенные JS-расширения выше или обновите PySide6 через update.bat."
            )
