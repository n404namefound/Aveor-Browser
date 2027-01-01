"""Информация о Chrome-расширениях и разбор манифеста .crx / .zip (MV3 не поддерживается в CEF)."""
import atexit
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from engine import CefWebView

_TEMP_EXTRACT_DIRS: list[Path] = []
_MAX_CRX_BYTES = 128 * 1024 * 1024
_MAX_MANIFEST_BYTES = 2 * 1024 * 1024


def _cleanup_temp_dirs():
    for d in list(_TEMP_EXTRACT_DIRS):
        shutil.rmtree(d, ignore_errors=True)
    _TEMP_EXTRACT_DIRS.clear()


atexit.register(_cleanup_temp_dirs)


def crx_to_zip(path: Path) -> Path:
    """.crx это zip с заголовком: проверяем заголовок CRX v2/v3 и извлекаем ZIP."""
    if not path.is_file():
        raise ValueError(f"Файл расширения не найден: {path}")
    size = path.stat().st_size
    if size > _MAX_CRX_BYTES:
        raise ValueError("Файл CRX превышает допустимый размер")
    data = path.read_bytes()
    if data[:4] != b"Cr24":
        return path
    if len(data) < 16:
        raise ValueError("Повреждённый CRX: слишком короткий заголовок")
    version = int.from_bytes(data[4:8], "little")
    if version == 3:
        hdr_len = int.from_bytes(data[8:12], "little")
        start = 12 + hdr_len
    elif version == 2:
        pub_len = int.from_bytes(data[8:12], "little")
        sig_len = int.from_bytes(data[12:16], "little")
        start = 16 + pub_len + sig_len
    else:
        raise ValueError(f"Неподдерживаемая версия CRX: {version}")
    if start >= len(data) or (len(data) - start) < 4:
        raise ValueError("Повреждённый CRX: некорректное смещение архива")
    payload = data[start:]
    if not payload.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        raise ValueError("Повреждённый CRX: отсутствует ZIP-сигнатура PK")
    tmp_dir = Path(tempfile.mkdtemp(prefix="aveor_ext_"))
    _TEMP_EXTRACT_DIRS.append(tmp_dir)
    out = tmp_dir / (path.stem + ".zip")
    out.write_bytes(payload)
    return out


def read_extension_manifest_permissions(source_path: Path) -> tuple[str, list[str], list[str]]:
    """Read (name, permissions, host_permissions) prioritizing root manifest.json."""
    manifest_data: dict = {}
    if source_path.is_dir():
        mf = source_path / "manifest.json"
        if mf.exists():
            raw = mf.read_bytes()
            if len(raw) > _MAX_MANIFEST_BYTES:
                raise ValueError("manifest.json превышает допустимый размер")
            manifest_data = json.loads(raw.decode("utf-8"))
    else:
        is_crx = source_path.suffix.lower() == ".crx"
        zip_path = crx_to_zip(source_path) if is_crx else source_path
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                candidates: list[tuple[int, bool, int, str, zipfile.ZipInfo]] = []
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    norm = info.filename.replace("\\", "/").lstrip("./")
                    parts = [p for p in norm.split("/") if p]
                    if not parts or ".." in parts:
                        continue
                    if parts[-1] == "manifest.json":
                        candidates.append((len(parts), norm != "manifest.json", len(norm), norm, info))
                if candidates:
                    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
                    chosen = candidates[0][4]
                    if chosen.file_size > _MAX_MANIFEST_BYTES:
                        raise ValueError("manifest.json превышает допустимый размер")
                    with zf.open(chosen, "r") as fp:
                        raw = fp.read(_MAX_MANIFEST_BYTES + 1)
                    if len(raw) > _MAX_MANIFEST_BYTES:
                        raise ValueError("manifest.json превышает допустимый размер")
                    manifest_data = json.loads(raw.decode("utf-8", errors="replace"))
        finally:
            if is_crx and zip_path != source_path and zip_path.parent.name.startswith("aveor_ext_"):
                shutil.rmtree(zip_path.parent, ignore_errors=True)
                if zip_path.parent in _TEMP_EXTRACT_DIRS:
                    _TEMP_EXTRACT_DIRS.remove(zip_path.parent)
    if not isinstance(manifest_data, dict):
        manifest_data = {}
    ext_name = str(manifest_data.get("name") or source_path.stem)
    perms = [str(p) for p in (manifest_data.get("permissions") or []) if isinstance(p, str)]
    hosts = [str(h) for h in (manifest_data.get("host_permissions") or []) if isinstance(h, str)]
    return ext_name, perms, hosts


