"""Windows acceptance test for *in-motion* paint, using no account / input desktop.

    python -B tests/run_windows_isolated.py test_usage_motion_pixels.py

GDI client pixels are observable while Tk is busy, unlike an after-update
snapshot. They do NOT measure DWM present times or physical monitor FPS.
No screen capture, actual cursor movement, PrintWindow or forced redraw is
used during the motion phase. Only synthetic sessions are constructed.
"""
import ctypes as C
from binascii import crc32
from collections import Counter, defaultdict
from ctypes import wintypes as W
import os
import sys
import threading
import time
import tkinter as tk
import unittest

from ccc.cards_ui import build, group_sessions


def _fn(dll, name, result, *inputs):
    func = getattr(C.WinDLL(dll, use_last_error=True), name)
    func.restype, func.argtypes = result, inputs
    return func


def _required(value):
    if not value:
        raise C.WinError(C.get_last_error())
    return value


class _BitmapInfo(C.Structure):
    _fields_ = [
        ("size", W.DWORD), ("width", W.LONG), ("height", W.LONG),
        ("planes", W.WORD), ("bits", W.WORD), ("compression", W.DWORD),
        ("size_image", W.DWORD), ("x", W.LONG), ("y", W.LONG),
        ("used", W.DWORD), ("important", W.DWORD),
    ]


class _ClientRaster:
    """Each thread creates, uses and releases its own GDI resources."""
    def __init__(self, hwnd, x, y, width, height):
        self.hwnd, self.x, self.y = hwnd, x, y
        self.width, self.height = width, height
        self.get = _fn("user32", "GetDCEx", W.HDC, W.HWND, W.HRGN, W.DWORD)
        self.release = _fn("user32", "ReleaseDC", C.c_int, W.HWND, W.HDC)
        self.select = _fn("gdi32", "SelectObject", W.HANDLE, W.HDC, W.HANDLE)
        self.delete_dc = _fn("gdi32", "DeleteDC", W.BOOL, W.HDC)
        self.delete = _fn("gdi32", "DeleteObject", W.BOOL, W.HANDLE)
        self.blit = _fn("gdi32", "BitBlt", W.BOOL, W.HDC, C.c_int, C.c_int,
                        C.c_int, C.c_int, W.HDC, C.c_int, C.c_int, W.DWORD)
        self.flush = _fn("gdi32", "GdiFlush", W.BOOL)
        dc = _required(self.get(hwnd, None, 2))  # DCX_CACHE, includes child pixels
        self.mem = self.bitmap = self.old = None
        try:
            self.buf = C.c_void_p()
            self.mem = _required(_fn("gdi32", "CreateCompatibleDC", W.HDC, W.HDC)(dc))
            info = _BitmapInfo(C.sizeof(_BitmapInfo), width, -height, 1, 32)
            self.bitmap = _required(_fn(
                "gdi32", "CreateDIBSection", W.HBITMAP, W.HDC, C.POINTER(_BitmapInfo),
                W.UINT, C.POINTER(C.c_void_p), W.HANDLE, W.DWORD
            )(dc, C.byref(info), 0, C.byref(self.buf), None, 0))
            self.old = _required(self.select(self.mem, self.bitmap))
        except BaseException:
            self.close()
            raise
        finally:
            self.release(hwnd, dc)

    def read(self):
        dc = _required(self.get(self.hwnd, None, 2))
        try:
            _required(self.blit(self.mem, 0, 0, self.width, self.height,
                                dc, self.x, self.y, 0xCC0020))   # SRCCOPY
            self.flush()
        finally:
            self.release(self.hwnd, dc)
        stride = self.width * 4
        mem = memoryview(C.string_at(self.buf, stride * self.height))
        # X (padding byte of BGRX) is undefined. Hash BGR only, not alpha.
        return tuple(
            crc32(r[0::4].tobytes(), crc32(r[1::4].tobytes(), crc32(r[2::4].tobytes())))
            for r in (mem[i:i + stride] for i in range(0, len(mem), stride))
        )

    def close(self):
        if self.old:
            self.select(self.mem, self.old)
        if self.bitmap:
            self.delete(self.bitmap)
        if self.mem:
            self.delete_dc(self.mem)
        self.old = self.bitmap = self.mem = None


