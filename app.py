from __future__ import annotations

import argparse
import json
import uuid
from datetime import datetime
from pathlib import Path
from threading import Event

import cv2
import mss
import numpy as np
from pynput import keyboard, mouse

ROOT = Path(__file__).resolve().parent
DATASET = ROOT / "output" / "dataset" / "helmet"
IMAGES = DATASET / "images"
LABELS = DATASET / "labels"

HELP = "F8: screenshot | drag: box | H: helmet | N: no helmet | U: undo | G: grid | wheel: zoom | Enter: save | Esc: cancel"


class Annotator:
    def __init__(self, image: np.ndarray, window: str):
        self.image = image
        self.window = window
        self.height, self.width = image.shape[:2]
        self.display_width = min(1500, self.width)
        self.display_height = max(1, round(self.height * self.display_width / self.width))
        if self.display_height > 850:
            self.display_height = 850
            self.display_width = max(1, round(self.width * self.display_height / self.height))
        self.boxes: list[tuple[int, int, int, int, int]] = []
        self.start = None
        self.end = None
        self.dragging = False
        self.zoom = 1.0
        self.center_x = self.width / 2
        self.center_y = self.height / 2
        self.settings_path = ROOT / "settings.json"
        try:
            settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            settings = {}
        self.grid_enabled = bool(settings.get("grid_enabled", True))
        cv2.namedWindow(window, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(window, self.display_width, self.display_height)
        cv2.setMouseCallback(window, self.mouse)

    def viewport(self):
        view_width = self.width / self.zoom
        view_height = self.height / self.zoom
        left = min(max(0.0, self.center_x - view_width / 2), max(0.0, self.width - view_width))
        top = min(max(0.0, self.center_y - view_height / 2), max(0.0, self.height - view_height))
        return left, top, view_width, view_height

    def to_image(self, x, y):
        left, top, view_width, view_height = self.viewport()
        ix = round(left + x * view_width / self.display_width)
        iy = round(top + y * view_height / self.display_height)
        return (max(0, min(self.width - 1, ix)), max(0, min(self.height - 1, iy)))

    def mouse(self, event, x, y, flags, _):
        if event == cv2.EVENT_LBUTTONDOWN:
            self.start = (x, y)
            self.end = (x, y)
            self.dragging = True
        elif event == cv2.EVENT_MOUSEMOVE and self.dragging:
            self.end = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and self.dragging:
            self.end = (x, y)
            self.dragging = False
        elif event == cv2.EVENT_MOUSEWHEEL:
            # OpenCV exposes the wheel delta in the high 16 bits of flags
            # on Windows; cv2.getMouseWheelDelta is not available in all builds.
            delta = (flags >> 16) & 0xFFFF
            if delta >= 0x8000:
                delta -= 0x10000
            if delta:
                before = self.to_image(x, y)
                self.zoom = min(8.0, max(1.0, self.zoom * (1.25 if delta > 0 else 0.8)))
                view_width = self.width / self.zoom
                view_height = self.height / self.zoom
                self.center_x = before[0] - (x / self.display_width - 0.5) * view_width
                self.center_y = before[1] - (y / self.display_height - 0.5) * view_height
                self.center_x = min(max(self.center_x, view_width / 2), self.width - view_width / 2)
                self.center_y = min(max(self.center_y, view_height / 2), self.height - view_height / 2)

    def save_settings(self):
        try:
            self.settings_path.write_text(
                json.dumps({"grid_enabled": self.grid_enabled}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"Не удалось сохранить настройки сетки: {exc}")

    def current_box(self):
        if self.start is None or self.end is None:
            return None
        x1, x2 = sorted((self.start[0], self.end[0]))
        y1, y2 = sorted((self.start[1], self.end[1]))
        x1 = max(0, min(self.display_width - 1, x1))
        x2 = max(0, min(self.display_width - 1, x2))
        y1 = max(0, min(self.display_height - 1, y1))
        y2 = max(0, min(self.display_height - 1, y2))
        if x2 - x1 < 3 or y2 - y1 < 3:
            return None
        ix1, iy1 = self.to_image(x1, y1)
        ix2, iy2 = self.to_image(x2, y2)
        return (min(ix1, ix2), min(iy1, iy2), max(ix1, ix2), max(iy1, iy2))

    def add_box(self, class_id: int):
        box = self.current_box()
        if box is None:
            print("Сначала выделите прямоугольник мышью.")
            return
        self.boxes.append((*box, class_id))
        self.start = self.end = None
        print(f"Добавлена разметка: {'helmet' if class_id == 0 else 'no_helmet'}; всего: {len(self.boxes)}")

    def undo(self):
        if self.boxes:
            self.boxes.pop()
            print(f"Последняя рамка отменена. Осталось: {len(self.boxes)}")

    def render(self):
        left, top, view_width, view_height = self.viewport()
        x1, y1 = round(left), round(top)
        x2, y2 = min(self.width, round(left + view_width)), min(self.height, round(top + view_height))
        visible = self.image[y1:y2, x1:x2]
        canvas = cv2.resize(visible, (self.display_width, self.display_height))

        if self.grid_enabled:
            step = 50
            for gx in range(step, self.display_width, step):
                cv2.line(canvas, (gx, 0), (gx, self.display_height), (150, 150, 150), 1, cv2.LINE_AA)
            for gy in range(step, self.display_height, step):
                cv2.line(canvas, (0, gy), (self.display_width, gy), (150, 150, 150), 1, cv2.LINE_AA)

        def to_screen(ix, iy):
            sx = round((ix - left) * self.display_width / view_width)
            sy = round((iy - top) * self.display_height / view_height)
            return (sx, sy)

        for bx1, by1, bx2, by2, class_id in self.boxes:
            p1, p2 = to_screen(bx1, by1), to_screen(bx2, by2)
            if p2[0] < 0 or p2[1] < 0 or p1[0] >= self.display_width or p1[1] >= self.display_height:
                continue
            color = (50, 200, 50) if class_id == 0 else (40, 40, 230)
            cv2.rectangle(canvas, p1, p2, color, 2)
            cv2.putText(canvas, "helmet" if class_id == 0 else "no_helmet",
                        (p1[0], max(18, p1[1] - 6)), cv2.FONT_HERSHEY_SIMPLEX,
                        0.6, color, 2, cv2.LINE_AA)
        box = self.current_box()
        if box:
            cv2.rectangle(canvas, to_screen(box[0], box[1]), to_screen(box[2], box[3]),
                          (255, 190, 0), 2)
        status = f"Zoom: {self.zoom:.2f}x | Grid: {'ON' if self.grid_enabled else 'OFF'}"
        cv2.putText(canvas, status, (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65,
                    (255, 255, 255), 2, cv2.LINE_AA)
        cv2.imshow(self.window, canvas)

    def run(self) -> str:
        print("\\n" + HELP)
        print("Колесо мыши — приближение/отдаление; G — сетка вкл/выкл; + / - — масштаб; 0 — сброс масштаба.")
        print("Выделите объект мышью, затем нажмите H или N. Можно отметить несколько объектов.")
        while True:
            self.render()
            key = cv2.waitKey(20) & 0xFF
            if key in (ord("h"), ord("H")):
                self.add_box(0)
            elif key in (ord("n"), ord("N")):
                self.add_box(1)
            elif key in (ord("u"), ord("U"), 26):
                self.undo()
            elif key in (ord("g"), ord("G")):
                self.grid_enabled = not self.grid_enabled
                self.save_settings()
                print(f"Сетка: {'включена' if self.grid_enabled else 'выключена'}")
            elif key in (ord("+"), ord("="), ord("]")):
                self.zoom = min(8.0, self.zoom * 1.25)
            elif key in (ord("-"), ord("_"), ord("[")):
                self.zoom = max(1.0, self.zoom / 1.25)
            elif key == ord("0"):
                self.zoom = 1.0
                self.center_x, self.center_y = self.width / 2, self.height / 2
            elif key in (13, 10):
                return "save"
            elif key == 27:
                return "cancel"



def capture_monitor(monitor_index: int) -> np.ndarray:
    with mss.mss() as sct:
        if monitor_index == 0:
            # Auto-select the physical display currently containing the mouse pointer.
            px, py = mouse.Controller().position
            candidates = sct.monitors[1:]
            selected = next((i for i, mon in enumerate(candidates, start=1)
                             if mon["left"] <= px < mon["left"] + mon["width"]
                             and mon["top"] <= py < mon["top"] + mon["height"]), 1)
        else:
            selected = monitor_index
        if selected < 1 or selected >= len(sct.monitors):
            raise ValueError(f"Монитор {selected} не найден. Доступно: {len(sct.monitors)-1}")
        shot = np.asarray(sct.grab(sct.monitors[selected]))
        return cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)



def select_crop(image: np.ndarray) -> np.ndarray | None:
    """Let the user crop the screenshot before drawing object annotations."""
    height, width = image.shape[:2]
    display_width = min(1500, width)
    display_height = max(1, round(height * display_width / width))
    if display_height > 850:
        display_height = 850
        display_width = max(1, round(width * display_height / height))
    scale_x, scale_y = width / display_width, height / display_height
    start = None
    end = None
    dragging = False
    window = "AiCameraVisor — обрезка скриншота"

    def on_mouse(event, x, y, flags, _):
        nonlocal start, end, dragging
        if event == cv2.EVENT_LBUTTONDOWN:
            start = end = (x, y)
            dragging = True
        elif event == cv2.EVENT_MOUSEMOVE and dragging:
            end = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and dragging:
            end = (x, y)
            dragging = False

    cv2.namedWindow(window, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(window, display_width, display_height)
    cv2.setMouseCallback(window, on_mouse)
    print("Обрезка: выделите область мышью и нажмите Enter. Enter без выделения — весь экран; Esc — отмена.")
    try:
        while True:
            canvas = cv2.resize(image, (display_width, display_height))
            if start is not None and end is not None:
                cv2.rectangle(canvas, start, end, (0, 180, 255), 2)
            cv2.imshow(window, canvas)
            key = cv2.waitKey(20) & 0xFF
            if key in (13, 10):
                if start is None or end is None:
                    return image
                x1, x2 = sorted((start[0], end[0]))
                y1, y2 = sorted((start[1], end[1]))
                x1 = max(0, min(width, round(x1 * scale_x)))
                x2 = max(0, min(width, round(x2 * scale_x)))
                y1 = max(0, min(height, round(y1 * scale_y)))
                y2 = max(0, min(height, round(y2 * scale_y)))
                if x2 - x1 < 5 or y2 - y1 < 5:
                    print("Область слишком маленькая. Выделите область ещё раз.")
                    start = end = None
                    continue
                return image[y1:y2, x1:x2].copy()
            if key == 27:
                return None
    finally:
        cv2.destroyWindow(window)


def save_annotation(image: np.ndarray, boxes: list[tuple[int, int, int, int, int]]) -> Path:
    if not boxes:
        raise ValueError("Нет размеченных прямоугольников — скриншот не сохранён.")
    IMAGES.mkdir(parents=True, exist_ok=True)
    LABELS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    stem = f"screen_{stamp}_{uuid.uuid4().hex[:6]}"
    image_path = IMAGES / f"{stem}.jpg"
    label_path = LABELS / f"{stem}.txt"
    if not cv2.imwrite(str(image_path), image, [cv2.IMWRITE_JPEG_QUALITY, 95]):
        raise OSError(f"Не удалось сохранить изображение: {image_path}")
    height, width = image.shape[:2]
    lines = []
    for x1, y1, x2, y2, class_id in boxes:
        x1, x2 = sorted((max(0, min(width, x1)), max(0, min(width, x2))))
        y1, y2 = sorted((max(0, min(height, y1)), max(0, min(height, y2))))
        bw, bh = x2 - x1, y2 - y1
        if bw <= 0 or bh <= 0:
            continue
        xc, yc = (x1 + x2) / 2 / width, (y1 + y2) / 2 / height
        lines.append(f"{class_id} {xc:.6f} {yc:.6f} {bw / width:.6f} {bh / height:.6f}")
    label_path.write_text("\\n".join(lines) + "\\n", encoding="utf-8")
    return image_path


def main():
    parser = argparse.ArgumentParser(description="Глобальный скриншотер и YOLO-разметчик касок")
    parser.add_argument("--monitor", type=int, default=0, help="0 — автоматически по положению курсора; 1, 2... — конкретный монитор")
    args = parser.parse_args()
    screenshot_requested = Event()

    def on_press(key):
        if key == keyboard.Key.f8:
            screenshot_requested.set()

    listener = keyboard.Listener(on_press=on_press)
    listener.start()
    print("AiCameraVisor Data Markup запущен.")
    print(f"Сохранение: {DATASET}")
    print("Нажмите F8 в любой программе: будет снят монитор под курсором и откроется разметка.")
    try:
        while True:
            if not screenshot_requested.wait(0.2):
                continue
            screenshot_requested.clear()
            try:
                screenshot = capture_monitor(args.monitor)
                frame = select_crop(screenshot)
                if frame is None:
                    print("Скриншот отменён.")
                    continue
                window = "AiCameraVisor — разметка касок"
                annotator = Annotator(frame, window)
                result = annotator.run()
                cv2.destroyWindow(window)
                if result == "save":
                    path = save_annotation(frame, annotator.boxes)
                    print(f"Сохранено: {path} | объектов: {len(annotator.boxes)}")
                else:
                    print("Разметка отменена, файл не сохранён.")
            except Exception as exc:
                print(f"Ошибка: {type(exc).__name__}: {exc}")
    except KeyboardInterrupt:
        print("\\nЗавершение работы.")
    finally:
        listener.stop()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
