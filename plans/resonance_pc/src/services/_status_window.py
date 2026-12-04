"""Validate the Windows pixels used by passive observation and recovery input."""
import win32api
import win32con
import win32gui

from ....aura_base.src.platform.windows.dpi import physical_pixel_context


def system_binding(session):
    if session is None:
        return None
    target = session.target
    target.ensure_valid()
    width, height = target.get_client_rect()[2:]
    return (target.binding.pid, target.hwnd, width, height), target.get_client_rect_screen()


def _overlaps(one, two):
    return one[0] < two[2] and two[0] < one[2] and one[1] < two[3] and two[1] < one[3]


@physical_pixel_context()
def roi_visible(identity, screen, region):
    _, hwnd, width, height = identity
    left, top, screen_width, screen_height = screen
    x, y, w, h = region
    box = (left + x * screen_width // width, top + y * screen_height // height,
           left + ((x + w) * screen_width + width - 1) // width,
           top + ((y + h) * screen_height + height - 1) // height)
    if not any(l <= box[0] and t <= box[1] and r >= box[2] and b >= box[3]
               for _, _, (l, t, r, b) in win32api.EnumDisplayMonitors()):
        return False
    higher = win32gui.GetWindow(hwnd, win32con.GW_HWNDPREV)
    while higher:
        if (win32gui.IsWindowVisible(higher) and not win32gui.IsIconic(higher)
                and _overlaps(box, win32gui.GetWindowRect(higher))):
            return False
        higher = win32gui.GetWindow(higher, win32con.GW_HWNDPREV)
    return True
