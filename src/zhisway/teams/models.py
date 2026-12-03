import re
from dataclasses import asdict, dataclass, field
from uuid import uuid4

KEY = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])")


class TeamError(ValueError):
    """Invalid or unavailable team action."""


def identifier() -> str:
    return uuid4().hex


def key(value: str) -> str:
    if (
        not isinstance(value, str)
        or not KEY.fullmatch(value)
        or DEVICE.fullmatch(value)
    ):
        raise TeamError("无效的团队、成员或消息地址。")
    return value


def slug(value: str, limit: int = 32) -> str:
    if (
        not isinstance(value, str)
        or len(value) > 128
        or any(c in value for c in "/\\:")
        or ".." in value
        or DEVICE.fullmatch(value.strip().split(".", 1)[0].casefold())
    ):
        raise TeamError("团队名称无效。")
    return key(re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:limit].rstrip("-"))


@dataclass(slots=True)
class Member:
    id: str
    name: str
    role: str
    session_id: str
    tree_name: str
    tree_id: str
    path: str
    branch: str
    role_fingerprint: str = ""
    model: str = "inherit"
    status: str = "idle"
    round_id: str = ""
    plan_required: bool = False
    plan: dict = field(default_factory=dict)
    shutdown: str = ""
    endpoint_key: str = ""


@dataclass(slots=True)
class Team:
    id: str
    slug: str
    name: str
    repository: str
    lead_session: str
    archive_root: str
    target: str
    backend: str = "in-process"
    status: str = "active"
    members: dict[str, Member] = field(default_factory=dict)
    outbox: list[dict] = field(default_factory=list)
    attempted: list[str] = field(default_factory=list)
    retained: dict[str, str] = field(default_factory=dict)

    def record(self) -> dict:
        return asdict(self)

    @classmethod
    def load(cls, raw: dict) -> "Team":
        values = dict(raw)
        values["members"] = {
            name: Member(**data) for name, data in raw["members"].items()
        }
        team = cls(**values)
        key(team.slug)
        if not re.fullmatch(r"[a-f0-9]{32}", team.id) or team.backend != "in-process":
            raise TeamError("团队登记身份或后端无效。")
        for name, member in team.members.items():
            if (
                key(name) != member.name
                or name == "lead"
                or not re.fullmatch(r"[a-f0-9]{32}", member.id)
            ):
                raise TeamError("团队成员登记无效。")
        return team
