# 回归 badcase（Issue #8）：devflow_search_evidence 显式 Issue 查询必须返回标题与正文，
# 普通查询也要合并 RAG 与本地 evidence_items，不能因 RAG 满额跳过本地 Issue 证据。
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db.models import Base, Conversation, EvidenceItem, Issue, RecallEvent, Repository
from app.services import chat_memory
from app.services.chat_memory import EvidenceStore, MemoryTools
from app.services.mcp_client import McpClientError, StdioMcpClient


def _full_project_doc_results() -> list[dict]:
    return [
        {
            "title": f"Project doc {index}",
            "source_type": "project_doc",
            "source_id": f"doc-{index}",
            "snippet": f"项目架构说明 {index}",
            "score": round(0.9 - index * 0.05, 2),
            "metadata": {"path": f"docs/{index}.md"},
            "retrieval": {"sources": ["rag_hybrid"]},
        }
        for index in range(1, 9)
    ]


@pytest.fixture
def evidence_db(tmp_path: Path):
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'evidence.db').as_posix()}"
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    created = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with factory() as db:
        repo = Repository(owner="acme", name="evidence", full_name="acme/evidence")
        other_repo = Repository(owner="acme", name="other", full_name="acme/other")
        db.add_all([repo, other_repo])
        db.flush()
        conversation = Conversation(repo_id=repo.id, title="证据回归会话")
        db.add(conversation)
        db.flush()
        issue4 = Issue(
            repo_id=repo.id,
            github_issue_id=104,
            number=4,
            title="优化 Issue / PR / CI 分析弹窗的重开与过程面板交互",
            body="## 问题\n重开弹窗时缓存旧状态，需要修复交互。\n## 验收标准\n弹窗重开恢复过程面板。",
            state="open",
            labels=["bug", "frontend"],
            created_at=created,
        )
        issue5 = Issue(
            repo_id=repo.id,
            github_issue_id=105,
            number=5,
            title="其他 Issue",
            body="其他正文",
            state="closed",
            labels=["docs"],
            created_at=created,
        )
        other_issue4 = Issue(
            repo_id=other_repo.id,
            github_issue_id=204,
            number=4,
            title="其他仓库的 Issue 4",
            body="不应跨仓库返回的正文",
            state="open",
            labels=[],
            created_at=created,
        )
        db.add_all([issue4, issue5, other_issue4])
        db.commit()
        ids = {
            "repo_id": repo.id,
            "other_repo_id": other_repo.id,
            "conversation_id": conversation.id,
            "issue4_id": issue4.id,
            "issue5_id": issue5.id,
            "other_issue4_id": other_issue4.id,
        }
    yield factory, ids
    engine.dispose()


def test_explicit_issue_number_returns_full_issue_without_rag(evidence_db, monkeypatch) -> None:
    factory, ids = evidence_db

    def fail_rag(*args, **kwargs):
        raise AssertionError("显式 Issue 编号查询不应被 RAG 结果遮蔽或调用")

    monkeypatch.setattr(chat_memory, "search_similar_documents", fail_rag)
    with factory() as db:
        results = EvidenceStore(db).search(
            ids["repo_id"],
            ids["conversation_id"],
            "任意查询",
            limit=5,
            issue_number=4,
        )
    assert len(results) == 1
    result = results[0]
    assert result["source_type"] == "issue"
    assert result["source_id"] == str(ids["issue4_id"])
    assert result["title"].startswith("Issue #4: 优化 Issue")
    assert "重开弹窗时缓存旧状态" in result["snippet"]
    assert "验收标准" in result["snippet"]
    assert "state: open" in result["snippet"]
    assert "labels: bug, frontend" in result["snippet"]
    assert result["metadata"]["number"] == 4
    assert result["metadata"]["exact_match"] is True
    assert result["retrieval"]["sources"] == ["issue_reference"]


