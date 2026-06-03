import asyncio
import os
import time

# mpv DLL のパスを指定
os.environ["PATH"] = os.path.dirname(__file__) + os.pathsep + os.environ["PATH"]

import mpv
import flet as ft
from light_yt import search_videos, search_music, get_cookie_path
from player_platform import window_pos, media_control
from repositories.history import get_history
from repositories.playlist import (
    add_video_to_playlist,
    create_playlist,
    delete_playlist,
    get_playlist,
    get_videos_from_playlist,
    remove_video_from_playlist,
    store_video_metadata,
)

is_audio = False
is_loop = False
is_switching = False
is_dark = False
max_result = 20
resolution = 2160
history = get_history(is_audio)


class MPVController:
    _player = None
    _player_id = 0  # play()を呼ぶたびにインクリメントする世代番号
    is_playing = False
    current_title = "未再生"
    on_state_change = None
    on_position_change = None
    _page = None  # Fletのページオブジェクトを保持
    playlist = []
    current_index = 0
    _window_x = None  # 最後に記憶したウィンドウX座標
    _window_y = None  # 最後に記憶したウィンドウY座標
    _window_width = None  # 最後に記憶したウィンドウ幅
    _window_height = None  # 最後に記憶したウィンドウ高さ

    @classmethod
    def _notify(cls, fn, *args):
        """mpvの別スレッドからFletのasyncループへ安全にUIコールバックを渡す。
        関数 は async def であること。run_task によりFletのループ内で実行される。"""
        if fn and cls._page:
            try:
                cls._page.run_task(fn, *args)
            except Exception as e:
                print(f"_notify run_task error: {e}")

    @classmethod
    def play(cls, playlist, start_index=0):
        cls.playlist = playlist
        cls.current_index = start_index
        cls._play_current()

    @classmethod
    def _play_current(cls):
        cookie = get_cookie_path()
        if cls.current_index < 0 or cls.current_index >= len(cls.playlist):
            if not is_loop:
                cls.close()
                cls.is_playing = False
                cls._notify(cls.on_state_change)
                return
            else:
                cls.current_index = 0
                cls._play_current()
                return

        current_track = cls.playlist[cls.current_index]
        video_id = current_track["id"]
        title = current_track["title"]
        cls.current_title = title
        cls.is_playing = True

        # play()を呼ぶたびに世代番号を上げる。
        # オブザーバーはクロージャで自分の世代番号を持ち、
        # cls._player_idと一致するときだけ動作する。
        # これにより古いプレイヤーのイベントが新しい再生に干渉しない。
        cls._player_id += 1
        my_id = cls._player_id

        url = f"https://www.youtube.com/watch?v={video_id}"
        # end-fileコールバックの実行中にterminateを呼ぶと新プレイヤーのオブザーバーが
        # 動作しなくなるため、古いプレイヤーをローカル変数に退避して別スレッドで終了させる。
        old_player = cls._player
        cls._player = None
        if old_player is not None:
            import threading

            threading.Thread(target=old_player.terminate, daemon=True).start()

        # ウィンドウを一意に識別するためのタイトルを設定する
        unique_title = f"mpv-player-{my_id}"

        cls._player = (
            mpv.MPV(
                ytdl=True,
                ytdl_format="bestaudio/best",
                video=False,
                **{"ytdl_raw_options": cookie} if cookie else {},
            )
            if is_audio
            else mpv.MPV(
                ytdl=True,
                ytdl_format=f"bestvideo[height<={resolution}]+bestaudio/best",
                title=unique_title,
                **{"ytdl_raw_options": cookie} if cookie else {},
            )
        )
        cls._player["border"] = False
        cls._player["ontop"] = True

        # 前回記憶した座標があればその位置にウィンドウを表示する
        geom = window_pos.get_geometry(
            cls._window_x, cls._window_y, cls._window_width, cls._window_height
        )
        if not is_audio and geom:
            cls._player["geometry"] = geom

        # ウィンドウ座標・サイズの追跡を開始する
        if not is_audio:

            def _on_window_update(x, y, width, height):
                cls._window_x = x
                cls._window_y = y
                cls._window_width = width
                cls._window_height = height

            window_pos.start_tracking(
                my_id=my_id,
                player=cls._player,
                unique_title=unique_title,
                get_player_id=lambda: cls._player_id,
                on_update=_on_window_update,
            )

        @cls._player.property_observer("time-pos")
        def on_time_position_change(_name, value):
            if my_id != cls._player_id:
                return
            if value is not None and cls.on_position_change:
                duration = cls._player.duration or 0
                cls._notify(cls.on_position_change, value, duration)

        # mpvのスレッドからインデックスを操作して次の再生へ行くとバグが起きるので、
        # run_task()でFlet側でインデックスを操作する
        @cls._player.event_callback("end-file")
        def on_end_file(event):
            if my_id != cls._player_id:
                return
            # event.as_dict()で辞書化し、reasonはbytes型で返る
            reason = event.as_dict().get("reason")
            if reason == b"eof":
                if cls._page:
                    cls._page.run_task(cls._async_play_next)

        @cls._player.property_observer("pause")
        def on_pause_change(_name, value):
            if my_id != cls._player_id:
                return
            media_control.update_status(cls.is_paused())
            cls._notify(cls.on_state_change)

        @cls._player.property_observer("media-title")
        def on_title_change(_name, value):
            if my_id != cls._player_id:
                return
            if value:
                cls.current_title = value
                media_control.update_title(value)
                cls._notify(cls.on_state_change)

        cls._player.play(url)

        # メディアコントロールを初期化する
        media_control.setup(
            title=title,
            on_play=lambda: cls.toggle_pause() if cls.is_paused() else None,
            on_pause=lambda: cls.toggle_pause() if not cls.is_paused() else None,
            on_next=lambda: (
                cls._page.run_task(cls._async_play_next) if cls._page else None
            ),
            on_prev=lambda: (
                cls._page.run_task(cls._async_play_prev) if cls._page else None
            ),
        )

    @classmethod
    async def _async_play_prev(cls):
        if cls.current_index > 0:
            cls.current_index -= 1
            cls._play_current()

    @classmethod
    def close(cls):
        if cls._player is not None:
            try:
                cls._player.terminate()
                cls._player = None
            except:
                pass
        media_control.stop()

    @classmethod
    async def _async_play_next(cls):
        cls.current_index += 1
        cls._play_current()

    @classmethod
    def toggle_pause(cls):
        if cls._player is not None and cls.is_playing:
            cls._player.pause = not cls._player.pause
            # pause propertyオブザーバーが発火するのでここではnotify不要

    @classmethod
    def is_paused(cls):
        if cls._player is not None:
            return cls._player.pause
        return False

    @classmethod
    def seek(cls, position_sec):
        if cls._player is not None:
            try:
                cls._player.command("seek", position_sec, "absolute")
            except Exception as e:
                print(f"Seek error: {e}")

    @classmethod
    def set_page(cls, page):
        cls._page = page


