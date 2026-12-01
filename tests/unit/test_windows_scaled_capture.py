from types import SimpleNamespace
import sys

import cv2
import numpy as np
import pytest
from PIL import Image

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.aura_base.src.platform.windows import capture_backends


class Window:
    hwnd = 11
    width, height = 20, 12
    left, top = -350, 97

    def __init__(self, scale):
        self.physical_width = round(self.width * scale)
        self.physical_height = round(self.height * scale)

    def ensure_valid(self):
        pass

    def get_client_rect(self):
        return 0, 0, self.width, self.height

    def get_client_rect_screen(self):
        return self.left, self.top, self.physical_width, self.physical_height

    def client_image(self):
        y, x = np.indices((self.physical_height, self.physical_width))
        return np.stack((x * 5, y * 7, x + y), axis=2).astype(np.uint8)


def assert_client_capture(backend, target):
    source = target.client_image()
    interpolation = cv2.INTER_AREA if target.physical_width >= target.width else cv2.INTER_LINEAR
    expected = cv2.resize(source, (target.width, target.height), interpolation=interpolation)
    full = backend.capture()
    assert full.window_rect == full.relative_rect == target.get_client_rect()
    np.testing.assert_array_equal(full.image, expected)
    roi = (11, 5, 9, 7)
    part = backend.capture(roi)
    assert part.relative_rect == roi
    np.testing.assert_array_equal(part.image, expected[5:12, 11:20])
    assert backend.get_pixel_color_at(19, 11) == tuple(expected[-1, -1])
    return expected


@pytest.mark.parametrize("scale", [2 / 3, 1, 1.25, 1.5, 1.75, 2])
@pytest.mark.parametrize("bordered", [False, True])
def test_wgc_crops_physical_frame_before_sampling_game_pixels(monkeypatch, scale, bordered):
    window = Window(scale)
    image = window.client_image()
    if bordered:
        image = np.pad(image, ((5, 2), (1, 3), (0, 0)), constant_values=255)
    bounds = (window.left - 1, window.top - 5, image.shape[1], image.shape[0])
    monkeypatch.setattr(capture_backends, "_get_dwm_extended_frame_bounds", lambda hwnd: bounds)
    session = SimpleNamespace(
        hwnd=window.hwnd, started=False, stream_id=1, start_if_needed=lambda: None,
        wait_for_fresh_frame=lambda *_: None, snapshot_full_frame=lambda: image,
        snapshot_stream_frame=lambda _: (image, 2, 3.0), close=lambda: None,
    )
    monkeypatch.setattr(capture_backends, "PersistentWgcSession", lambda **kwargs: session)
    backend = capture_backends.WindowsWgcCaptureBackend(window)
    expected = assert_client_capture(backend, window)
    np.testing.assert_array_equal(backend.capture_stream_frame()["capture"].image, expected)
    np.testing.assert_array_equal(backend.capture_diagnostic_once().image, expected)


def test_wgc_uses_the_matching_outer_bounds_and_rejects_a_stale_larger_frame(monkeypatch):
    window = Window(1.5)
    physical = window.client_image()
    image = np.pad(physical, ((10, 7), (8, 8), (0, 0)), constant_values=255)
    window.get_window_rect_screen = lambda: (window.left - 8, window.top - 10, image.shape[1], image.shape[0])
    dwm = (window.left - 1, window.top - 5, physical.shape[1] + 2, physical.shape[0] + 6)
    monkeypatch.setattr(capture_backends, "_get_dwm_extended_frame_bounds", lambda hwnd: dwm)
    monkeypatch.setattr(capture_backends, "PersistentWgcSession", lambda **kwargs: None)
    backend = capture_backends.WindowsWgcCaptureBackend(window)
    expected = cv2.resize(physical, (window.width, window.height), interpolation=cv2.INTER_AREA)
    np.testing.assert_array_equal(backend._crop_wgc_frame_to_client(image), expected)

    stale = np.pad(image, ((0, 8), (0, 12), (0, 0)))
    with pytest.raises(TargetRuntimeError) as failed:
        backend._crop_wgc_frame_to_client(stale)
    assert failed.value.code == "windows_capture_failed"


@pytest.mark.parametrize("scale", [2 / 3, 1, 1.25, 1.5, 1.75, 2])
@pytest.mark.parametrize("name", ["gdi", "dxgi"])
def test_desktop_capture_reads_the_physical_box_in_the_selected_output(monkeypatch, scale, name):
    window = Window(scale)
    physical = window.client_image()
    boxes = []

    def read_box(bbox):
        boxes.append(bbox)
        left, top, right, bottom = bbox
        x, y = window.left, window.top
        return physical[top - y : bottom - y, left - x : right - x]

    if name == "gdi":
        def grab(*, bbox, all_screens):
            assert all_screens
            return Image.fromarray(read_box(bbox))

        monkeypatch.setattr(capture_backends.ImageGrab, "grab", grab)
        backend = capture_backends.WindowsGdiCaptureBackend(window)
    else:
        # The selected output starts left of and above the primary display.
        origin = SimpleNamespace(left=-640, top=-100)

        def grab(*, region):
            left, top, right, bottom = region
            assert 0 <= left < right <= 640 and 0 <= top < bottom <= 480
            return read_box((origin.left + left, origin.top + top, origin.left + right, origin.top + bottom))

        camera = SimpleNamespace(_output=SimpleNamespace(desc=SimpleNamespace(DesktopCoordinates=origin)), grab=grab)
        monkeypatch.setitem(sys.modules, "test_scaled_dxcam", SimpleNamespace(create=lambda **_: camera))
        backend = capture_backends.WindowsDxgiCaptureBackend(window, {"module_name": "test_scaled_dxcam"})
    assert_client_capture(backend, window)
    full_box = (window.left, window.top, window.left + window.physical_width, window.top + window.physical_height)
    assert boxes[0] == full_box
    if scale == 1:
        assert boxes[-1] == (window.left + 19, window.top + 11, window.left + 20, window.top + 12)
    else:
        assert boxes == [full_box] * 3
