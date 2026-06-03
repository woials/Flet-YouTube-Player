from sqlalchemy import func, select

from models import SessionLocal, Playlist, Playlist_Videos, Videos
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy import delete


# プレイリスト本体を作成する関数
def create_playlist(
    name: str, source: str = "manual"
) -> tuple[Playlist | None, str | None]:
    r"""
    成功時：Playlist,None
    失敗時：None,エラーメッセージ
    """
    name = name.strip()
    if not name:
        return None, "名前を入力してください"
    with SessionLocal() as session:
        stmt = select(Playlist.name).where(
            Playlist.source == "manual", Playlist.name == name
        )
        exists = session.execute(stmt).scalars().first()
        if exists:
            return None, f"{name}は既に存在します"
        stmt = insert(Playlist).values(name=name, source=source)
        session.execute(stmt)
        playlist = session.execute(
            select(Playlist).where(Playlist.name == name, Playlist.source == source)
        ).scalar_one()  # scalar_one():結果が1件でない時に例外を出す
        session.commit()
        return {
            "id": playlist.id,
            "name": playlist.name,
            "source": playlist.source,
        }, None


# プレイリストの中に動画を登録する関数
def add_video_to_playlist(playlist_id: int, video_id: str) -> str | None:
    r"""
    成功時：None
    失敗時：エラーメッセージ
    """
    with SessionLocal() as session:
        stmt = select(Playlist_Videos).where(
            Playlist_Videos.playlist_id == playlist_id,
            Playlist_Videos.video_id == video_id,
        )
        exists = session.execute(stmt).scalars().first()
        if exists:
            return "既に追加されています"

        # プレイリストの末尾を調べる。存在していない場合はNoneが返る
        tail = session.execute(
            select(func.max(Playlist_Videos.position)).where(
                Playlist_Videos.playlist_id == playlist_id
            )
        ).scalar()
        # Noneであればposition=0,そうでなければ既存のpositonの後ろ
        position = 0 if tail is None else tail + 1

        session.execute(
            insert(Playlist_Videos).values(
                playlist_id=playlist_id, video_id=video_id, position=position
            )
        )
        session.commit()
        return None


# 動画のメタデータを保存する関数
def store_video_metadata(
    video_id: str, title: str, channel_name: str, duration_sec: int, thumbnail_url: str
) -> None:
    with SessionLocal() as session:
        stmt = (
            insert(Videos)
            .values(
                video_id=video_id,
                title=title,
                channel_name=channel_name,
                duration_sec=duration_sec,
                thumbnail_url=thumbnail_url,
            )
            .on_conflict_do_nothing(index_elements=["video_id"])
        )
        session.execute(stmt)
        session.commit()
        return None


# プレイリストを取得する関数
def get_playlist() -> list[dict]:
    playlist_list = []
    with SessionLocal() as session:
        stmt = select(Playlist).order_by(Playlist.created_at)
        rows = session.execute(stmt).scalars().all()
        for r in rows:
            playlist_list.append(
                {
                    "id": r.id,
                    "name": r.name,
                    "source": r.source,
                    "created_at": r.created_at,
                }
            )
        return playlist_list


# プレイリストから動画メタデータを取得する関数
def get_videos_from_playlist(playlist_id: int) -> list[dict]:
    videos = []
    with SessionLocal() as session:
        stmt = (
            select(Videos)
            .join(Playlist_Videos, Playlist_Videos.video_id == Videos.video_id)
            .where(Playlist_Videos.playlist_id == playlist_id)
            .order_by(Playlist_Videos.position)
        )
        rows = session.execute(stmt).scalars().all()
        for r in rows:
            videos.append(
                {
                    "video_id": r.video_id,
                    "title": r.title,
                    "channel_name": r.channel_name,
                    "duration_sec": r.duration_sec,
                    "thumbnail_url": r.thumbnail_url,
                }
            )
        return videos


# プレイリストから動画を削除する関数
def remove_video_from_playlist(playlist_id: int, video_id: str) -> None:
    with SessionLocal() as session:
        session.execute(
            delete(Playlist_Videos).where(
                Playlist_Videos.playlist_id == playlist_id,
                Playlist_Videos.video_id == video_id,
            )
        )
        session.commit()

def delete_playlist(playlist_id: int) -> None:
    with SessionLocal() as session:
        session.execute(
            delete(Playlist_Videos).where(Playlist_Videos.playlist_id == playlist_id)
        )
        session.execute(
            delete(Playlist).where(Playlist.id == playlist_id)
        )
        session.commit()