async def main(page: ft.Page):
    MPVController.set_page(page)

    def switch_mode(e):
        global is_audio, is_switching
        is_switching = True
        is_audio = True if e.control.value else False
        label = "音楽モード" if is_audio else "動画モード"
        style = ft.TextStyle(
            color=ft.Colors.GREEN if is_audio else ft.Colors.ORANGE,
            weight=ft.FontWeight.W_500,
        )
        # 両方のスイッチを同期
        audio_switch.value = is_audio
        audio_switch.label = label
        audio_switch.label_text_style = style
        db_audio_switch.value = is_audio
        db_audio_switch.label = label
        db_audio_switch.label_text_style = style
        toggle_history(history_container.visible)
        page.update()

    def open_create_playlist_dialog(on_created=None):
        r"""
        on_created:作成成功時に呼ぶコールバック(playlistオブジェクトを渡す)
        """
        name_field = ft.TextField(hint_text="プレイリスト名", autofocus=True)
        error_text = ft.Text("", color=ft.Colors.RED_400, size=12)

        def on_submit(e):
            playlist, err = create_playlist(name_field.value)
            if err:
                error_text.value = err
                page.update()
                return
            dialog.open = False
            page.update()
            if on_created:
                on_created(playlist)

        dialog = ft.AlertDialog(
            title=ft.Text("新しいプレイリスト"),
            content=ft.Column(
                tight=True,
                controls=[name_field, error_text],
            ),
            actions=[
                ft.TextButton(
                    "キャンセル",
                    on_click=lambda e: (
                        setattr(dialog, "open", False),
                        page.update(),
                    ),
                ),
                ft.TextButton("作成", on_click=on_submit),
            ],
        )
        page.overlay.append(dialog)
        dialog.open = True
        page.update()

    def open_save_to_playlist_sheet(target_videos: list[dict]):
        r"""
        target_videos:[
            {
                "id":video_id,"title":title,...
            },
            {...}
        ]
        動画の数に関係なく同じsheetを使う
        """
        playlists = get_playlist()

        def make_on_select(play_id, play_name):
            def callback(e):
                async def async_save():
                    for v in target_videos:
                        await asyncio.to_thread(
                            store_video_metadata,
                            v["id"],
                            v["title"],
                            v["channel_name"],
                            v["duration_sec"],
                            v["thumbnail_url"],
                        )
                        await asyncio.to_thread(add_video_to_playlist, play_id, v["id"])

                    snack = ft.SnackBar(content=ft.Text(f"{play_name}に保存しました"))
                    page.overlay.clear()
                    page.overlay.append(snack)
                    snack.open = True
                    page.update()

                sheet.open = False
                page.update()
                page.run_task(async_save)

            return callback

        def on_create_new_playlist(playlist):
            async def async_save():
                for v in target_videos:
                    await asyncio.to_thread(
                        store_video_metadata,
                        v["id"],
                        v["title"],
                        v["channel_name"],
                        v["duration_sec"],
                        v["thumbnail_url"],
                    )
                    await asyncio.to_thread(
                        add_video_to_playlist, playlist.get("id"), v["id"]
                    )

                snack = ft.SnackBar(
                    content=ft.Text(f"{playlist.get('name')}に保存しました")
                )
                page.overlay.clear()
                page.overlay.append(snack)
                snack.open = True
                page.update()

            page.run_task(async_save)

        sheet = ft.BottomSheet(
            content=ft.Column(
                tight=True,
                controls=[
                    ft.ListTile(
                        title=ft.Text("プレイリストに追加", weight=ft.FontWeight.BOLD)
                    ),
                    ft.Divider(),
                    ft.ListView(
                        controls=[
                            ft.ListTile(
                                leading=ft.Icon(ft.Icons.PLAYLIST_ADD),
                                title=ft.Text(pl["name"]),
                                on_click=make_on_select(pl["id"], pl["name"]),
                            )
                            for pl in playlists
                        ],
                        height=200,
                    ),
                    ft.Divider(),
                    ft.ListTile(
                        leading=ft.Icon(ft.Icons.ADD),
                        title=ft.Text("新しいプレイリスト"),
                        on_click=lambda e: open_create_playlist_dialog(
                            on_created=on_create_new_playlist
                        ),
                    ),
                ],
            )
        )
        page.overlay.clear()
        page.overlay.append(sheet)
        sheet.open = True
        page.update()

    async def on_clicked_with_query(query):
        result = await asyncio.to_thread(
            search_music if is_audio else search_videos, query, max_result
        )
        new_task.value = ""
        video_view.controls.clear()
        for res in result:
            video_id = res.get("videoId")
            duration_sec = res.get("duration")
            title = res.get("title")
            channel_name = res.get("uploader")
            if isinstance(duration_sec, (int, float)):
                minutes = int(duration_sec // 60)
                seconds = int(duration_sec % 60)
                duration_text = f"{minutes:02d}:{seconds:02d}"
            else:
                duration_text = "--:--"

            def make_on_tap(id, title):
                async def callback(e):
                    seek_slider.value = 0
                    time_text.value = "00:00 / --:--"
                    page.update()
                    if not any(track["id"] == id for track in user_playlist):
                        user_playlist.append({"id": id, "title": title})
                        refresh_playlist_ui()
                    idx = next(
                        i for i, track in enumerate(user_playlist) if track["id"] == id
                    )
                    MPVController.play(user_playlist, start_index=idx)

                return callback

            # 「＋」ボタンが押されたときのクロージャ
            def make_add_playlist_tap(vid, vtitle, vchannel, vduration, vthumbnail):
                async def callback(e):
                    user_playlist.append(
                        {
                            "id": vid,
                            "title": vtitle,
                            "channel_name": vchannel,
                            "duration_sec": vduration,
                            "thumbnail_url": vthumbnail,
                        }
                    )
                    refresh_playlist_ui()
                    page.update()

                return callback

            # プレイリスト作成ダイアログを開く関数
            def open_create_playlist_dialog(on_created=None):
                r"""
                on_created:作成成功時に呼ぶコールバック(playlist_idを渡す)
                """
                name_field = ft.TextField(hint_text="プレイリスト名", autofocus=True)
                error_text = ft.Text("", color=ft.Colors.RED_400, size=12)

                def on_submit(e):
                    playlist, err = create_playlist(name_field.value)
                    if err:
                        error_text.value = err
                        page.update()
                        return
                    dialog.open = False
                    page.update()
                    if on_created:
                        on_created(playlist)

                dialog = ft.AlertDialog(
                    title=ft.Text("新しいプレイリスト"),
                    content=ft.Column(
                        tight=True,
                        controls=[name_field, error_text],
                    ),
                    actions=[
                        ft.TextButton(
                            "キャンセル",
                            on_click=lambda e: (
                                setattr(dialog, "open", False),
                                page.update(),
                            ),
                        ),
                        ft.TextButton("作成", on_click=on_submit),
                    ],
                )
                page.overlay.clear()  # 古いシートをクリア
                page.overlay.append(dialog)
                dialog.open = True
                page.update()

            # セーブボタンが押されたときのクロージャ
            def make_save_to_db_tap(vid, vtitle, vchannel, vduration, vthumbnail):
                async def callback(e):
                    open_save_to_playlist_sheet(
                        [
                            {
                                "id": vid,
                                "title": vtitle,
                                "channel_name": vchannel,
                                "duration_sec": vduration,
                                "thumbnail_url": vthumbnail,
                            }
                        ]
                    )

                return callback

            list_item = ft.Container(
                content=ft.Container(
                    content=ft.Row(
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Image(
                                src=res.get("thumbnailURL"), width=120, height=120
                            ),
                            ft.Column(
                                expand=True,
                                spacing=5,
                                controls=[
                                    ft.Text(
                                        value=res.get("title"),
                                        expand=True,
                                        no_wrap=False,
                                        size=14,
                                    ),
                                    ft.Text(
                                        value=f"{duration_text}",
                                        size=12,
                                        color=ft.Colors.BLACK,
                                    ),
                                ],
                            ),
                            ft.IconButton(
                                icon=ft.Icons.ADD_CIRCLE_OUTLINE,
                                icon_color=ft.Colors.BLUE,
                                on_click=make_add_playlist_tap(
                                    video_id,
                                    title,
                                    channel_name,
                                    duration_sec,
                                    res.get("thumbnailURL"),
                                ),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.FORMAT_LIST_BULLETED_ADD,
                                icon_color=ft.Colors.BLUE,
                                on_click=make_save_to_db_tap(
                                    video_id,
                                    title,
                                    channel_name,
                                    duration_sec,
                                    res.get("thumbnailURL"),
                                ),
                            ),
                        ],
                    )
                ),
                on_click=make_on_tap(video_id, title),
                border_radius=8,
                ink=True,
            )
            video_view.controls.append(list_item)
        page.update()

    current_db_playlist_id = None

    def play_db_playlist():
        if current_db_playlist_id is None:
            return
        videos = get_videos_from_playlist(current_db_playlist_id)
        playlist = [{"id": v["video_id"], "title": v["title"]} for v in videos]
        MPVController.play(playlist, start_index=0)

    def make_db_video_tap(videos: list[dict], video_id: str):
        async def callback(e):
            # MPVControllerに渡すためにid/titleの形式に変換
            playlist = [{"id": v["video_id"], "title": v["title"]} for v in videos]
            # クリックした動画のインデックスを探す
            idx = next(i for i, v in enumerate(videos) if v["video_id"] == video_id)
            seek_slider.value = 0
            time_text.value = "00:00 / --:--"
            page.update()
            MPVController.play(playlist, start_index=idx)

        return callback

    def refresh_db_video_listview(playlist_id: int):
        videos = get_videos_from_playlist(playlist_id)
        db_playlist_video_listview.controls.clear()
        for v in videos:
            db_playlist_video_listview.controls.append(
                ft.ListTile(
                    leading=ft.Image(src=v["thumbnail_url"], width=80, height=45),
                    title=ft.Text(
                        v["title"],
                        size=14,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    subtitle=ft.Text(
                        v["channel_name"], size=12, color=ft.Colors.GREY_400
                    ),
                    on_click=make_db_video_tap(videos, v["video_id"]),
                    trailing=ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_color=ft.Colors.RED_400,
                        on_click=make_db_video_delete_tap(playlist_id, v["video_id"]),
                    ),
                )
            )
        page.update()

    # 動画メタデータをプレイリストから削除するクロージャ
    def make_db_video_delete_tap(playlist_id: int, video_id: str):
        def callback(e):
            remove_video_from_playlist(playlist_id, video_id)
            refresh_db_video_listview(playlist_id)

        return callback

    # プレイリストを削除するクロージャ
    def make_on_delete_playlist_tap(playlist_id: int):
        def callback(e):
            delete_playlist(playlist_id)
            # 右カラムもクリア
            db_playlist_selected_title.value = ""
            db_playlist_video_listview.controls.clear()
            refresh_db_playlist_ui()
            page.update()

        return callback

    # DBからプレイリストの動画を取得して表示、クリックで再生する関数へvideo_idを渡すコールバック
    def make_on_playlist_tap(playlist_id: int, playlist_name: str):
        def callback(e):
            nonlocal current_db_playlist_id
            current_db_playlist_id = playlist_id
            db_playlist_selected_title.value = playlist_name
            refresh_db_video_listview(playlist_id)

        return callback

    # DBに保存したプレイリストを表示する関数
    def refresh_db_playlist_ui():
        playlists = get_playlist()
        db_playlist_listview.controls.clear()
        for p in playlists:
            db_playlist_listview.controls.append(
                ft.ListTile(
                    leading=ft.Icon(ft.Icons.PLAYLIST_PLAY),
                    title=ft.Text(p["name"]),
                    on_click=make_on_playlist_tap(p["id"], p["name"]),
                    trailing=ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_color=ft.Colors.RED_400,
                        on_click=make_on_delete_playlist_tap(p["id"]),
                    ),
                )
            )
        db_playlist_listview.update()

    async def on_clicked(e):
        query = new_task.value
        if not query:
            return
        await on_clicked_with_query(query)

    def page_resized(e):
        view.width = page.width * 0.9
        page.update()

    def window_event(e):
        if e.data == "close":
            MPVController.close()
            page.window_destroy()

    async def play_pause_click(e):
        MPVController.toggle_pause()

    async def toggle_loop(e):
        global is_loop
        is_loop = not is_loop
        if is_loop:
            loop_button.icon = ft.Icons.LOOP
            loop_button.icon_color = ft.Colors.GREEN_400
        else:
            loop_button.icon = ft.Icons.ARROW_RIGHT_ALT
            loop_button.icon_color = ft.Colors.ON_SURFACE
        page.update()

    # -- UIパーツをここで先に作成（update_player_uiより前） --
    play_pause_button = ft.IconButton(
        icon=ft.Icons.PLAY_ARROW, on_click=play_pause_click, icon_size=32
    )
    loop_button = ft.IconButton(
        icon=ft.Icons.ARROW_RIGHT_ALT,
        on_click=toggle_loop,
        icon_size=24,
        icon_color=ft.Colors.ON_SURFACE,
    )

    now_playing_text = ft.Text(
        value="未再生", size=14, overflow=ft.TextOverflow.ELLIPSIS, expand=True
    )

    is_user_seeking = False

    seek_slider = ft.Slider(
        min=0,
        max=100,
        value=0,
        expand=True,
    )
    time_text = ft.Text(
        value="00:00 / --:--", size=12, color=ft.Colors.ON_SURFACE_VARIANT
    )

    def query_dropdown_changed(e):
        global max_result
        if e.control.value:
            max_result = int(e.control.value)
        page.update()

    query_dropdown_desc = ft.Text("取得件数")
    query_dropdown = ft.Dropdown(
        width=100,
        value="20",
        on_select=query_dropdown_changed,
        options=[
            ft.dropdown.Option("20"),
            ft.dropdown.Option("40"),
            ft.dropdown.Option("60"),
            ft.dropdown.Option("80"),
            ft.dropdown.Option("100"),
        ],
    )

    def resolution_dropdown_changed(e):
        global resolution
        if e.control.value:
            temp = int(e.control.value.strip("p"))
            resolution = temp
        page.update()

    resolution_dropdown_desc = ft.Text("解像度")
    resolution_dropdown = ft.Dropdown(
        width=130,
        value="2160p",
        on_select=resolution_dropdown_changed,
        options=[
            ft.dropdown.Option("2160p"),
            ft.dropdown.Option("1080p"),
            ft.dropdown.Option("720p"),
            ft.dropdown.Option("480p"),
            ft.dropdown.Option("360p"),
            ft.dropdown.Option("240p"),
            ft.dropdown.Option("144p"),
        ],
    )
    # -- コールバックをUIパーツ作成後に定義（asyncにしてrun_task経由で呼ばれる） --

    user_playlist = []
    playlist_view = ft.ListView(expand=True, spacing=5)

    def refresh_playlist_ui():
        playlist_view.controls.clear()
        for index, track in enumerate(user_playlist):

            def make_playlist_item_tap(idx):
                async def callback(e):
                    seek_slider.value = 0
                    time_text.value = "00:00 / --:--"
                    page.update()
                    MPVController.play(user_playlist, start_index=idx)

                return callback

            def make_remove_tap(idx):
                async def callback(e):
                    user_playlist.pop(idx)
                    refresh_playlist_ui()

                return callback

            item = ft.ListTile(
                leading=ft.Icon(ft.Icons.MUSIC_NOTE),
                title=ft.Text(
                    track["title"],
                    size=13,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                on_click=make_playlist_item_tap(index),
                trailing=ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    icon_color=ft.Colors.RED_400,
                    on_click=make_remove_tap(index),
                ),
            )
            playlist_view.controls.append(item)
        page.update()

    async def update_player_ui():
        if MPVController.is_playing:
            play_pause_button.icon = (
                ft.Icons.PLAY_ARROW if MPVController.is_paused() else ft.Icons.PAUSE
            )
            now_playing_text.value = f"再生中: {MPVController.current_title}"
        else:
            play_pause_button.icon = ft.Icons.PLAY_ARROW
            now_playing_text.value = "停止中"
        page.update()

    async def update_position_ui(current_sec, total_sec):
        nonlocal is_user_seeking
        if not is_user_seeking:
            seek_slider.max = total_sec if total_sec > 0 else 100
            seek_slider.value = min(current_sec, seek_slider.max)
        c_min, c_sec = divmod(int(current_sec), 60)
        t_min, t_sec = divmod(int(total_sec), 60)
        time_text.value = f"{c_min:02d}:{c_sec:02d} / {t_min:02d}:{t_sec:02d}"
        page.update()

    def on_seek_started(e):
        nonlocal is_user_seeking
        is_user_seeking = True

    def on_seek_changed(e):
        nonlocal is_user_seeking
        MPVController.seek(e.control.value)
        is_user_seeking = False

    seek_slider.on_change_start = on_seek_started
    seek_slider.on_change = on_seek_changed

    MPVController.on_state_change = update_player_ui
    MPVController.on_position_change = update_position_ui

    control_panel = ft.Container(
        content=ft.Column(
            controls=[
                ft.Row(
                    controls=[seek_slider, time_text],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    controls=[play_pause_button, now_playing_text, loop_button],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=0,
        ),
        bgcolor=ft.Colors.SURFACE_CONTAINER,
        padding=10,
        border_radius=12,
    )

    page.window_prevent_close = True
    page.on_window_event = window_event

    async def on_blur(e):
        global is_switching
        await asyncio.sleep(0.15)
        if is_switching:
            is_switching = False
            return

        history_container.visible = False
        e.page.update()

    def toggle_history(show: bool):
        global history
        history = get_history(is_audio)
        history_list.controls.clear()
        for q in history:
            history_list.controls.append(
                ft.ListTile(
                    title=ft.Text(q), on_click=lambda e, q=q: on_history_select(q)
                )
            )
        history_container.visible = show
        history_container.update()

    def on_history_select(query: str):
        new_task.value = query
        toggle_history(False)
        page.run_task(on_clicked_with_query, query)
        page.update()

    new_task = ft.TextField(
        hint_text="検索",
        on_focus=lambda e: toggle_history(True),
        on_blur=lambda e: page.run_task(on_blur, e),  # 非同期関数
        on_submit=lambda e: page.run_task(on_clicked_with_query, e.control.value),
        expand=True,
    )
    history = get_history(is_audio)

    history_list = ft.ListView(
        controls=[
            ft.ListTile(title=ft.Text(q), on_click=lambda e, q=q: on_history_select(q))
            for q in history
        ],
        height=500,
    )
    history_container = ft.Container(
        content=history_list,
        top=48,
        left=0,
        right=0,
        visible=False,  # ← Containerでvisibleを管理
        shadow=ft.BoxShadow(blur_radius=8, color=ft.Colors.BLACK_26),
        bgcolor=ft.Colors.SURFACE,  # ダークモード/ライトモードに対応
        border_radius=8,
    )

    audio_switch = ft.Switch(
        key="audio",
        label="動画モード",
        on_change=switch_mode,
        label_text_style=ft.TextStyle(
            color=ft.Colors.ORANGE, weight=ft.FontWeight.W_500
        ),
    )
    video_view = ft.ListView(expand=True)

    main_content = ft.Row(
        expand=True,
        controls=[
            # 左側：検索結果
            ft.Column(
                expand=1,  # 画面の半分の比率
                controls=[ft.Text("検索結果", weight=ft.FontWeight.BOLD), video_view],
            ),
            # 垂直の区切り線
            ft.VerticalDivider(width=1),
            # 右側：お気に入りプレイリスト
            ft.Column(
                expand=1,  # 画面の半分の比率
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text("現在のプレイリスト", weight=ft.FontWeight.BOLD),
                            # 必要であれば一括クリアボタンなど
                            ft.IconButton(
                                ft.Icons.FORMAT_LIST_BULLETED_ADD,
                                icon_color=ft.Colors.BLUE,
                                icon_size=30,
                                on_click=lambda e: open_save_to_playlist_sheet(
                                    user_playlist
                                ),
                            ),
                            ft.IconButton(
                                ft.Icons.DELETE_FOREVER,
                                icon_color=ft.Colors.RED_400,
                                icon_size=30,
                                on_click=lambda e: (
                                    user_playlist.clear(),
                                    refresh_playlist_ui(),
                                ),
                            ),
                        ],
                    ),
                    playlist_view,
                ],
            ),
        ],
    )

    def toggle_theme(e):
        global is_dark
        is_dark = page.theme_mode == ft.ThemeMode.DARK or (
            page.theme_mode == ft.ThemeMode.SYSTEM
            and page.platform_brightness == ft.Brightness.DARK
        )
        page.theme_mode = ft.ThemeMode.LIGHT if is_dark else ft.ThemeMode.DARK
        theme_button.icon = ft.Icons.LIGHT_MODE if is_dark else ft.Icons.DARK_MODE
        db_theme_button.icon = ft.Icons.LIGHT_MODE if is_dark else ft.Icons.DARK_MODE
        page.update()

    theme_button = ft.IconButton(
        icon=ft.Icons.LIGHT_MODE,
        on_click=toggle_theme,
    )
    db_theme_button = ft.IconButton(
        icon=ft.Icons.LIGHT_MODE,
        on_click=toggle_theme,
    )
    # 検索画面用のコンテナ
    top_row = ft.Row(
        controls=[
            audio_switch,
            query_dropdown_desc,
            query_dropdown,
            resolution_dropdown_desc,
            resolution_dropdown,
            theme_button,
            new_task,  # Stackから出して直接配置（expand=Trueで空きスペースに広がります）
            ft.FloatingActionButton(icon=ft.Icons.SEARCH, on_click=on_clicked),
        ]
    )
    # 検索バー＋検索結果＆現在のプレイリスト
    main_tab_view = ft.Column(
        expand=True, visible=True, controls=[top_row, main_content]
    )
    # DBプレイリスト画面
    db_playlist_listview = ft.ListView(expand=True, spacing=10)
    db_playlist_video_listview = ft.ListView(expand=True, spacing=5)
    db_playlist_selected_title = ft.Text("", size=16, weight=ft.FontWeight.BOLD)

    # DB画面用のスイッチ（switch_modeを共有）
    db_audio_switch = ft.Switch(
        key="audio_db",
        label="動画モード",
        on_change=switch_mode,
        label_text_style=ft.TextStyle(
            color=ft.Colors.ORANGE, weight=ft.FontWeight.W_500
        ),
    )

    db_playlist_view = ft.Column(
        expand=True,
        visible=False,
        controls=[
            ft.Row(
                alignment=ft.MainAxisAlignment.END,
                controls=[
                    db_audio_switch,  # DB画面にもモード切替スイッチを配置
                    db_theme_button,  # テーマ切替もここに配置
                    resolution_dropdown_desc,
                    resolution_dropdown,
                ],
            ),
            ft.Text("保存済みのプレイリスト", size=20, weight=ft.FontWeight.BOLD),
            ft.Row(
                expand=True,
                controls=[
                    # 左カラム：プレイリスト一覧
                    ft.Column(
                        expand=1,
                        controls=[
                            db_playlist_listview,
                        ],
                    ),
                    # 垂直の区切り線
                    ft.VerticalDivider(width=1),
                    # 右カラム：選択したプレイリストの動画一覧
                    ft.Column(
                        expand=2,
                        controls=[
                            db_playlist_selected_title,
                            ft.TextButton(
                                content="プレイリストの先頭から再生",
                                icon_color=ft.Colors.BLUE_200,
                                on_click=lambda _: play_db_playlist(),
                            ),
                            # ft.IconButton(
                            #     icon=ft.Icons.PLAY_ARROW,
                            #     on_click=lambda _: play_db_playlist(),
                            # ),
                            db_playlist_video_listview,
                        ],
                    ),
                ],
            ),
        ],
    )

    # ナビゲーション切替処理
    def on_nav_change(e):
        selected = e.control.selected_index
        main_tab_view.visible = selected == 0
        db_playlist_view.visible = selected == 1
        if selected == 1:
            refresh_db_playlist_ui()  # プレイリスト画面を表示するときに最新の状態に更新
        history_container.visible = False  # タブ切り替え時は検索履歴を隠す
        page.update()

    # ナビゲーションバーの中身
    rail = ft.NavigationRail(
        selected_index=0,
        label_type=ft.NavigationRailLabelType.ALL,
        on_change=on_nav_change,
        destinations=[
            ft.NavigationRailDestination(icon=ft.Icons.HOME, label="ホーム"),
            ft.NavigationRailDestination(icon=ft.Icons.STORAGE, label="再生リスト"),
        ],
    )

    # 3. 履歴コンテナの開始位置を微調整
    # （上のボタン群に被らないよう、トップから少し離します）
    history_container.top = 55
    history_container.left = 0

    content_area = ft.Stack(
        expand=True,
        controls=[
            # 2つの画面を重ねて置き、visibleで切り替える
            ft.Column(expand=True, controls=[main_tab_view, db_playlist_view]),
            # その上に検索履歴も置き、visibleで切り替える
            history_container,
        ],
    )
    main_row = ft.Row(
        expand=True,
        controls=[rail, ft.VerticalDivider(width=1), content_area],
    )

    view = ft.Column(expand=True, controls=[main_row, control_panel])
    page.on_resized = page_resized
    page.horizontal_alignment = ft.CrossAxisAlignment.CENTER
    page.add(view)
    page_resized(None)


