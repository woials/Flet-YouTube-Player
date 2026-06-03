from sqlalchemy import (
    ForeignKey,
    Index,
    UniqueConstraint,
    create_engine,
    DateTime,
    delete,
    func,
    select,
    Column,
    String,
    Integer,
    event
)
from sqlalchemy.orm import DeclarativeBase, Session, relationship, sessionmaker
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.dialects.sqlite import insert
import datetime
import os
import sys

if getattr(sys, "frozen", False):
    base_dir = os.path.dirname(sys.executable)
else:
    base_dir = os.path.dirname(os.path.abspath(__file__))

DATABASE = f"sqlite:///{os.path.join(base_dir, 'youtube.db')}"
Engine = create_engine(DATABASE, echo=False, future=True)# SQLiteの外部キー制約を有効化する
@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()

class Base(DeclarativeBase):
    pass


SessionLocal = sessionmaker(autocommit=False, autoflush=True, bind=Engine)

class Videos(Base):
    __tablename__="Videos"
    video_id=Column(String,primary_key=True,unique=True)
    title=Column(String)
    channel_name=Column(String)
    duration_sec=Column(Integer)
    thumbnail_url=Column(String)

class SearchHistory(Base):
    __tablename__ = "SearchHistory"
    id = Column(Integer, primary_key=True, autoincrement=True)
    query = Column(String, nullable=False, unique=True)
    added_at = Column(DateTime, default=datetime.datetime.now)
    video_type=Column(String)

    __table_args__ =( Index("idx_history_added_at", "added_at"),)

# プレイリスト本体のクラス
class Playlist(Base):
    __tablename__="Playlist"
    id=Column(Integer,primary_key=True,autoincrement=True)
    name=Column(String,nullable=False)
    source=Column(String) # manual or takeout
    created_at=Column(DateTime,default=datetime.datetime.now)
    updated_at=Column(DateTime,default=datetime.datetime.now,onupdate=datetime.datetime.now)
    __table_args__=(
        UniqueConstraint("name", "source", name="playlist_set"),
    )
    
# プレイリストの中にある動画のクラス
class Playlist_Videos(Base):
    __tablename__="Playlist_Videos"
    id=Column(Integer,primary_key=True,autoincrement=True)
    playlist_id=Column(ForeignKey("Playlist.id"), nullable=False)
    video_id=Column(ForeignKey("Videos.video_id"), nullable=False)
    position=Column(Integer)
    __table_args__ = (
    UniqueConstraint("playlist_id", "video_id", name="playlist_video_set"),
    Index("idx_pv_playlist_pos", "playlist_id", "position"),  # 再生リスト順取得
)
    
Base.metadata.create_all(bind=Engine)
