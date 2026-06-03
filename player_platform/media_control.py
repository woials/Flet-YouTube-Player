"""
メディアコントロールモジュール。
Windows: SMTC (System Media Transport Controls) via winsdk
Linux  : MPRIS2 (Media Player Remote Interfacing Specification) via dbus-python
"""

import sys
import threading
import asyncio


# ── 共通インターフェース ──────────────────────────────────

def setup(title, on_play, on_pause, on_next, on_prev):
    """
    メディアコントロールを初期化する。

    Args:
        title   : 初期タイトル
        on_play : 再生ボタンが押されたときのコールバック
        on_pause: 一時停止ボタンが押されたときのコールバック
        on_next : 次へボタンが押されたときのコールバック
        on_prev : 前へボタンが押されたときのコールバック
    """
    if sys.platform == "win32":
        _smtc_setup(title, on_play, on_pause, on_next, on_prev)
    elif sys.platform.startswith("linux"):
        _mpris_setup(title, on_play, on_pause, on_next, on_prev)


def update_title(title):
    """再生中のタイトルを更新する。"""
    if sys.platform == "win32":
        _smtc_update_title(title)
    elif sys.platform.startswith("linux"):
        _mpris_update_title(title)


def update_status(is_paused):
    """再生・一時停止状態を更新する。"""
    if sys.platform == "win32":
        _smtc_update_status(is_paused)
    elif sys.platform.startswith("linux"):
        _mpris_update_status(is_paused)


def stop():
    """メディアコントロールを停止状態にする。"""
    if sys.platform == "win32":
        _smtc_stop()
    elif sys.platform.startswith("linux"):
        _mpris_stop()


# ── Windows: SMTC ────────────────────────────────────────

_smtc_loop = None
_smtc = None
_smtc_player = None


def _get_smtc_loop():
    """SMTC専用のasyncioループを持つスレッドを起動し、ループを返す（初回のみ起動）。"""
    global _smtc_loop
    if _smtc_loop is not None:
        return _smtc_loop

    loop = asyncio.new_event_loop()
    _smtc_loop = loop

    def run_loop():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    threading.Thread(target=run_loop, daemon=True).start()
    return loop


def _smtc_run(coro):
    """SMTC専用ループにコルーチンを投げる。"""
    loop = _get_smtc_loop()
    asyncio.run_coroutine_threadsafe(coro, loop)


def _smtc_setup(title, on_play, on_pause, on_next, on_prev):
    async def _init():
        global _smtc, _smtc_player
        from winsdk.windows.media import MediaPlaybackStatus, MediaPlaybackType  # type: ignore
        from winsdk.windows.media.playback import MediaPlayer  # type: ignore

        if _smtc_player is None:
            _smtc_player = MediaPlayer()
            _smtc = _smtc_player.system_media_transport_controls
            _smtc.is_enabled = True
            _smtc.is_play_enabled = True
            _smtc.is_pause_enabled = True
            _smtc.is_next_enabled = True
            _smtc.is_previous_enabled = True

            def on_button_pressed(sender, args):
                from winsdk.windows.media import SystemMediaTransportControlsButton  # type: ignore
                btn = args.button
                if btn == SystemMediaTransportControlsButton.PLAY:
                    on_play()
                elif btn == SystemMediaTransportControlsButton.PAUSE:
                    on_pause()
                elif btn == SystemMediaTransportControlsButton.NEXT:
                    on_next()
                elif btn == SystemMediaTransportControlsButton.PREVIOUS:
                    on_prev()

            _smtc.add_button_pressed(on_button_pressed)

        globals()["_smtc"] = _smtc_player.system_media_transport_controls
        smtc = globals()["_smtc"]
        updater = smtc.display_updater
        updater.type = MediaPlaybackType.MUSIC
        updater.music_properties.title = title
        updater.update()
        smtc.playback_status = MediaPlaybackStatus.PLAYING

    _smtc_run(_init())


def _smtc_update_title(title):
    global _smtc
    if _smtc is None:
        return

    async def _update():
        updater = _smtc.display_updater
        updater.music_properties.title = title
        updater.update()

    _smtc_run(_update())


def _smtc_update_status(is_paused):
    global _smtc
    if _smtc is None:
        return

    async def _update():
        from winsdk.windows.media import MediaPlaybackStatus  # type: ignore
        _smtc.playback_status = (
            MediaPlaybackStatus.PAUSED if is_paused else MediaPlaybackStatus.PLAYING
        )

    _smtc_run(_update())


def _smtc_stop():
    global _smtc
    if _smtc is None:
        return

    async def _update():
        from winsdk.windows.media import MediaPlaybackStatus  # type: ignore
        _smtc.playback_status = MediaPlaybackStatus.STOPPED

    _smtc_run(_update())


# ── Linux: MPRIS2 ────────────────────────────────────────

_mpris_service = None


def _mpris_setup(title, on_play, on_pause, on_next, on_prev):
    """MPRIS2サービスをバックグラウンドスレッドで起動する。"""
    global _mpris_service
    if _mpris_service is None:
        _mpris_service = _MPRIS2Service()
        threading.Thread(target=_mpris_service.run, daemon=True).start()

    _mpris_service.set_handlers(on_play, on_pause, on_next, on_prev)
    _mpris_service.update_metadata(title)
    _mpris_service.set_status("Playing")


def _mpris_update_title(title):
    if _mpris_service:
        _mpris_service.update_metadata(title)


def _mpris_update_status(is_paused):
    if _mpris_service:
        _mpris_service.set_status("Paused" if is_paused else "Playing")