if __name__ == "__main__":
    ft.run(main)

r"""
TIPS:クロージャ
def make_on_tap(id,title):
    def callback(e):
        MPVController.play(id,title)
    return callback
on_click = MPVController.play(video_id, title)でも一見するとよさそうに見える
➡fletのon_clickは"クリックされたときに実行する関数の名前(引数がない形)"で指定する
引数を書くと、Pythonは"この関数は今すぐ実行するもの"と解釈してしまい、画面生成時に動画を再生しようとしてしまう(JavaScriptの即時関数と同じ)
上記のクロージャを使うと、
1. 検索ループの中で `make_on_tap("AのID", "Aのタイトル")` を呼び出す。
2. `make_on_tap` の中に、動画Aの情報がガッチリと保存される。
3. `make_on_tap` は、「クリックされたら、保存してある動画Aを再生するよ」という特性を持った、Flet専用の関数（引数 `e` だけを受け取る関数）をその場で組み立てて外へ返す。
4. Fletの `on_click` にその組み立てられた関数がセットされる。

TIPS:Fletの非同期処理
Fletはasyncioをサポートしている。
asyncioを使うと１つのスレッド内でコルーチンを切り替えながら実行する。
これにより、効率的な並列処理ができる。
Fletはデフォルトではイベントハンドラを個別のスレッドで実行する。
ただ、これによってCPUリソースの無駄が生じたり、IOバウンドな処理の場合に効率が悪くなる。
なぜなら...
1. GIL(グローバルインタープリタロック)の影響
１つのプロセス内で実行できるバイトコード(Python仮想マシン用に変換した中間コード)は常に１つのみ。
複数のスレッドでCPUバウンドの処理をしても、実際には交互に切り替えて実行されるだけ。
➡マルチコアの性能が活かせないどころか、コンテキストスイッチ(バイトコード切り替え)のオーバーヘッドによって逆にパフォーマンスが落ちる
2. I/O待機によるメモリとリソースの消費
I/Oバウンドの処理の場合、スレッドは待機中でもメモリ(スタック領域)を占有し続ける。
➡複数リクエストを同時に処理しようとすると、スレッドごとに数MBのメモリが消費される
▶非同期処理を使えば、シングルスレッド上で効率的にこれらの処理を管理できる。待機時間はほかの処理にスレッドを譲るので、メモリ消費も抑えられる。

〇バックグラウンド処理
バックグラウンドで何かを実行する場合はpage.run_task()を使う。
run_task()は非同期処理を引数に取る。run_task(タスク関数名、引数１、引数２)のように、タスク関数に渡す引数を指定できる。

@cls._player.property_observer("media-title")
def on_title_change(_name, value):
    if value:
        cls.current_title = value
        cls._notify(cls.on_state_change)
        
def _notify(cls, fn, *args):
    if fn and cls._page:
        try:
            cls._page.run_task(fn, *args)
        except Exception as e:
            print(f"_notify run_task error: {e}")

1.mpvから"media-title"イベントが来る
2.タイトルをセットし、cls._notify(cls.on_state_change)を実行
3.cls._page.run_task(cls.on_state_change)でタスクをセット
4.MPVController.on_state_changeにはupdate_player_ui()が登録されているので、
プレイヤーのUI変更処理を非同期に実行する。
update_player_ui()はFletのメインループにある関数なので、run_task()で登録したタスクはほぼすぐに実行する。
メインループでpage.update()を呼ぶので、同期関数であっても確実にUIに反映される
"""
