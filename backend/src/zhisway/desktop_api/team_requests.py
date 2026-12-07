from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Name = Annotated[str, Field(min_length=1, max_length=128)]
Identifier = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
]
Text = Annotated[str, Field(max_length=12000)]


class TeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["default", "acceptEdits", "plan", "bypassPermissions"] = "default"


class BindTeam(TeamRequest):
    action: Literal["create", "resume"]
    name: Name
    model_key: Annotated[str, Field(min_length=1, max_length=768)] | None = None


class DispatchMember(TeamRequest):
    action: Literal["dispatch"]
    name: Name
    role: Identifier
    prompt: Annotated[str, Field(min_length=1, max_length=12000)]
    plan_required: bool = False


class SendTeamMessage(TeamRequest):
    action: Literal["message"]
    to: Name
    message: Annotated[str, Field(min_length=1, max_length=12000)]


class CreateSharedTask(TeamRequest):
    action: Literal["task_create"]
    subject: Annotated[str, Field(min_length=1, max_length=200)]
    description: Text = ""


class UpdateSharedTask(TeamRequest):
    action: Literal["task_update"]
    task_id: Identifier
    status: Literal["pending", "in_progress", "completed", "blocked"] | None = None
    owner: Annotated[str, Field(max_length=128)] | None = None


class DecideMemberPlan(TeamRequest):
    action: Literal["plan_decide"]
    member: Name
    request_id: Identifier
    approved: bool
    feedback: Text = ""


class DecideTeamApproval(TeamRequest):
    action: Literal["approval"]
    id: Identifier
    decision: Literal["allow", "deny"]


class StopTeamMember(TeamRequest):
    action: Literal["stop_member"]
    member: Name


class PauseTeam(TeamRequest):
    action: Literal["pause"]


class CloseTeam(TeamRequest):
    action: Literal["close"]
    force: bool = False
    name: Name | None = None


type DesktopTeamRequest = Annotated[
    BindTeam
    | DispatchMember
    | SendTeamMessage
    | CreateSharedTask
    | UpdateSharedTask
    | DecideMemberPlan
    | DecideTeamApproval
    | StopTeamMember
    | PauseTeam
    | CloseTeam,
    Field(discriminator="action"),
]
