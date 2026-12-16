# 回归 badcase（Issue #5）：对话按编号分析 Issue 不能落到最新 Issue；
# 同时验证 SQLite WAL/busy_timeout、事件边界提交与只读会话列表能避免并发写锁。
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.api.routes import chat
from app.db.models import Base, ChatMessage, Conversation, Issue, RecallEvent, Repository
from app.db.session import build_engine
from app.services import conversations as conversation_service
from app.services.conversations import list_conversations


class FakeIssueAgent:
    def __init__(self, seen: list[int]) -> None:
        self.seen = seen

    async def run(self, payload, _context):
        self.seen.append(payload["number"])
        return {
            "summary": f"Issue #{payload['number']} summary",
            "conclusion": "进入开发",
            "conclusion_reason": "范围明确。",
            "category": "Bug",
            "priority": "P1",
            "complexity": "S",
            "suggested_owner": "待分配",
            "owner_reason": "暂无团队成员。",
            "duplicate_candidates": [],
            "evidence": [],
            "checklist": ["补充回归测试"],
            "action_items": ["补充回归测试"],
            "drafts": {},
            "confidence": 0.8,
        }


class UnusedIssueAgent:
    async def run(self, _payload, _context):
        raise AssertionError("指定编号不存在时不应调用 IssueAgent")


class FakeSafetyAgent:
    async def run(self, _payload, _context):
        return {
            "requires_confirmation": True,
            "risk_level": "medium",
            "reason": "需要人工确认",
            "draft": "Issue #1 已修复，请确认。",
        }


