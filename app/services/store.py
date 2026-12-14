from sqlalchemy.orm import Session

from ..models import Setting


def get_setting(db: Session, key: str, default: str = "") -> str:
    row = db.get(Setting, key)
    return row.value if row else default


def set_setting(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))
    db.commit()


def delete_setting(db: Session, key: str) -> None:
    row = db.get(Setting, key)
    if row:
        db.delete(row)
        db.commit()


def get_max_posts_per_day(db: Session, default: int) -> int:
    raw = get_setting(db, "max_posts_per_day")
    try:
        return int(raw) if raw else default
    except ValueError:
        return default
