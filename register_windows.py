"""Регистрирует Aveor как браузер в Windows (только для текущего пользователя).

python register_windows.py            - добавить
python register_windows.py --remove   - убрать
"""
import os
import sys
import winreg
from pathlib import Path

NAME = "Aveor Browser"
PROG_ID = "AveorHTML"
BASE = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    COMMAND = f'"{Path(sys.executable).resolve()}"'
else:
    PYTHONW = Path(sys.executable).with_name("pythonw.exe")
    PY_EXE = PYTHONW if PYTHONW.exists() else Path(sys.executable).resolve()
    COMMAND = f'"{PY_EXE}" "{BASE / "browser.py"}"'
CLIENT = rf"Software\Clients\StartMenuInternet\{NAME}"
CLASS = rf"Software\Classes\{PROG_ID}"


def put(key: str, value: str, name: str = "") -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)


def delete_tree(key: str) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            children = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except FileNotFoundError:
        return
    for child in children:
        delete_tree(rf"{key}\{child}")
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


def register() -> None:
    put(CLASS, f"{NAME} HTML")
    put(CLASS, "", "URL Protocol")
    put(rf"{CLASS}\shell\open\command", f'{COMMAND} --untrusted-args "%1"')

    put(CLIENT, NAME)
    put(rf"{CLIENT}\shell\open\command", COMMAND)
    caps = rf"{CLIENT}\Capabilities"
    put(caps, NAME, "ApplicationName")
    put(caps, "Браузер Aveor", "ApplicationDescription")
    for scheme in ("http", "https"):
        put(rf"{caps}\URLAssociations", PROG_ID, scheme)
    for ext in (".htm", ".html"):
        put(rf"{caps}\FileAssociations", PROG_ID, ext)
    put(r"Software\RegisteredApplications", caps, NAME)


def remove() -> None:
    delete_tree(CLASS)
    delete_tree(CLIENT)
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\RegisteredApplications", 0, winreg.KEY_SET_VALUE
        ) as k:
            winreg.DeleteValue(k, NAME)
    except FileNotFoundError:
        pass


if __name__ == "__main__":
    if "--remove" in sys.argv:
        remove()
        print("Убрано.")
    else:
        register()
        print("Готово. Теперь выбери Aveor в Параметрах -> Приложения по умолчанию.")
        os.startfile("ms-settings:defaultapps")