@pytest.fixture
def issue_db(tmp_path):
    db_path = tmp_path / "issue-lookup.db"
    engine = build_engine(f"sqlite+pysqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with factory() as db:
        repo = Repository(owner="acme", name="lookup", full_name="acme/lookup")
        db.add(repo)
        db.flush()
        conversation = Conversation(repo_id=repo.id, title="回归会话")
        db.add(conversation)
        db.flush()
        first_issue = Issue(
            repo_id=repo.id,
            github_issue_id=101,
            number=1,
            title="First issue",
            body="first issue body",
            state="open",
            created_at=start,
        )
        latest_issue = Issue(
            repo_id=repo.id,
            github_issue_id=104,
            number=4,
            title="Latest issue",
            body="latest issue body",
            state="open",
            created_at=start + timedelta(days=3),
        )
        db.add_all([first_issue, latest_issue])
        db.commit()
        ids = repo.id, conversation.id, first_issue.id, latest_issue.id
    yield factory, db_path, ids
    engine.dispose()


@pytest.mark.parametrize(
    "tool_input",
    [
        {"issue_number": 1},
        {"issue_number": "#1"},
        {"message": "issue1当前可以修复吗？"},
        {"message": "请分析 Issue #1 的优先级"},
    ],
)
@pytest.mark.asyncio
async def test_analyze_issue_tool_targets_requested_issue(issue_db, monkeypatch, tool_input) -> None:
    factory, _db_path, (repo_id, conversation_id, issue1_id, _issue4_id) = issue_db
    seen: list[int] = []
    monkeypatch.setattr(chat, "IssueAgent", lambda: FakeIssueAgent(seen))

    with factory() as db:
        repo = db.get(Repository, repo_id)
        conversation = db.get(Conversation, conversation_id)
        tools = chat._build_conversation_tools(repo, conversation, db)
        result = await tools["issue_agent.analyze_issue"](dict(tool_input), {})

    assert seen == [1]
    assert "Issue #1" in result["answer"]
    assert result["citations"][0]["id"] == str(issue1_id)
    assert result["tool_calls"][0]["arguments"] == {"issue_id": str(issue1_id), "issue_number": 1}


@pytest.mark.asyncio
async def test_analyze_issue_tool_accepts_explicit_issue_id(issue_db, monkeypatch) -> None:
    factory, _db_path, (repo_id, conversation_id, issue1_id, _issue4_id) = issue_db
    seen: list[int] = []
    monkeypatch.setattr(chat, "IssueAgent", lambda: FakeIssueAgent(seen))

    with factory() as db:
        repo = db.get(Repository, repo_id)
        conversation = db.get(Conversation, conversation_id)
        tools = chat._build_conversation_tools(repo, conversation, db)
        result = await tools["issue_agent.analyze_issue"]({"issue_id": str(issue1_id)}, {})

    assert seen == [1]
    assert result["citations"][0]["id"] == str(issue1_id)


@pytest.mark.asyncio
async def test_analyze_issue_tool_rejects_missing_explicit_issue(issue_db, monkeypatch) -> None:
    factory, _db_path, (repo_id, conversation_id, _issue1_id, _issue4_id) = issue_db
    monkeypatch.setattr(chat, "IssueAgent", UnusedIssueAgent)

    with factory() as db:
        repo = db.get(Repository, repo_id)
        conversation = db.get(Conversation, conversation_id)
        tools = chat._build_conversation_tools(repo, conversation, db)
        with pytest.raises(chat.WorkflowTargetResolutionError, match="Issue #99"):
            await tools["issue_agent.analyze_issue"]({"issue_number": 99}, {})
        with pytest.raises(chat.WorkflowTargetResolutionError, match="Issue #77"):
            await tools["issue_agent.analyze_issue"]({"message": "帮我看看 issue77 的修复"}, {})
        with pytest.raises(chat.WorkflowTargetResolutionError, match="UUID"):
            await tools["issue_agent.analyze_issue"]({"issue_id": "not-a-uuid"}, {})


@pytest.mark.asyncio
async def test_analyze_issue_tool_keeps_latest_issue_when_no_number_is_given(issue_db, monkeypatch) -> None:
    factory, _db_path, (repo_id, conversation_id, _issue1_id, _issue4_id) = issue_db
    seen: list[int] = []
    monkeypatch.setattr(chat, "IssueAgent", lambda: FakeIssueAgent(seen))

    with factory() as db:
        repo = db.get(Repository, repo_id)
        conversation = db.get(Conversation, conversation_id)
        tools = chat._build_conversation_tools(repo, conversation, db)
        result = await tools["issue_agent.analyze_issue"]({"message": "分析一下这个仓库的 issue"}, {})

    assert seen == [4]
    assert "Issue #4" in result["answer"]


def test_sqlite_engine_enables_wal_and_busy_timeout(tmp_path) -> None:
    engine = build_engine(f"sqlite+pysqlite:///{tmp_path / 'wal.db'}")
    try:
        with engine.connect() as connection:
            assert str(connection.exec_driver_sql("PRAGMA journal_mode").scalar()).lower() == "wal"
            assert int(connection.exec_driver_sql("PRAGMA busy_timeout").scalar()) >= 30000
    finally:
        engine.dispose()


def test_open_read_transaction_does_not_block_other_connection_writer_under_wal(tmp_path) -> None:
    db_path = tmp_path / "reader-writer.db"
    engine = build_engine(f"sqlite+pysqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as setup_db:
        repo = Repository(owner="acme", name="wal", full_name="acme/wal")
        setup_db.add(repo)
        setup_db.commit()
        repo_id = repo.id

    # 第二个连接模拟 MCP 记忆服务进程：短超时，若仍被其他事务阻塞会快速失败而不是等 30 秒。
    other_engine = create_engine(f"sqlite+pysqlite:///{db_path}", connect_args={"timeout": 0.2})
    other_factory = sessionmaker(bind=other_engine, autoflush=False)
    reader = factory()
    try:
        # 模拟聊天流中工具只读查询开启并保持的事务。
        reader.query(Repository).filter(Repository.id == repo_id).all()
        assert reader.in_transaction()
        started = time.monotonic()
        with other_factory() as writer:
            writer.add(RecallEvent(repo_id=repo_id, tool_name="devflow_search_evidence", query="issue1"))
            writer.commit()
        assert time.monotonic() - started < 2
        with other_factory() as observer:
            assert observer.query(RecallEvent).count() == 1
    finally:
        reader.close()
        other_engine.dispose()
        engine.dispose()


@pytest.mark.asyncio
async def test_chat_stream_releases_write_lock_before_waiting_for_next_model_step(issue_db, monkeypatch) -> None:
    factory, db_path, (repo_id, conversation_id, _issue1_id, _issue4_id) = issue_db
    other_engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        connect_args={"timeout": 0.2},
    )
    other_factory = sessionmaker(bind=other_engine, autoflush=False)
    write_errors: list[Exception] = []

    class ToolWritingAgent:
        async def run_stream(self, _payload, context):
            tools = context["tools"]
            observation = await tools["safety_agent.classify_action_risk"](
                {"message": "帮我评论 issue1 已修复"},
                {},
            )
            # 模拟工具执行完毕先产出事件；真实 Agent 会在下一次模型调用前等待。
            yield {
                "event": "tool_result",
                "data": {
                    "tool_name": "safety_agent.classify_action_risk",
                    "status": "success",
                    "content": {"answer_preview": observation["answer"]},
                },
            }

            def separate_process_write() -> None:
                try:
                    with other_factory() as writer:
                        writer.add(RecallEvent(repo_id=repo_id, tool_name="devflow_search_evidence", query="issue1"))
                        writer.commit()
                except Exception as exc:  # pragma: no cover - 回归失败时用于断言原因
                    write_errors.append(exc)

            await asyncio.to_thread(separate_process_write)
            yield {
                "event": "final",
                "data": {
                    "answer": observation["answer"],
                    "route": "safety_draft",
                    "tool_calls": observation["tool_calls"],
                    "citations": [],
                    "agent_events": [],
                },
            }

    async def fake_memory_update(*_args, **_kwargs):
        return {"summary": "ok"}

    monkeypatch.setattr(chat, "ChatAgent", ToolWritingAgent)
    monkeypatch.setattr(chat, "SafetyAgent", FakeSafetyAgent)
    monkeypatch.setattr(chat.SessionSealer, "_build_memory_update", fake_memory_update)

    with factory() as db:
        payload = chat.ChatRequest(repo_id=repo_id, conversation_id=conversation_id, message="帮我评论 issue1 已修复")
        events = [event async for event in chat._conversation_sse(payload, db)]

    assert not write_errors, f"其他连接写入被锁住了：{write_errors[0]}"
    final_raw = [item for item in events if item.startswith("event: final\n")][-1]
    final = json.loads(final_raw.split("data: ", 1)[1].strip())
    assert final["route"] == "safety_draft"
    other_engine.dispose()


def test_list_conversations_is_read_only_and_does_not_backfill(issue_db, monkeypatch) -> None:
    factory, _db_path, (repo_id, conversation_id, _issue1_id, _issue4_id) = issue_db
    with factory() as db:
        legacy = ChatMessage(repo_id=repo_id, conversation_id=None, role="user", content="legacy message")
        empty_repo = Repository(owner="acme", name="empty", full_name="acme/empty")
        db.add_all([legacy, empty_repo])
        db.commit()
        legacy_id = legacy.id
        empty_repo_id = empty_repo.id

        monkeypatch.setattr(
            conversation_service,
            "_backfill_repo_conversation",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("GET 会话列表不应回填写库")),
        )

        listed = list_conversations(db, repo_id)
        assert [item.id for item in listed] == [conversation_id]
        assert not db.new and not db.dirty and not db.deleted
        assert db.get(ChatMessage, legacy_id).conversation_id is None
        assert list_conversations(db, empty_repo_id) == []
        assert db.query(Conversation).filter(Conversation.repo_id == empty_repo_id).count() == 0


def test_workflow_target_pattern_matches_issue1_without_space() -> None:
    assert chat._requested_workflow_target_number("issue1当前可以修复吗？", "issue") == 1
    assert chat._requested_workflow_target_number("请分析 Issue #1 的优先级", "issue") == 1
