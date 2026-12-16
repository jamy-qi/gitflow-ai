# 数据库连接与请求级 Session 管理。Engine 管连接池，Session 管一次工作单元。
# get_db 通过 yield 把 Session 交给 FastAPI 依赖注入，结束时释放；业务提交点仍在路由/服务内。
# SQLite 连接启用 WAL 和 busy_timeout，避免聊天流、MCP 子进程与轮询接口之间立刻报 database is locked。
from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


# 只对 SQLite 连接设置：WAL 允许读写并发，synchronous=NORMAL 适配 WAL，busy_timeout 让写冲突排队等待。
def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=30000")
    finally:
        cursor.close()


# 生产引擎与回归测试共用同一套建引擎逻辑，保证测试验证的确实是生产 SQLite 配置。
def build_engine(database_url: str):
    kwargs: dict = {}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"timeout": 30}
    db_engine = create_engine(database_url, pool_pre_ping=True, **kwargs)
    if db_engine.dialect.name == "sqlite":
        event.listen(db_engine, "connect", _configure_sqlite_connection)
    return db_engine


engine = build_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
