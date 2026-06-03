"""
ウィンドウ座標・サイズの追跡・復元モジュール。
Windows: win32gui でウィンドウハンドルを取得して座標とサイズを監視する。
Linux  : mpv の window-pos-x/y / window-scale プロパティで監視する。
"""

import sys
import threading
import time


def get_geometry(x, y, width, height):
    """
    保存済み座標・サイズから mpv の geometry 文字列を返す。
    書式: WxH+X+Y　座標もサイズもなければ None。
    """
    has_pos  = x is not None and y is not None
    has_size = width is not None and height is not None

    if has_size and has_pos:
        return f"{width}x{height}+{x}+{y}"
    elif has_size:
        return f"{width}x{height}"
    elif has_pos:
        return f"+{x}+{y}"
    return None


def start_tracking(my_id, player, unique_title, get_player_id, on_update):
    """
    ウィンドウ座標・サイズの追跡を開始する。

    Args:
        my_id        : この再生セッションの世代番号
        player       : mpv.MPV インスタンス
        unique_title : Windows用。mpvウィンドウを特定するためのタイトル文字列
        get_player_id: 現在の世代番号を返す関数（lambda: cls._player_id）
        on_update    : 更新時に呼ぶコールバック（x, y, width, height を受け取る）
    """
    if sys.platform == "win32":
        threading.Thread(
            target=_track_windows,
            args=(my_id, unique_title, get_player_id, on_update),
            daemon=True,
        ).start()
    else:
        threading.Thread(
            target=_track_linux,
            args=(my_id, player, get_player_id, on_update),
            daemon=True,
        ).start()


# ── Windows ──────────────────────────────────────────────

def _track_windows(my_id, unique_title, get_player_id, on_update):
    """win32gui でウィンドウを特定し、1秒ごとに座標とサイズを記録する。"""
    import win32gui  # type: ignore

    hwnd = None
    for _ in range(20):
        if my_id != get_player_id():
            return
        found = win32gui.FindWindow(None, unique_title)
        if found:
            hwnd = found
            break
        time.sleep(0.5)

    if hwnd is None:
        return

    while my_id == get_player_id():
        try:
            rect = win32gui.GetWindowRect(hwnd)
            x      = rect[0]
            y      = rect[1]
            width  = rect[2] - rect[0]
            height = rect[3] - rect[1]
            on_update(x, y, width, height)
        except Exception:
            break
        time.sleep(1)


# ── Linux / macOS ─────────────────────────────────────────

def _track_linux(my_id, player, get_player_id, on_update):
    """mpv のプロパティでウィンドウ座標とサイズを監視する。"""

    # 利用可能なプロパティを確認する
    has_pos  = True
    has_size = True
    try:
        player._get_property("window-pos-x")
    except Exception:
        has_pos = False
        print("[window_pos] window-pos-x が使えません。座標追跡をスキップします。")

    try:
        player._get_property("window-scale")
    except Exception:
        has_size = False

    if not has_pos and not has_size:
        return

    latest = {"x": None, "y": None, "width": None, "height": None}

    def _notify():
        on_update(latest["x"], latest["y"], latest["width"], latest["height"])

    if has_pos:
        @player.property_observer("window-pos-x")
        def on_x(_name, value):
            if my_id != get_player_id():
                return
            if value is not None:
                latest["x"] = int(value)
                _notify()

        @player.property_observer("window-pos-y")
        def on_y(_name, value):
            if my_id != get_player_id():
                return
            if value is not None:
                latest["y"] = int(value)
                _notify()

    if has_size:
        # window-scale の変化からウィンドウサイズを算出する
        @player.property_observer("window-scale")
        def on_scale(_name, value):
            if my_id != get_player_id():
                return
            if value is None:
                return
            try:
                dw = player._get_property("dwidth")
                dh = player._get_property("dheight")
                if dw and dh:
                    latest["width"]  = int(dw * value)
                    latest["height"] = int(dh * value)
                    _notify()
            except Exception:
                pass