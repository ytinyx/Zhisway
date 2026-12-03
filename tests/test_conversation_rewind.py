import asyncio

from zhisway.compact.state import SessionContext
from zhisway.compact.summary_prompt import SummaryMessage
from zhisway.llm import Message, Usage
from zhisway.session import Record, SessionWriter, list_sessions, load_session


def write_turn(writer, turn, question, answer):
    writer.append(Record("message", Message("user", question), turn, model="test"))
    writer.append(
        Record("message", Message("assistant", answer), turn, outcome="success")
    )


def test_rewind_to_before_first_turn_is_resumable(tmp_path):
    from zhisway.session.rewind import checkpoint_record, rewind_record

    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    checkpoint = checkpoint_record("first")
    writer.append(checkpoint)
    write_turn(writer, "t1", "旧问题", "旧回复")
    writer.append(rewind_record(checkpoint.checkpoint_id, "conversation"))
    asyncio.run(writer.aclose())
    restored = load_session(session)
    assert restored.messages == []
    assert restored.title == "旧问题"
    assert [item.session_id for item in list_sessions(tmp_path)] == [session.session_id]


def test_two_rewinds_preserve_earlier_branch_exclusions_after_compaction(tmp_path):
    from zhisway.session.rewind import checkpoint_record, rewind_record

    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    write_turn(writer, "seed", "保留", "在")
    first = checkpoint_record("before a")
    writer.append(first)
    write_turn(writer, "discarded", "旧分支", "不应恢复")
    writer.append(Record("compact", messages=(SummaryMessage("user", "旧摘要"),)))
    writer.append(rewind_record(first.checkpoint_id, "conversation"))
    write_turn(writer, "second", "新分支", "在")
    second = checkpoint_record("before c")
    writer.append(second)
    write_turn(writer, "third", "弃掉", "不要")
    writer.append(rewind_record(second.checkpoint_id, "both"))
    asyncio.run(writer.aclose())
    loaded = load_session(session)
    assert [message.content for message in loaded.messages] == [
        "保留",
        "在",
        "新分支",
        "在",
    ]
    assert [item.turn_id for item in loaded.successful_turns] == ["seed", "second"]


def test_rewind_preserves_only_surviving_memory_processing_and_usage(tmp_path):
    from zhisway.session.rewind import checkpoint_record, rewind_record

    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    write_turn(writer, "keep", "第一轮", "保留")
    writer.append(Record("usage", usage=Usage(9, 2)))
    checkpoint = checkpoint_record("before lose")
    writer.append(checkpoint)
    write_turn(writer, "lose", "第二轮", "排除")
    writer.append(Record("usage", usage=Usage(18, 3)))
    writer.append(Record("memory_processed", processed_turn_ids=("keep", "lose")))
    writer.append(rewind_record(checkpoint.checkpoint_id, "conversation"))
    asyncio.run(writer.aclose())
    loaded = load_session(session)

    assert loaded.processed_turn_ids == {"keep"}
    assert loaded.usage == Usage(9, 2)
