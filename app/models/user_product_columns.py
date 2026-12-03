from sqlalchemy import Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class UserProductColumns(Base, TimestampMixin):
    """商品明细列顺序：每个登录账号、每套表头各存一份。"""

    __tablename__ = "sys_user_product_columns"
    __table_args__ = (
        UniqueConstraint("user_id", "view", name="uq_user_product_columns_user_view"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    view: Mapped[str] = mapped_column(String(16), nullable=False)
    columns: Mapped[str] = mapped_column(Text, nullable=False)