def test_explicit_issue_id_and_string_number_are_scoped_to_repository(evidence_db, monkeypatch) -> None:
    factory, ids = evidence_db

    def fail_rag(*args, **kwargs):
        raise AssertionError("显式 Issue 引用不应回退到普通文档检索")

    monkeypatch.setattr(chat_memory, "search_similar_documents", fail_rag)
    with factory() as db:
        by_id = EvidenceStore(db).search(
            ids["repo_id"],
            ids["conversation_id"],
            "",
            issue_id=str(ids["issue4_id"]),
        )
        by_string = EvidenceStore(db).search(
            ids["repo_id"],
            ids["conversation_id"],
            "",
            issue_number="#4",
        )
    assert by_id[0]["source_id"] == str(ids["issue4_id"])
    assert by_string[0]["source_id"] == str(ids["issue4_id"])


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"issue_number": 99}, "Issue #99"),
        ({"issue_number": "abc"}, "issue_number 无效"),
        ({"issue_number": 0}, "issue_number 无效"),
        ({"issue_id": "not-a-uuid"}, "issue_id"),
    ],
)
def test_explicit_issue_errors_do_not_fall_back_to_rag(evidence_db, monkeypatch, kwargs, message) -> None:
    factory, ids = evidence_db

    def fail_rag(*args, **kwargs):
        raise AssertionError("显式 Issue 查询失败时不得回退到普通文档检索")

    monkeypatch.setattr(chat_memory, "search_similar_documents", fail_rag)
    with factory() as db:
        with pytest.raises(ValueError, match=message):
            EvidenceStore(db).search(ids["repo_id"], ids["conversation_id"], "弹窗 缓存", **kwargs)


def test_explicit_issue_id_cannot_read_other_repository(evidence_db) -> None:
    factory, ids = evidence_db
    with factory() as db:
        with pytest.raises(ValueError, match="当前仓库没有"):
            EvidenceStore(db).search(
                ids["repo_id"],
                ids["conversation_id"],
                "",
                issue_id=str(ids["other_issue4_id"]),
            )
        with pytest.raises(ValueError, match="不一致"):
            EvidenceStore(db).search(
                ids["repo_id"],
                ids["conversation_id"],
                "",
                issue_number=5,
                issue_id=str(ids["issue4_id"]),
            )


def test_query_issue_reference_wins_over_full_rag_results(evidence_db, monkeypatch) -> None:
    factory, ids = evidence_db
    calls: list[str] = []

    def fake_rag(db, repo_id, query, source_type=None, limit=5):
        calls.append(query)
        return _full_project_doc_results()

    monkeypatch.setattr(chat_memory, "search_similar_documents", fake_rag)
    query = "Issue #4 标题 描述 正文 弹窗 缓存 交互 验收标准"
    with factory() as db:
        results = EvidenceStore(db).search(ids["repo_id"], ids["conversation_id"], query, limit=5)
    assert calls == [query]
    assert len(results) == 5
    assert results[0]["source_type"] == "issue"
    assert results[0]["source_id"] == str(ids["issue4_id"])
    assert results[0]["title"].startswith("Issue #4: 优化 Issue")
    assert "重开弹窗时缓存旧状态" in results[0]["snippet"]
    assert any(item["source_type"] == "project_doc" for item in results[1:])


def test_search_merges_rag_and_local_evidence_without_early_return(evidence_db, monkeypatch) -> None:
    factory, ids = evidence_db
    with factory() as db:
        db.add_all(
            [
                EvidenceItem(
                    repo_id=ids["repo_id"],
                    conversation_id=ids["conversation_id"],
                    source_type="issue",
                    source_id=str(ids["issue4_id"]),
                    title="Issue #4: 优化 Issue / PR / CI 分析弹窗的重开与过程面板交互",
                    content="优化 Issue / PR / CI 分析弹窗的重开与过程面板交互\n弹窗缓存与交互验收标准",
                    meta={"number": 4, "state": "open"},
                ),
                EvidenceItem(
                    repo_id=ids["repo_id"],
                    conversation_id=ids["conversation_id"],
                    source_type="project_doc",
                    source_id="doc-1",
                    title="重复文档",
                    content="弹窗 缓存 交互",
                    meta={},
                ),
            ]
        )
        db.commit()

    monkeypatch.setattr(
        chat_memory,
        "search_similar_documents",
        lambda *args, **kwargs: _full_project_doc_results(),
    )
    with factory() as db:
        results = EvidenceStore(db).search(ids["repo_id"], ids["conversation_id"], "弹窗 缓存 交互", limit=5)
    assert len(results) == 5
    issue_results = [item for item in results if item["source_type"] == "issue"]
    assert len(issue_results) == 1
    assert issue_results[0]["source_id"] == str(ids["issue4_id"])
    assert issue_results[0]["retrieval"]["sources"] == ["evidence_item_keyword"]
    assert issue_results[0]["retrieval"]["matched_terms"] == ["弹窗", "缓存", "交互"]
    assert issue_results[0]["retrieval"]["keyword_hits"] >= 3
    assert sum(item["source_id"] == "doc-1" for item in results) == 1
    keys = [(item["source_type"], item["source_id"]) for item in results]
    assert len(keys) == len(set(keys))