def _mpris_stop():
    if _mpris_service:
        _mpris_service.set_status("Stopped")


class _MPRIS2Service:
    """
    DBus経由でMPRIS2インターフェースを公開するサービス。
    dbus-python が必要: pip install dbus-python
    """

    def __init__(self):
        self._title = ""
        self._status = "Stopped"
        self._on_play = None
        self._on_pause = None
        self._on_next = None
        self._on_prev = None
        self._props_iface = None

    def set_handlers(self, on_play, on_pause, on_next, on_prev):
        self._on_play = on_play
        self._on_pause = on_pause
        self._on_next = on_next
        self._on_prev = on_prev

    def update_metadata(self, title):
        self._title = title
        self._emit_properties_changed()

    def set_status(self, status):
        self._status = status
        self._emit_properties_changed()

    def _emit_properties_changed(self):
        if self._props_iface is None:
            return
        try:
            import dbus  # type: ignore
            self._props_iface.PropertiesChanged(
                "org.mpris.MediaPlayer2.Player",
                {
                    "Metadata": dbus.Dictionary({
                        "xesam:title": dbus.String(self._title),
                        "mpris:trackid": dbus.ObjectPath("/org/mpris/MediaPlayer2/track/1"),
                    }, signature="sv"),
                    "PlaybackStatus": dbus.String(self._status),
                },
                [],
            )
        except Exception as e:
            print(f"[media_control] MPRIS2 PropertiesChanged error: {e}")

    def run(self):
        try:
            import dbus  # type: ignore
            import dbus.service  # type: ignore
            import dbus.mainloop.glib  # type: ignore
            from gi.repository import GLib  # type: ignore
        except ImportError:
            print("[media_control] dbus-python または PyGObject が見つかりません。")
            print("  pip install dbus-python")
            print("  sudo apt install python3-gi  # Ubuntu の場合")
            return

        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        bus = dbus.SessionBus()
        bus_name = dbus.service.BusName("org.mpris.MediaPlayer2.FletYouTubePlayer", bus)

        service = self

        class MediaPlayer2(dbus.service.Object):
            def __init__(self):
                super().__init__(bus_name, "/org/mpris/MediaPlayer2")

            @dbus.service.method("org.mpris.MediaPlayer2")
            def Raise(self):
                pass

            @dbus.service.method("org.mpris.MediaPlayer2")
            def Quit(self):
                pass

            @dbus.service.method("org.mpris.MediaPlayer2.Player")
            def Play(self):
                if service._on_play:
                    service._on_play()

            @dbus.service.method("org.mpris.MediaPlayer2.Player")
            def Pause(self):
                if service._on_pause:
                    service._on_pause()

            @dbus.service.method("org.mpris.MediaPlayer2.Player")
            def PlayPause(self):
                if service._status == "Playing":
                    if service._on_pause:
                        service._on_pause()
                else:
                    if service._on_play:
                        service._on_play()

            @dbus.service.method("org.mpris.MediaPlayer2.Player")
            def Next(self):
                if service._on_next:
                    service._on_next()

            @dbus.service.method("org.mpris.MediaPlayer2.Player")
            def Previous(self):
                if service._on_prev:
                    service._on_prev()

            @dbus.service.method("org.mpris.MediaPlayer2.Player")
            def Stop(self):
                pass

            @dbus.service.method(
                dbus.PROPERTIES_IFACE,
                in_signature="ss",
                out_signature="v",
            )
            def Get(self, interface, prop):
                return self.GetAll(interface)[prop]

            @dbus.service.method(
                dbus.PROPERTIES_IFACE,
                in_signature="s",
                out_signature="a{sv}",
            )
            def GetAll(self, interface):
                import dbus
                if interface == "org.mpris.MediaPlayer2":
                    return {
                        "CanQuit": dbus.Boolean(False),
                        "CanRaise": dbus.Boolean(False),
                        "HasTrackList": dbus.Boolean(False),
                        "Identity": dbus.String("Flet YouTube Player"),
                        "SupportedUriSchemes": dbus.Array([], signature="s"),
                        "SupportedMimeTypes": dbus.Array([], signature="s"),
                    }
                elif interface == "org.mpris.MediaPlayer2.Player":
                    return {
                        "PlaybackStatus": dbus.String(service._status),
                        "LoopStatus": dbus.String("None"),
                        "Rate": dbus.Double(1.0),
                        "Shuffle": dbus.Boolean(False),
                        "Metadata": dbus.Dictionary({
                            "xesam:title": dbus.String(service._title),
                            "mpris:trackid": dbus.ObjectPath("/org/mpris/MediaPlayer2/track/1"),
                        }, signature="sv"),
                        "Volume": dbus.Double(1.0),
                        "Position": dbus.Int64(0),
                        "MinimumRate": dbus.Double(1.0),
                        "MaximumRate": dbus.Double(1.0),
                        "CanGoNext": dbus.Boolean(True),
                        "CanGoPrevious": dbus.Boolean(True),
                        "CanPlay": dbus.Boolean(True),
                        "CanPause": dbus.Boolean(True),
                        "CanSeek": dbus.Boolean(False),
                        "CanControl": dbus.Boolean(True),
                    }
                return {}

            @dbus.service.signal(dbus.PROPERTIES_IFACE, signature="sa{sv}as")
            def PropertiesChanged(self, interface, changed, invalidated):
                pass

        obj = MediaPlayer2()
        service._props_iface = obj

        loop = GLib.MainLoop()
        loop.run()
