[English](README.md) | Русский

# ReadErasmus

[![Лицензия: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Платформа: Windows](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-lightgrey.svg)](#установка-windows)
[![Языки: 15](https://img.shields.io/badge/UI%20languages-15%20(incl.%20RTL)-success.svg)](#локализация)

**ReadErasmus** — открытое настольное приложение для Windows для чтения документов, управления локальной библиотекой книг и автономного OCR-распознавания сканов на базе Python и PySide6 (Qt).

---

## Возможности (v1.2.0)

- **Библиотека и читалка для всех основных форматов:** Поддержка `FB2`, `EPUB`, `PDF`, `DJVU`, `MOBI`, `DOCX`, `RTF`, `TXT`, `CBZ` и `CBR` с автоматическим извлечением обложек, редактированием метаданных, учётом прогресса чтения, коллекциями, тегами и автосканируемыми папками.
- **Цитаты и закладки:** Цветовые выделения, заметки и закладки по всей библиотеке.
- **Автономная OCR-студия и редактор страниц:** Встроенная предобработка изображений и распознавание Tesseract OCR (`eng` + `rus` из `tesseract-ocr/tessdata_best`), выравнивание страниц, встраивание текстового слоя и умное определение оглавления.
- **Создание DjVu и конвертация документов:** Объединение, переупорядочивание, конвертация и экспорт сканированных страниц или изображений в `.djvu` или `.pdf` с помощью встроенного набора DjVuLibre.
- **Обычный и портативный режимы Windows:** Установщик `ReadErasmus_Setup.exe` (меню «Пуск», ярлык на рабочем столе, ассоциации файлов и корректный деинсталлятор в «Приложениях и возможностях») либо портативная сборка `ReadErasmus_Portable.zip` с хранением `data/` рядом с `ReadErasmus.exe`.
- **15 языков интерфейса и поддержка RTL:** Полная локализация (`ru`, `en`, `zh`, `es`, `fr`, `de`, `pt`, `it`, `ja`, `ko`, `ar` RTL, `hi`, `tr`, `uk`, `pl`) в основном приложении, графическом установщике и деинсталляторе.
- **Окно «О программе и лицензия»:** Встроенный просмотр версии, текста лицензии GNU GPL v3.0 и уведомлений о сторонних компонентах.

---

## Установка (Windows)

Скачайте последний релиз со страницы [GitHub Releases](https://github.com/Anima-ex-Machina0/ReadErasmus/releases):

- **`ReadErasmus_Setup.exe`** — графический установщик с выбором режима установки: стандартная установка в систему (ярлыки, ассоциации форматов, деинсталляция через Windows) или распаковка портативной версии.
- **`ReadErasmus_Portable.zip`** — автономный портативный архив. Распакуйте в любую папку и запустите `ReadErasmus.exe` (не удаляйте маркер `portable.mode` рядом с exe-файлом).

### Проверка контрольных сумм SHA-256

Сверьте скачанные файлы с `SHA256SUMS.txt` в PowerShell:

```powershell
Get-FileHash .\ReadErasmus_Setup.exe -Algorithm SHA256
Get-FileHash .\ReadErasmus_Portable.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

---

## Запуск из исходного кода

### Требования

- Windows 10/11 (64-bit)
- Python 3.11 или 3.12

### Настройка окружения

```powershell
git clone https://github.com/Anima-ex-Machina0/ReadErasmus.git
cd ReadErasmus

python -m venv .venv
.venv\Scripts\activate

pip install -r requirements.txt
python packaging\fetch_tessdata.py
```

Запуск программы:

```powershell
python main.py
```

Также после настройки `.venv` и загрузки OCR-моделей можно запускать [`launch.bat`](launch.bat).

---

## Сборка исполняемых файлов для Windows

Установите зависимости сборки (`pyinstaller`, `PyYAML`), загрузите/проверьте OCR-модели и запустите сборщик:

```powershell
pip install -r requirements-dev.txt
python packaging\fetch_tessdata.py
python packaging\fetch_tessdata.py --check
python packaging\build_release.py
```

Либо запустите [`build_exe.bat`](build_exe.bat). Готовые файлы будут сохранены в папке `release/`:

- `release/ReadErasmus_Setup.exe`
- `release/ReadErasmus_Portable.zip`
- `release/ReadErasmus_Portable/`
- `release/SHA256SUMS.txt`

---

## Локализация

Файлы переводов находятся в [`app/locales/`](app/locales) и проверяются утилитой [`packaging/i18n_tool.py`](packaging/i18n_tool.py):

```powershell
python packaging\i18n_tool.py --extract --audit --verify
```

Все 15 языковых каталогов (`ru`, `en`, `zh`, `es`, `fr`, `de`, `pt`, `it`, `ja`, `ko`, `ar`, `hi`, `tr`, `uk`, `pl`) проверяются в CI на полноту ключей, совпадение плейсхолдеров и отсутствие непереведённых строк. Подробности см. в [`CONTRIBUTING.md`](CONTRIBUTING.md).

---

## Лицензия и сторонние компоненты

Авторские права (C) 2026 **Anima ex Machina**.

ReadErasmus является свободным программным обеспечением: вы можете распространять и/или изменять его на условиях **GNU General Public License** версии 3 или (по вашему выбору) любой более поздней версии (`GPL-3.0-or-later`). Полный текст приведён в файле [`LICENSE`](LICENSE).

### Уведомление о сторонних компонентах и PyMuPDF (AGPL-3.0)

- Полный перечень лицензий и источников библиотек Python, встроенных бинарных утилит DjVuLibre (`app/bin/djvu/`) и моделей Tesseract OCR (`app/bin/tessdata/`) приведён в [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- ReadErasmus использует библиотеку **PyMuPDF** (`fitz`) компании Artifex Software, распространяемую по лицензии **GNU Affero General Public License v3.0 (`AGPL-3.0-only`)**. Согласно **разделу 13** GPL-3.0 и AGPL-3.0, объединение кода ReadErasmus (`GPL-3.0-or-later`) и PyMuPDF разрешено; при модификации и сетевом развёртывании объединённой работы с удалённым взаимодействием пользователей действуют требования раздела 13 AGPL-3.0 о предоставлении исходного кода.
