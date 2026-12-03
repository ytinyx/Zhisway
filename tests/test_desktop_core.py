import asyncio

from zhisway.agent.event import ApprovalRequest, Phase, ToolEvent
from zhisway.application.workspace import Workspace


def test_workspace_keeps_six_tools_and_reads_missing_configuration(tmp_path):
    workspace = Workspace.open(tmp_path)
    assert workspace.root == tmp_path
    assert workspace.binding is None
    assert not workspace.providers
    assert set(workspace.registry.names()) == {
        "read_file", "write_file", "edit_file", "bash", "glob", "grep",
    }


def test_tool_and_approval_share_call_id():
    async def check():
        future = asyncio.get_running_loop().create_future()
        tool = ToolEvent(Phase.START, "edit_file", "README.md", call_id="edit-1")
        approval = ApprovalRequest("edit_file", "README.md", "确认", future, call_id="edit-1")
        assert tool.call_id == approval.call_id == "edit-1"

    asyncio.run(check())