def confirm_chrome_extension_install(parent, source_path: Path) -> bool:
    """Show manifest.json permissions and require explicit user confirmation."""
    try:
        ext_name, perms, hosts = read_extension_manifest_permissions(source_path)
    except Exception as exc:
        QMessageBox.warning(parent, "Ошибка расширения", f"Не удалось прочитать manifest.json:\n{exc}")
        return False
    lines = [f"Установить расширение «{ext_name}»?", ""]
    if perms:
        lines.append("Разрешения (permissions):")
        lines.extend(f"  • {p}" for p in perms)
    if hosts:
        lines.append("Доступ к сайтам (host_permissions):")
        lines.extend(f"  • {h}" for h in hosts)
    if not perms and not hosts:
        lines.append("Дополнительные разрешения в manifest.json не запрошены.")
    ans = QMessageBox.question(
        parent,
        "Установка расширения Chrome",
        "\n".join(lines),
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return ans == QMessageBox.StandardButton.Yes


def _safe_extensions(manager) -> tuple[list, bool]:
    """Return non-None extension infos cleanly."""
    if manager is None:
        return [], False
    try:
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
        self._popups: list[CefWebView] = []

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
            self._is_cef_unsupported = not hasattr(profile, "extensionManager")
            if self._is_cef_unsupported:
                self.status.setText(
                    "Расширения Chrome (MV3) недоступны в движке CEF — используйте встроенные и пользовательские JS-скрипты выше."
                )
            else:
                self.status.setText("Нужен PySide6 6.10 или новее (pip install --upgrade PySide6)")
            return
        self._is_cef_unsupported = False
        self.manager.installFinished.connect(self._installed)
        self.manager.uninstallFinished.connect(lambda _info: self._refresh())
        self._refresh()

    def _from_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Расширение", "", "Расширения (*.zip *.crx)")
        if path:
            src = Path(path)
            if not confirm_chrome_extension_install(self, src):
                return
            self.manager.installExtension(str(crx_to_zip(src)))

    def _from_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Папка с manifest.json")
        if path:
            if not confirm_chrome_extension_install(self, Path(path)):
                return
            self.manager.installExtension(path)

    def _installed(self, info):
        if info is not None and info.isInstalled():
            self.status.setText(f"Установлено: {info.name()}")
            ext_id = info.id()
            QTimer.singleShot(500, lambda eid=ext_id: self._enable(eid))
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
                "В текущей версии PySide6 список Chrome-расширений недоступен из-за ошибки биндингов. "
                "Используйте встроенные JS-расширения выше или обновите PySide6."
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
                target_url = QUrl(url)
                open_btn.clicked.connect(lambda _=False, u=target_url: self._popup(u))
                line.addWidget(open_btn)
            remove = QPushButton("Удалить")
            remove.setObjectName("DangerButton")
            remove.clicked.connect(lambda _=False, i=info: self.manager.uninstallExtension(i))
            line.addWidget(remove)
            self.rows.addWidget(row)

    def _popup(self, url: QUrl):
        view = CefWebView(self.window())
        if self.profile is not None:
            view.page().setProfile(self.profile)
        view.setWindowFlag(Qt.WindowType.Window)
        view.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        view.resize(380, 520)
        view.load(url)
        view.show()
        self._popups.append(view)
        view.destroyed.connect(lambda _=None, v=view: self._popups.remove(v) if v in self._popups else None)

    def set_lang(self, lang: str):
        is_en = (lang or "ru").lower().startswith("en")
        if getattr(self, "_is_cef_unsupported", False):
            self.status.setText(
                "Chrome MV3 extensions are unavailable in the CEF backend — use built-in or custom .js scripts above."
                if is_en
                else "Расширения Chrome (MV3) недоступны в движке CEF — используйте встроенные и пользовательские JS-скрипты выше."
            )
            return
        txt = self.status.text()
        if "PySide6" in txt:
            self.status.setText(
                "In this PySide6 build, Chrome extension listing is unavailable due to binding issues. "
                "Use the built-in JS extensions above or upgrade PySide6."
                if is_en
                else "В текущей версии PySide6 список Chrome-расширений недоступен из-за ошибки биндингов. "
                "Используйте встроенные JS-расширения выше или обновите PySide6."
            )
