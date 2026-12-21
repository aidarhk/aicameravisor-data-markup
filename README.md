# AiCameraVisor Data Markup

Отдельная Python-программа для сбора YOLO-датасета касок со скриншотов любых приложений, камер и удалённых рабочих столов. Репозиторий не связан с AiCameraVisor Core.

## Клавиши

- F8 — скриншот выбранного монитора из любой программы.
- Мышь — выделить прямоугольник вокруг человека.
- H — каска есть, класс 0 (helmet).
- N — каски нет, класс 1 (no_helmet).
- U — отменить последнюю рамку.
- Enter — сохранить скриншот и TXT-разметку.
- Esc — отменить текущий скриншот.

Можно разметить несколько человек на одном скриншоте.

## Установка Windows

Требуется Python 3.10+.

~~~powershell
git clone https://github.com/aidarhk/aicameravisor-data-markup.git
cd aicameravisor-data-markup
py -m venv .venv
.venv\\Scripts\\Activate.ps1
pip install -r requirements.txt
python app.py
~~~

По умолчанию снимается монитор №1. Для второго: `python app.py --monitor 2`.

## Формат

Файлы сохраняются локально в `output/dataset/helmet/images/` и `output/dataset/helmet/labels/`. У изображения и TXT одинаковое имя. Строка TXT имеет формат YOLO: `class_id x_center y_center width height`; координаты нормализованы в диапазон 0–1. Классы совпадают с обучением AiCameraVisor: `0=helmet`, `1=no_helmet`.

Чтобы объединить данные, скопируйте содержимое папок images и labels в одноимённые папки `output/dataset/helmet/` основного проекта. Прямоугольник выделяйте вокруг всего человека, как в существующем датасете. Не размечайте неоднозначные объекты и соблюдайте разрешения на запись/сбор изображений.