@pytest.mark.asyncio
async def test_memory_tools_search_evidence_records_explicit_issue_lookup(evidence_db) -> None:
    factory, ids = evidence_db
    with factory() as db:
        repo = db.get(Repository, ids["repo_id"])
        conversation = db.get(Conversation, ids["conversation_id"])
        result = await MemoryTools(db, repo, conversation).search_evidence(
            {"issue_number": 4, "limit": 5},
            {},
        )
        event = db.query(RecallEvent).one()
    assert result["route"] == "memory_search"
    assert "Issue #4:" in result["answer"]
    assert "验收标准" in result["answer"]
    assert result["citations"][0] == {
        "type": "issue",
        "id": str(ids["issue4_id"]),
        "title": result["results"][0]["title"],
    }
    assert result["tool_calls"][0]["arguments"] == {"query": "", "issue_number": 4}
    assert event.meta["issue_number"] == 4
    assert event.result_count == 1
    assert event.query == ""


@pytest.mark.asyncio
async def test_memory_tools_explicit_missing_issue_raises(evidence_db) -> None:
    factory, ids = evidence_db
    with factory() as db:
        repo = db.get(Repository, ids["repo_id"])
        conversation = db.get(Conversation, ids["conversation_id"])
        with pytest.raises(ValueError, match="Issue #99"):
            await MemoryTools(db, repo, conversation).search_evidence({"issue_number": 99}, {})


@pytest.fixture
def mcp_issue_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'mcp-evidence.db').as_posix()}"
    monkeypatch.setattr(settings, "database_url", database_url)
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            repo = Repository(owner="acme", name="mcp-evidence", full_name="acme/mcp-evidence")
            db.add(repo)
            db.flush()
            conversation = Conversation(repo_id=repo.id, title="MCP 证据会话")
            db.add(conversation)
            db.flush()
            issue = Issue(
                repo_id=repo.id,
                github_issue_id=104,
                number=4,
                title="MCP Issue #4 标题",
                body="MCP Issue #4 正文与验收标准",
                state="open",
                labels=["bug"],
                created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
            db.add(issue)
            db.commit()
            yield repo.id, conversation.id, issue.id
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_stdio_mcp_schema_and_issue_number_lookup(mcp_issue_db) -> None:
    repo_id, conversation_id, _issue_id = mcp_issue_db
    client = StdioMcpClient()
    server = await client.inspect_server()
    tool = next(item for item in server["tools"] if item["name"] == "devflow_search_evidence")
    schema = tool["inputSchema"]
    assert schema["properties"]["issue_number"]["type"] == "integer"
    assert schema["properties"]["issue_id"]["type"] == "string"
    assert "query" not in schema["required"]
    assert schema["required"] == ["repo_id"]

    result = await client.call_tool(
        "devflow_search_evidence",
        {
            "repo_id": str(repo_id),
            "conversation_id": str(conversation_id),
            "issue_number": 4,
        },
    )
    text = result["content"][0]["text"]
    assert "Issue #4: MCP Issue #4 标题" in text
    assert "MCP Issue #4 正文与验收标准" in text

    with pytest.raises(McpClientError, match="Issue #99"):
        await client.call_tool(
            "devflow_search_evidence",
            {
                "repo_id": str(repo_id),
                "conversation_id": str(conversation_id),
                "issue_number": 99,
            },
        )