class _Reference:
    def __init__(self):
        self.doc = {}
        self.index = defaultdict(list)
        self.overlaps = 0

    def add(self, pos, frame):
        for j, signature in enumerate(frame, pos):
            if j in self.doc:
                self.overlaps += 1
                if self.doc[j] != signature:
                    raise AssertionError(f"Unstable static reference at document row {j}")
            self.doc[j] = signature

    def finish(self):
        for j, signature in self.doc.items():
            self.index[signature].append(j)

    def difference(self, frame):
        # A complete old frame is as acceptable as a complete new frame.
        # Look for an offset that explains THE ENTIRE frame, not the current
        # scroll variable (which can legitimately be ahead of the paint).
        votes = Counter()
        for y in range(0, len(frame), 5):
            matches = self.index.get(frame[y], ())
            if 0 < len(matches) <= 55:    # text/decoration, not a solid fill
                votes.update(pos - y for pos in matches)
        return min((sum(self.doc.get(pos+y) != v for y, v in enumerate(frame))
                    / len(frame) for pos, _ in votes.most_common(22)), default=1.0)


@unittest.skipUnless(sys.platform == "win32" and os.getenv("CCC_ISOLATED_UI") == "1",
                     "requires the explicit private Windows desktop runner")
class InMotionUsagePaint(unittest.TestCase):
    def test_fast_wheel_reversal_and_thumb_drag_remain_one_coherent_frame(self):
        from run_windows_isolated import assert_isolated
        assert_isolated(os.environ.get("CCC_TEST_DESKTOP", ""))

        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.geometry("1024x700+16+15")
        page = build(root, None).__self__  # same entry point used by the application
        page._show_load_state("ready")
        page.daily_series = [
            {"day": f"2026-12-{i:02d}", "models": {"Test": 7009100+i}, "total": 7009100+i}
            for i in range(1, 24)
        ]
        page._prepare_daily_series()
        page._draw_daily()
        page.rows = [
            dict(turn=f"qa-{i}-{j}", thread_id=f"session{i}", title=f"QA session {i}",
                 role="test", model=f"test-{j%4}", ts=1780000000+j, duration_ms=j*88,
                 first_ms=j*4, input=2001+j*194, cached=483+j*27, output=222+j*11,
                 reasoning=33, total=2223+j*205)
            for i in range(5) for j in range(16)
        ]
        sessions = group_sessions(page.rows, {})
        page.open_details.update((sessions[1]["key"], sessions[3]["key"]))
        for s in sessions:
            page._card(s)
        root.update()
        canvas, port = page.scroll, page.form_view
        bar = port.bar
        total, height = port.height, canvas.winfo_height()
        end = total - height
        self.assertGreater(end, 1800)
        # Select a strip of text, not the scrollbar or an unrelated app. A
        # bounded width reduces observer overhead; x=32 is interior to cards.
        bounds = canvas.winfo_id(), 32, 18, min(canvas.winfo_width()-100, 440), min(height-50, 430)
        self.assertGreater(bounds[3], 240)
        self.assertGreater(bounds[4], 135)
        client = _ClientRaster(*bounds)
        self.addCleanup(client.close)

        def settle(pos):
            root.tk.call(bar.cget("command"), "moveto", pos / total)
            root.update()
            time.sleep(.02)
            root.update()
            return int(round(canvas.canvasy(0)))

        ref = _Reference()
        step = min(220, bounds[4] // 2)
        for y in list(range(0, end, step)) + [end]:
            top = settle(y)
            ref.add(top + bounds[2], client.read())
        ref.finish()
        self.assertGreater(len(ref.index), 40, "Blank/occluded GDI data cannot pass")
        self.assertGreater(ref.overlaps, bounds[4])
        static = []
        for ratio in (0, .13, .36, .67, .87):
            settle(round(end*ratio))
            frame = client.read()
            static.append(frame)
            self.assertLess(ref.difference(frame), .02, "Settled positive control failed")
        i, j = bounds[4] // 3, 2 * bounds[4] // 3
        patched = static[0][:i] + static[3][i:j] + static[0][j:]
        self.assertGreater(ref.difference(patched), .10, "Torn-strip negative control missed")

        settle(round(end * .54))
        stopped, ready = threading.Event(), threading.Event()
        phase, samples, offsets, errors = ["idle"], [], defaultdict(set), []

        def sample():
            try:
                dc = _ClientRaster(*bounds)
                try:
                    ready.set()
                    while not stopped.is_set():
                        name = phase[0]
                        frame = dc.read()  # off UI thread; never calls Tk
                        samples.append((name, frame))
                        stopped.wait(.003)
                finally:
                    dc.close()
            except BaseException as exc:
                errors.append(repr(exc))
                ready.set()

        worker = threading.Thread(target=sample, daemon=True)
        worker.start()
        x, bh = max(1, bar.winfo_width() // 2), bar.winfo_height()

        def drive(i):
            try:
                if i < 100:
                    phase[0] = "down" if i < 50 else "reverse"
                    canvas.event_generate("<MouseWheel>", delta=-120 if i < 50 else 120, x=80, y=70)
                elif i == 100:
                    phase[0] = "drag"
                    ys = [y for y in range(bh) if any(part in bar.identify(x,y).lower()
                                                       for part in ("thumb","slider"))]
                    if not ys:
                        raise AssertionError("Native thumb cannot be located")
                    bar.event_generate("<ButtonPress-1>", x=x, y=(ys[0]+ys[-1])//2)
                elif i < 201:
                    k = (i-101) % 50
                    y = bh * (.09 + .75 * (k/49 if i < 151 else 1-k/49))
                    bar.event_generate("<B1-Motion>", x=x, y=int(y), state=256)
                elif i == 201:
                    bar.event_generate("<ButtonRelease-1>", x=x, y=int(bh*.09))
                    phase[0] = "recovery"
                else:
                    root.after(300, root.quit)
                    return
                offsets[phase[0]].add(round(canvas.canvasy(0)))
                root.after(7, drive, i+1)
            except BaseException as exc:
                errors.append(repr(exc))
                root.quit()

        guard = None
        try:
            self.assertTrue(ready.wait(2), "GDI sampler failed to start")
            root.after(80, drive, 0)
            guard = root.after(16000, root.quit)
            root.mainloop()  # never drains events artificially during the measurement
        finally:
            stopped.set()
            worker.join(timeout=2)
            if guard:
                root.after_cancel(guard)
        self.assertFalse(worker.is_alive(), "GDI sampler failed to stop")
        self.assertFalse(errors, repr(errors))
        self.assertEqual(phase[0], "recovery", "Timed out before releasing the scrollbar")
        for mode in ("down", "reverse", "drag"):
            motion = [frame for name, frame in samples if name == mode]
            self.assertGreaterEqual(len(offsets[mode]), 5, f"No real {mode} input coverage")
            self.assertGreaterEqual(len(set(motion)), 4, f"No actual {mode} paint coverage")
            self.assertGreaterEqual(len(motion), 6, f"Insufficient {mode} snapshots")
            differences = [ref.difference(f) for f in set(motion)]
            self.assertLessEqual(max(differences), .02,
                                 f"{mode}: at least one client frame contained mismatched scanlines")
            print(f"MOTION {mode}: {len(motion)} independent captures, "
                  f"{len(set(motion))} distinct paints, "
                  f"worst scanline mismatch {100*max(differences):.1f}%")
        recovery = [f for name, f in samples if name == "recovery"]
        self.assertGreaterEqual(len(recovery), 3)
        self.assertTrue(all(ref.difference(f) <= .02 for f in recovery[-3:]))
