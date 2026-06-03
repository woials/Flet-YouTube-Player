from datetime import datetime

from sqlalchemy import delete, select

from models import SearchHistory,SessionLocal
from sqlalchemy.dialects.sqlite import insert

MAX_HISTORY=50

def upsert_history(query:str, is_audio:bool):
    with SessionLocal() as session:
        stmt=(
            insert(SearchHistory)
            .values(query=query,added_at=datetime.now(),video_type="audio" if is_audio else "video")
            .on_conflict_do_update(
                index_elements=["query"],
                set_={"added_at":datetime.now()}
            )
        )
        session.execute(stmt)
        
        #50件を超えたら古いものを削除
        subquery=(
            select(SearchHistory.id)
            .order_by(SearchHistory.added_at.desc())
            .offset(MAX_HISTORY) #select文の実行開始位置を50個後ろにずらす
        )
        session.execute(
            #サブクエリで取得したid(50件目以降のデータ)を対象にそのレコードを削除する
            delete(SearchHistory).where(SearchHistory.id.in_(subquery))
        )
        session.commit()

def get_history(is_audio:bool, limit:int=50)->list[str]:
    with SessionLocal() as session:
        stmt=(
            select(SearchHistory.query)
            .where(SearchHistory.video_type == ("audio" if is_audio else "video"))
            .order_by(SearchHistory.added_at.desc())
            .limit(limit)
        )
        rows=session.execute(stmt).scalars().all()
    return list(rows)

