"""Composite deterministic clock hands into generated handless film plates."""
import math
from PIL import ImageDraw


def clock_camera(base_camera):
    """Wrap the video camera without mutating original source images."""
    def render(image, elapsed, duration, motion, size, config=None):
        clock = (config or {}).get('clock')
        if clock:
            camera_elapsed = elapsed
            image = image.copy()
            draw = ImageDraw.Draw(image)
            cx, cy = clock['center']
            radius = clock['radius']
            if clock.get('stop_after') is not None:
                elapsed = min(elapsed, clock['stop_after'])
            elapsed = math.floor(elapsed * 4) / 4
            seconds = clock['seconds'] + elapsed * clock.get('rate', 1)
            hour = seconds / 43200 * 2 * math.pi
            minute = seconds / 3600 * 2 * math.pi
            second = seconds / 60 * 2 * math.pi
            def hand(angle, length, width, color):
                sx, sy = math.sin(angle), -math.cos(angle)
                px, py = -sy, sx
                points = [(cx - sx * radius * .075, cy - sy * radius * .075),
                          (cx + px * width / 2, cy + py * width / 2),
                          (cx + sx * length, cy + sy * length),
                          (cx - px * width / 2, cy - py * width / 2)]
                shadow = [(x + 1.5, y + 2) for x, y in points]
                draw.polygon(shadow, fill=(101, 82, 57))
                draw.polygon(points, fill=color)
            hand(hour, radius * .58, radius * .050, (31, 29, 26))
            hand(minute, radius * .83, radius * .035, (28, 27, 25))
            if clock.get('second_hand', True):
                x = cx + math.sin(second) * radius * .89
                y = cy - math.cos(second) * radius * .89
                draw.line((cx, cy, x, y), fill=(74, 44, 30), width=2)
            r = radius * .022
            draw.ellipse((cx-r, cy-r, cx+r, cy+r), fill=(52, 44, 32))
            elapsed = camera_elapsed
        return base_camera(image, elapsed, duration, motion, size, config)
    return render
