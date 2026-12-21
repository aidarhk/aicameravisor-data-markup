from __future__ import annotations

import argparse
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

HELP = "F8: screenshot | drag: box | H: helmet | N: no helmet | U: undo | Enter: save | Esc: cancel"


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
        self.scale_x = self.width / self.display_width
        self.scale_y = self.height / self.display_height
        self.boxes: list[tuple[int, int, int, int, int]] = []
        self.start = None
        self.end = None
        self.dragging = False
        cv2.namedWindow(window, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(window, self.display_width, self.display_height)
        cv2.setMouseCallback(window, self.mouse)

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
        return (round(x1 * self.scale_x), round(y1 * self.scale_y),
                round(x2 * self.scale_x), round(y2 * self.scale_y))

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
        canvas = cv2.resize(self.image, (self.display_width, self.display_height))
        for x1, y1, x2, y2, class_id in self.boxes:
            color = (50, 200, 50) if class_id == 0 else (40, 40, 230)
            p1 = (round(x1 / self.scale_x), round(y1 / self.scale_y))
            p2 = (round(x2 / self.scale_x), round(y2 / self.scale_y))
            cv2.rectangle(canvas, p1, p2, color, 2)
            cv2.putText(canvas, "helmet" if class_id == 0 else "no_helmet",
                        (p1[0], max(18, p1[1] - 6)), cv2.FONT_HERSHEY_SIMPLEX,
                        0.6, color, 2, cv2.LINE_AA)
        box = self.current_box()
        if box:
            p1 = (round(box[0] / self.scale_x), round(box[1] / self.scale_y))
            p2 = (round(box[2] / self.scale_x), round(box[3] / self.scale_y))
            cv2.rectangle(canvas, p1, p2, (255, 190, 0), 2)
        cv2.imshow(self.window, canvas)

    def run(self) -> str:
        print("\\n" + HELP)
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
